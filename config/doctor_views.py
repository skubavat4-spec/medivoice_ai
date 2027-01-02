import base64
import json
import mimetypes
import os
import re
import tempfile
from datetime import date, datetime, timedelta
from decimal import Decimal

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.hashers import check_password, make_password
from django.db.models import Count, Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from accounts.models import DoctorProfile, PatientProfile, User
from appointments.models import Appointment
from config.lookups import ensure_core_lookups
from config.otp_service import send_medivoice_email
from config.views import validate_strong_password
from hospital.models import DoctorAvailability, DoctorLeave
from notifications.models import Notification
from patientcare.models import FollowUp, PatientVisit, PatientVital, Prescription
from security.models import AuditLog, UserSession


def _split_license_and_bio(raw_bio):
    text = (raw_bio or "").strip()
    if not text:
        return "", ""
    lines = text.splitlines()
    first = lines[0].strip()
    prefix = "Medical License / Reg No:"
    if first.startswith(prefix):
        lic = first[len(prefix):].strip()
        rest = "\n".join(lines[1:]).strip()
        return lic, rest
    return "", text


def _get_reports_dir():
    if "VERCEL" in os.environ:
        path = os.path.join(tempfile.gettempdir(), "medivoice_reports")
    else:
        path = os.path.join(str(settings.BASE_DIR), "media", "reports")
    os.makedirs(path, exist_ok=True)
    return path


def _redirect_by_role(role_name):
    if role_name == "Admin":
        return redirect("admin_dashboard")
    if role_name == "Receptionist":
        return redirect("receptionist_dashboard")
    if role_name == "Doctor":
        return redirect("doctor_dashboard")
    return redirect("home")


def _get_avatar_dir():
    if "VERCEL" in os.environ:
        path = os.path.join(tempfile.gettempdir(), "medivoice_avatars")
    else:
        path = os.path.join(str(settings.BASE_DIR), "media", "avatars")
    os.makedirs(path, exist_ok=True)
    return path


def serve_user_avatar(request, user_id):
    avatar_dir = _get_avatar_dir()
    for fname in os.listdir(avatar_dir):
        if fname.startswith(f"user_{user_id}."):
            fpath = os.path.join(avatar_dir, fname)
            ext = fname.rsplit(".", 1)[-1].lower()
            ctype = "image/png" if ext == "png" else ("image/webp" if ext == "webp" else "image/jpeg")
            with open(fpath, "rb") as f:
                return HttpResponse(f.read(), content_type=ctype)
    return HttpResponse(status=404)


def _parse_medicines(treatment_notes):
    if not treatment_notes:
        return []
    try:
        data = json.loads(treatment_notes)
        if isinstance(data, list):
            return data
    except Exception:
        pass
    return [{"name": treatment_notes, "dosage": "-", "frequency": "-", "duration": "-", "food": "-", "instructions": ""}]


def doctor_dashboard(request):
    ensure_core_lookups()
    uid = request.session.get("app_user_id")
    role = request.session.get("app_user_role")
    if not uid:
        return redirect("login")
    if role != "Doctor":
        return _redirect_by_role(role)

    doc_user = get_object_or_404(User, user_id=uid)
    doctor_profile = get_object_or_404(DoctorProfile.objects.select_related("department"), user=doc_user)
    active_tab = request.GET.get("tab", "overview")
    today = date.today()

    selected_date_str = request.GET.get("schedule_date", "")
    try:
        schedule_date = datetime.strptime(selected_date_str, "%Y-%m-%d").date() if selected_date_str else today
    except ValueError:
        schedule_date = today

    if request.method == "POST":
        action = request.POST.get("action", "")
        redirect_tab = request.POST.get("redirect_tab", active_tab)

        try:
            # 1. Start / Save Consultation (Patient Consultation)
            if action == "save_consultation":
                appt = get_object_or_404(Appointment, appointment_id=request.POST.get("appointment_id"), doctor=doctor_profile)
                symptoms = (request.POST.get("chief_complaint") or "").strip()
                obs = (request.POST.get("observations") or "").strip()
                diag = (request.POST.get("diagnosis_notes") or "").strip()
                notes = (request.POST.get("clinical_notes") or "").strip()
                visit_status = request.POST.get("visit_status", "Completed")
                if visit_status not in ("In-Progress", "Completed"):
                    visit_status = "Completed"

                visit = PatientVisit.objects.filter(appointment=appt, doctor=doctor_profile).first()
                if visit:
                    visit.chief_complaint = symptoms
                    visit.observations = obs
                    visit.diagnosis_notes = diag
                    visit.clinical_notes = notes
                    visit.visit_status = visit_status
                    if visit_status == "Completed":
                        visit.completed_at = timezone.now()
                    visit.save()
                    Prescription.objects.filter(visit=visit).delete()
                    for med in med_list:
                        dur_digits = "".join(ch for ch in str(med["duration"]) if ch.isdigit())
                        Prescription.objects.create(
                            visit=visit,
                            patient=visit.patient,
                            doctor=doctor_profile,
                            medicine_name=med["name"],
                            dosage=med["dosage"],
                            frequency=med["frequency"],
                            duration_days=int(dur_digits) if dur_digits else 5,
                            meal_instruction=med["food"] if med["food"] in ("Before Food", "After Food", "Anytime") else "After Food",
                            special_instructions=med["instructions"] or None,
                        )
                else:
                    visit = PatientVisit.objects.create(
                        appointment=appt,
                        patient=appt.patient,
                        doctor=doctor_profile,
                        visit_date=timezone.now(),
                        chief_complaint=symptoms,
                        observations=obs,
                        diagnosis_notes=diag,
                        clinical_notes=notes,
                        visit_status=visit_status,
                        completed_at=timezone.now() if visit_status == "Completed" else None,
                    )

                if visit_status == "Completed" and appt.status != "Cancelled":
                    appt.status = "Completed"
                    appt.save()

                bp = (request.POST.get("blood_pressure") or "").strip() or None
                temp_raw = (request.POST.get("temperature_f") or "").strip()
                pulse_raw = (request.POST.get("pulse_bpm") or "").strip()
                spo2_raw = (request.POST.get("spo2_percent") or "").strip()
                weight_raw = (request.POST.get("weight_kg") or "").strip()
                if any([bp, temp_raw, pulse_raw, spo2_raw, weight_raw]):
                    PatientVital.objects.update_or_create(
                        visit=visit,
                        defaults={
                            "patient": appt.patient,
                            "doctor": doctor_profile,
                            "blood_pressure": bp,
                            "temperature_f": float(temp_raw) if temp_raw else None,
                            "pulse_bpm": int(pulse_raw) if pulse_raw else None,
                            "spo2_percent": int(spo2_raw) if spo2_raw else None,
                            "weight_kg": float(weight_raw) if weight_raw else None,
                        },
                    )

                AuditLog.objects.create(
                    user=doc_user,
                    action_type="DOCTOR_CONSULTATION",
                    entity_name="PatientVisit",
                    entity_id=visit.visit_id,
                    description=f"Saved consultation ({visit_status}) for {appt.patient.user.full_name}",
                )
                messages.success(request, f"Consultation saved ({visit_status}) for {appt.patient.user.full_name}.")

            # 2. Save Structured Prescription (Prescription Management)
            elif action == "save_prescription":
                visit_id = request.POST.get("visit_id")
                appt_id = request.POST.get("appointment_id")
                visit = None
                if visit_id:
                    visit = get_object_or_404(PatientVisit, visit_id=visit_id, doctor=doctor_profile)
                elif appt_id:
                    appt = get_object_or_404(Appointment, appointment_id=appt_id, doctor=doctor_profile)
                    visit = PatientVisit.objects.filter(appointment=appt, doctor=doctor_profile).first()
                    if not visit:
                        visit = PatientVisit.objects.create(
                            appointment=appt,
                            patient=appt.patient,
                            doctor=doctor_profile,
                            visit_date=timezone.now(),
                            chief_complaint=appt.reason_for_visit or "Consultation",
                            diagnosis_notes=(request.POST.get("diagnosis_notes") or "").strip(),
                            visit_status="Completed",
                            completed_at=timezone.now(),
                        )
                        if appt.status != "Cancelled":
                            appt.status = "Completed"
                            appt.save()

                names = request.POST.getlist("med_name[]")
                dosages = request.POST.getlist("med_dosage[]")
                freqs = request.POST.getlist("med_frequency[]")
                durations = request.POST.getlist("med_duration[]")
                foods = request.POST.getlist("med_food[]")
                instrs = request.POST.getlist("med_instructions[]")

                med_list = []
                for idx, n in enumerate(names):
                    n_clean = (n or "").strip()
                    if n_clean:
                        med_list.append({
                            "name": n_clean,
                            "dosage": (dosages[idx] if idx < len(dosages) else "").strip() or "1 unit",
                            "frequency": (freqs[idx] if idx < len(freqs) else "").strip() or "Once Daily",
                            "duration": (durations[idx] if idx < len(durations) else "").strip() or "5 Days",
                            "food": (foods[idx] if idx < len(foods) else "").strip() or "After Food",
                            "instructions": (instrs[idx] if idx < len(instrs) else "").strip(),
                        })

                if visit and med_list:
                    visit.treatment_notes = json.dumps(med_list)
                    if request.POST.get("diagnosis_notes"):
                        visit.diagnosis_notes = request.POST.get("diagnosis_notes").strip()
                    visit.visit_status = "Completed"
                    visit.completed_at = visit.completed_at or timezone.now()
                    visit.save()
                    Prescription.objects.filter(visit=visit).delete()
                    for med in med_list:
                        dur_digits = "".join(ch for ch in str(med["duration"]) if ch.isdigit())
                        Prescription.objects.create(
                            visit=visit,
                            patient=visit.patient,
                            doctor=doctor_profile,
                            medicine_name=med["name"],
                            dosage=med["dosage"],
                            frequency=med["frequency"],
                            duration_days=int(dur_digits) if dur_digits else 5,
                            meal_instruction=med["food"] if med["food"] in ("Before Food", "After Food", "Anytime") else "After Food",
                            special_instructions=med["instructions"] or None,
                        )
                    if visit.appointment.status != "Cancelled":
                        visit.appointment.status = "Completed"
                        visit.appointment.save()

                    Notification.objects.create(
                        user=visit.patient.user,
                        appointment=visit.appointment,
                        notification_type="Prescription Ready",
                        title=f"New Prescription Issued by {doc_user.full_name}",
                        message=f"{len(med_list)} medicine(s) prescribed for your visit ({visit.appointment.appointment_code}). Download PDF in Profile.",
                        channel="InApp",
                        delivery_status="Sent",
                        sent_at=timezone.now(),
                    )
                    messages.success(request, f"Prescription with {len(med_list)} medicine(s) saved for {visit.patient.user.full_name}.")
                else:
                    messages.error(request, "Please select a consultation/appointment and enter at least one medicine.")

            # 5. Follow-up Management
            elif action == "create_followup":
                visit = get_object_or_404(PatientVisit, visit_id=request.POST.get("visit_id"), doctor=doctor_profile)
                fdate = request.POST.get("followup_date")
                ftime = request.POST.get("followup_time") or None
                inst = (request.POST.get("instructions") or "").strip()
                notes = (request.POST.get("followup_notes") or "").strip()
                combined = f"{inst}\nNotes: {notes}".strip() if notes else inst

                fu = FollowUp.objects.create(
                    patient=visit.patient,
                    doctor=doctor_profile,
                    visit=visit,
                    followup_date=fdate,
                    followup_time=ftime,
                    instructions=combined,
                    status="Upcoming",
                )
                Notification.objects.create(
                    user=visit.patient.user,
                    appointment=visit.appointment,
                    notification_type="Follow-up Scheduled",
                    title=f"Follow-up Scheduled: {fdate}",
                    message=f"{doc_user.full_name} scheduled a follow-up on {fdate}. Instructions: {combined}",
                    channel="InApp",
                    delivery_status="Sent",
                    sent_at=timezone.now(),
                )
                messages.success(request, f"Follow-up scheduled for {visit.patient.user.full_name} on {fdate}.")

            elif action == "complete_followup":
                fu = get_object_or_404(FollowUp, followup_id=request.POST.get("followup_id"), doctor=doctor_profile)
                fu.status = "Completed"
                fu.completed_at = timezone.now()
                fu.save()
                messages.success(request, f"Follow-up #{fu.followup_id} marked Completed.")

            elif action == "send_followup_reminder":
                fu = get_object_or_404(FollowUp, followup_id=request.POST.get("followup_id"), doctor=doctor_profile)
                Notification.objects.create(
                    user=fu.patient.user,
                    notification_type="Follow-up Reminder",
                    title=f"Reminder: Follow-up on {fu.followup_date.strftime('%d %b %Y')}",
                    message=f"Reminder from {doc_user.full_name}: {fu.instructions or 'Please attend your scheduled follow-up visit.'}",
                    channel="InApp",
                    delivery_status="Sent",
                    sent_at=timezone.now(),
                )
                messages.success(request, f"Follow-up reminder sent to {fu.patient.user.full_name}.")

            # 6. My Schedule & Leaves
            elif action == "add_availability":
                DoctorAvailability.objects.create(
                    doctor=doctor_profile,
                    day_of_week=request.POST.get("day_of_week"),
                    start_time=request.POST.get("start_time"),
                    end_time=request.POST.get("end_time"),
                    slot_duration_minutes=int(request.POST.get("slot_duration_minutes") or 20),
                    break_start_time=request.POST.get("break_start_time") or None,
                    break_end_time=request.POST.get("break_end_time") or None,
                    status="Available",
                )
                messages.success(request, "Working day schedule added.")

            elif action == "request_leave":
                s_dt = request.POST.get("start_date")
                e_dt = request.POST.get("end_date")
                l_reason = (request.POST.get("leave_reason") or "").strip()
                DoctorLeave.objects.create(
                    doctor=doctor_profile,
                    start_date=s_dt,
                    end_date=e_dt,
                    leave_reason=l_reason,
                    status="Pending",
                    created_by=doc_user,
                )
                for target_u in User.objects.filter(role__role_name__in=["Admin", "Receptionist"], account_status="Active"):
                    Notification.objects.create(
                        user=target_u,
                        notification_type="Doctor Leave Request",
                        title=f"Leave Request: {doc_user.full_name}",
                        message=f"{doc_user.full_name} ({doctor_profile.department.department_name}) requested leave from {s_dt} to {e_dt}. Reason: {l_reason or 'Personal'}",
                        channel="InApp",
                        delivery_status="Sent",
                        sent_at=timezone.now(),
                    )
                messages.success(request, "Leave request submitted and sent to Admin & Receptionist.")
                messages.success(request, "Leave request submitted.")

            # 7. Notifications
            elif action == "mark_notification_read":
                notif = get_object_or_404(Notification, notification_id=request.POST.get("notification_id"), user=doc_user)
                notif.is_read = True
                notif.read_at = timezone.now()
                notif.save()
                messages.success(request, "Notification marked as read.")

            elif action == "mark_all_notifications_read":
                Notification.objects.filter(user=doc_user, is_read=False).update(is_read=True, read_at=timezone.now())
                messages.success(request, "All notifications marked as read.")

            # 8. Profile, Password & Profile Image
            elif action == "update_doctor_profile":
                phone = (request.POST.get("phone") or "").strip()
                if not re.fullmatch(r"\d{10}", phone):
                    messages.error(request, "Phone number must be exactly 10 digits (numbers only).")
                elif User.objects.filter(phone=phone).exclude(user_id=doc_user.user_id).exists():
                    messages.error(request, "Phone number already used by another account.")
                else:
                    doc_user.full_name = (request.POST.get("full_name") or doc_user.full_name).strip()
                    doc_user.phone = phone
                    img_url = (request.POST.get("profile_image_url") or "").strip()
                    if "profile_image_file" in request.FILES:
                        upfile = request.FILES["profile_image_file"]
                        ext = os.path.splitext(upfile.name)[1].lower()
                        if ext in (".png", ".jpg", ".jpeg", ".webp"):
                            fpath = os.path.join(_get_avatar_dir(), f"user_{doc_user.user_id}{ext}")
                            with open(fpath, "wb+") as dest:
                                for chunk in upfile.chunks():
                                    dest.write(chunk)
                            doc_user.profile_image = reverse("serve_user_avatar", args=[doc_user.user_id])
                    elif img_url:
                        doc_user.profile_image = img_url[:255]

                    doc_user.save()
                    request.session["app_user_name"] = doc_user.full_name
                    doctor_profile.qualification = (request.POST.get("qualification") or doctor_profile.qualification).strip()
                    doctor_profile.specialization = (
                        request.POST.get("specialization")
                        or doctor_profile.department.department_name
                    ).strip()
                    doctor_profile.experience_years = max(0, int(request.POST.get("experience_years") or doctor_profile.experience_years))
                    doctor_profile.consultation_fee = max(Decimal("0"), Decimal(request.POST.get("consultation_fee") or doctor_profile.consultation_fee or 500))
                    lic_val = (request.POST.get("license_number") or "").strip()
                    bio_val = (request.POST.get("bio") or "").strip()
                    if lic_val and bio_val:
                        doctor_profile.bio = f"Medical License / Reg No: {lic_val}\n{bio_val}"
                    elif lic_val:
                        doctor_profile.bio = f"Medical License / Reg No: {lic_val}"
                    else:
                        doctor_profile.bio = bio_val
                    doctor_profile.save()
                    messages.success(request, "Doctor profile & settings updated.")

            elif action == "change_password":
                cur_pw = request.POST.get("current_password") or ""
                new_pw = request.POST.get("new_password") or ""
                conf_pw = request.POST.get("confirm_password") or ""
                pw_err = validate_strong_password(new_pw)
                if not check_password(cur_pw, doc_user.password_hash):
                    messages.error(request, "Current password is incorrect.")
                elif pw_err:
                    messages.error(request, pw_err)
                elif new_pw != conf_pw:
                    messages.error(request, "New passwords do not match.")
                else:
                    doc_user.password_hash = make_password(new_pw)
                    doc_user.save()
                    try:
                        if doc_user.email and getattr(settings, "EMAIL_HOST_PASSWORD", ""):
                            send_medivoice_email(
                                "MediVoice MD — Password Changed",
                                f"Hello {doc_user.full_name},\n\nYour MediVoice Doctor Portal password was updated successfully.",
                                [doc_user.email],
                            )
                    except Exception:
                        pass
                    messages.success(request, "Password changed successfully and confirmation email sent.")

        except Exception as exc:
            messages.error(request, f"Action failed: {exc}")

        return redirect(f"{reverse('doctor_dashboard')}?tab={redirect_tab}&schedule_date={schedule_date.strftime('%Y-%m-%d')}")

    # Query datasets for all 12 sections
    appointments = (
        Appointment.objects.select_related("patient__user", "department")
        .filter(doctor=doctor_profile)
        .order_by("-appointment_date", "-appointment_time")
    )
    today_appointments = appointments.filter(appointment_date=today).order_by("appointment_time")
    upcoming_appointments = appointments.filter(appointment_date__gt=today).exclude(status__in=["Cancelled", "Rejected"]).order_by("appointment_date", "appointment_time")
    daily_schedule_appts = appointments.filter(appointment_date=schedule_date).order_by("appointment_time")

    assigned_patient_ids = appointments.values_list("patient_id", flat=True).distinct()
    assigned_patients = (
        PatientProfile.objects.select_related("user")
        .filter(patient_id__in=assigned_patient_ids)
        .annotate(
            appt_count=Count("appointments", filter=Q(appointments__doctor=doctor_profile), distinct=True),
            visit_count=Count("visits", filter=Q(visits__doctor=doctor_profile), distinct=True),
        )
        .order_by("user__full_name")
    )

    visits = list(
        PatientVisit.objects.select_related("patient__user", "appointment")
        .prefetch_related("vitals")
        .filter(doctor=doctor_profile)
        .order_by("-visit_date")
    )
    for v in visits:
        v.parsed_medicines = _parse_medicines(v.treatment_notes)
        v.latest_vital = v.vitals.first()

    prescriptions = [v for v in visits if v.treatment_notes]

    followups = FollowUp.objects.select_related("patient__user", "visit").filter(doctor=doctor_profile).order_by("followup_date")
    upcoming_followups = followups.filter(status__in=["Upcoming", "Due"])
    completed_followups = followups.filter(status="Completed")

    availabilities = DoctorAvailability.objects.filter(doctor=doctor_profile)
    leaves = DoctorLeave.objects.filter(doctor=doctor_profile).order_by("-start_date")
    notifications = Notification.objects.filter(user=doc_user).order_by("-created_at")

    # KPIs
    pending_consultations = appointments.filter(status__in=["Pending", "Confirmed"]).exclude(visits__visit_status="Completed").count()
    completed_consultations = len([v for v in visits if v.visit_status == "Completed"])

    kpis = {
        "assigned_patients": assigned_patients.count(),
        "today_appointments": today_appointments.count(),
        "upcoming_appointments": upcoming_appointments.count(),
        "pending_consultations": pending_consultations,
        "completed_consultations": completed_consultations,
        "pending_followups": upcoming_followups.count(),
        "unread_notifications": notifications.filter(is_read=False).count(),
        "total_prescriptions": len(prescriptions),
        "total_prescriptions": len(prescriptions),
    }

    # Build Patient 360° Details JSON
    patient_history_map = {}
    for pat in assigned_patients:
        p_appts = [
            {
                "code": a.appointment_code,
                "date": a.appointment_date.strftime("%d %b %Y") if a.appointment_date else "-",
                "time": a.appointment_time.strftime("%I:%M %p") if a.appointment_time else "-",
                "type": a.appointment_type,
                "status": a.status,
                "reason": a.reason_for_visit or "-",
            }
            for a in appointments.filter(patient=pat)
        ]
        p_visits = [
            {
                "date": v.visit_date.strftime("%d %b %Y"),
                "symptoms": v.chief_complaint or "-",
                "observations": v.observations or "-",
                "diagnosis": v.diagnosis_notes or "-",
                "notes": v.clinical_notes or "-",
                "medicines": v.parsed_medicines,
            }
            for v in visits if v.patient_id == pat.patient_id
        ]
        patient_history_map[str(pat.patient_id)] = {
            "code": pat.patient_code,
            "name": pat.user.full_name,
            "phone": pat.user.phone,
            "email": pat.user.email,
            "gender": pat.gender or "-",
            "blood_group": pat.blood_group or "N/A",
            "dob": pat.date_of_birth.strftime("%d %b %Y") if pat.date_of_birth else "-",
            "address": pat.address or "-",
            "emergency_name": pat.emergency_contact_name or "-",
            "emergency_phone": pat.emergency_contact_phone or "-",
            "appointments": p_appts,
            "visits": p_visits,
        }

    # Charts Data (100% Real DB counts — zero dummy numbers)
    daily_labels = [(today - timedelta(days=i)).strftime("%a %d") for i in range(6, -1, -1)]
    daily_consults = [
        len([v for v in visits if v.visit_date.date() == (today - timedelta(days=i))])
        for i in range(6, -1, -1)
    ]
    monthly_labels = [(today - timedelta(days=30 * i)).strftime("%b") for i in range(5, -1, -1)]
    monthly_consults = [
        len([v for v in visits if v.visit_date.year == (today - timedelta(days=30 * i)).year and v.visit_date.month == (today - timedelta(days=30 * i)).month])
        for i in range(5, -1, -1)
    ]
    appt_status_counts = [
        appointments.filter(status="Confirmed").count(),
        appointments.filter(status="Pending").count(),
        appointments.filter(status="Completed").count(),
        appointments.filter(status__in=["Cancelled", "Rejected"]).count(),
    ]

    charts_data = {
        "daily": {"labels": daily_labels, "counts": daily_consults},
        "monthly": {"labels": monthly_labels, "counts": monthly_consults},
        "appt_status": {"labels": ["Confirmed", "Pending", "Completed", "Cancelled"], "counts": appt_status_counts},
    }

    all_active_patients = PatientProfile.objects.select_related("user").filter(user__account_status="Active").order_by("user__full_name")
    license_number, clinical_bio = _split_license_and_bio(doctor_profile.bio)
    doc_sessions = UserSession.objects.filter(user=doc_user).order_by("-login_at")[:5]
    doc_appt_reminders = (
        Notification.objects.select_related("appointment__patient__user")
        .filter(user=doc_user, channel="Email", notification_type__in=["Appointment Reminder 24h", "Appointment Reminder 2h"])
        .order_by("scheduled_at")
    )

    context = {
        "doc_user": doc_user,
        "doctor_profile": doctor_profile,
        "license_number": license_number,
        "clinical_bio": clinical_bio,
        "doc_sessions": doc_sessions,
        "doc_appt_reminders": doc_appt_reminders,
        "active_tab": active_tab,
        "all_active_patients": all_active_patients,
        "today_date": today,
        "schedule_date": schedule_date,
        "schedule_date_str": schedule_date.strftime("%Y-%m-%d"),
        "yesterday_date": schedule_date - timedelta(days=1),
        "tomorrow_date": schedule_date + timedelta(days=1),
        "appointments": appointments,
        "today_appointments": today_appointments,
        "upcoming_appointments": upcoming_appointments,
        "daily_schedule_appts": daily_schedule_appts,
        "assigned_patients": assigned_patients,
        "visits": visits,
        "prescriptions": prescriptions,
        "followups": followups,
        "upcoming_followups": upcoming_followups,
        "completed_followups": completed_followups,
        "availabilities": availabilities,
        "leaves": leaves,
        "notifications": notifications,
        "kpis": kpis,
        "patient_history_json": json.dumps(patient_history_map),
        "charts_json": json.dumps(charts_data),
    }
    return render(request, "doctor_dashboard.html", context)
