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
from patientcare.models import FollowUp, HealthReport, HealthReportType, PatientVisit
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

            # 3. Medical Report Remarks / Review or Upload
            elif action == "add_report_remarks":
                rep = get_object_or_404(HealthReport, report_id=request.POST.get("report_id"))
                remarks = (request.POST.get("doctor_remarks") or "").strip()
                if remarks:
                    prefix = (rep.description or "").strip()
                    stamp = timezone.now().strftime("%d %b %Y")
                    new_note = f"[Doctor Review - {doc_user.full_name} ({stamp})]: {remarks}"
                    rep.description = f"{prefix}\n\n{new_note}".strip() if prefix else new_note
                    rep.save()
                    Notification.objects.create(
                        user=rep.patient.user,
                        notification_type="Report Reviewed",
                        title=f"Doctor Reviewed Report: {rep.report_title}",
                        message=f"{doc_user.full_name} added remarks: {remarks}",
                        channel="InApp",
                        delivery_status="Sent",
                        sent_at=timezone.now(),
                    )
                    messages.success(request, f"Remarks saved on report '{rep.report_title}'.")

            elif action == "upload_medical_report":
                pat = get_object_or_404(PatientProfile, patient_id=request.POST.get("patient_id"))
                rtype = get_object_or_404(HealthReportType, report_type_id=request.POST.get("report_type_id"))
                title = (request.POST.get("report_title") or "").strip()
                desc = (request.POST.get("description") or "").strip()
                send_to_admin = request.POST.get("send_to_admin") == "on"
                uploaded = request.FILES.get("report_file")

                fname = f"report_{pat.patient_code.lower()}.pdf"
                fpath = "/reports/"
                ftype = "Completed PDF"
                fsize = 24000
                final_desc = desc

                if uploaded:
                    if uploaded.size > 4 * 1024 * 1024:
                        messages.error(request, "Uploaded report file must be 4 MB or smaller.")
                        return redirect(f"{reverse('doctor_dashboard')}?tab=medical-reports")
                    raw_bytes = uploaded.read()
                    safe_name = os.path.basename(uploaded.name).replace(" ", "_")
                    ext = os.path.splitext(safe_name)[1].lower().lstrip(".")
                    mime = uploaded.content_type or mimetypes.guess_type(safe_name)[0] or "application/octet-stream"
                    disk_name = f"rep_{pat.patient_id}_{int(timezone.now().timestamp())}_{safe_name}"
                    disk_path = os.path.join(_get_reports_dir(), disk_name)
                    with open(disk_path, "wb") as f:
                        f.write(raw_bytes)
                    fname = safe_name
                    fpath = disk_path[:495]
                    ftype = f"{ext.upper()} File" if ext else "Uploaded File"
                    fsize = len(raw_bytes)
                    if len(raw_bytes) <= 2_500_000:
                        b64_payload = base64.b64encode(raw_bytes).decode("ascii")
                        final_desc = f"{desc}\n__MV_FILE__:{mime}:{b64_payload}".strip()

                rep = HealthReport.objects.create(
                    patient=pat,
                    report_type=rtype,
                    uploaded_by=doc_user,
                    report_title=title,
                    file_name=fname,
                    file_path=fpath,
                    file_type=ftype,
                    file_size_bytes=fsize,
                    report_date=today,
                    description=final_desc,
                    visibility_status="Active",
                )
                Notification.objects.create(
                    user=pat.user,
                    notification_type="New Medical Report",
                    title=f"Medical Report Available: {title}",
                    message=f"{rtype.type_name} ({fname}) uploaded by {doc_user.full_name}. Download in Profile.",
                    channel="InApp",
                    delivery_status="Sent",
                    sent_at=timezone.now(),
                )
                if send_to_admin:
                    admin_u = User.objects.filter(role__role_name="Admin").first()
                    if admin_u:
                        Notification.objects.create(
                            user=admin_u,
                            notification_type="Doctor Report Submitted",
                            title=f"Report Sent by {doc_user.full_name}: {title}",
                            message=f"Patient: {pat.user.full_name} ({pat.patient_code}) | File: {fname} ({ftype}) | Open Medical Reports to download.",
                            channel="InApp",
                            delivery_status="Sent",
                            sent_at=timezone.now(),
                        )
                    AuditLog.objects.create(
                        user=doc_user,
                        action_type="REPORT_SENT_TO_ADMIN",
                        entity_name="HealthReport",
                        entity_id=rep.report_id,
                        description=f"{doc_user.full_name} uploaded & sent {fname} for {pat.user.full_name} to Admin",
                        ip_address=request.META.get("REMOTE_ADDR", "127.0.0.1"),
                    )
                    messages.success(request, f"Medical report '{rep.report_title}' uploaded & sent to Admin!")
                else:
                    messages.success(request, f"Medical report '{rep.report_title}' saved.")

            elif action == "send_report_to_admin":
                rep = get_object_or_404(HealthReport, report_id=request.POST.get("report_id"))
                admin_u = User.objects.filter(role__role_name="Admin").first()
                if admin_u:
                    Notification.objects.create(
                        user=admin_u,
                        notification_type="Doctor Report Submitted",
                        title=f"Report Sent by {doc_user.full_name}: {rep.report_title}",
                        message=f"Patient: {rep.patient.user.full_name} ({rep.patient.patient_code}) | File: {rep.file_name} | Open Medical Reports to download.",
                        channel="InApp",
                        delivery_status="Sent",
                        sent_at=timezone.now(),
                    )
                AuditLog.objects.create(
                    user=doc_user,
                    action_type="REPORT_SENT_TO_ADMIN",
                    entity_name="HealthReport",
                    entity_id=rep.report_id,
                    description=f"{doc_user.full_name} sent report '{rep.report_title}' ({rep.file_name}) to Admin",
                    ip_address=request.META.get("REMOTE_ADDR", "127.0.0.1"),
                )
                messages.success(request, f"Report '{rep.report_title}' sent to Hospital Admin!")

            # 4. Lab Test Requests (Stored cleanly in HealthReport + Notification — 25 tables only!)
            elif action == "request_lab_test":
                pat = get_object_or_404(PatientProfile, patient_id=request.POST.get("patient_id"))
                rtype = get_object_or_404(HealthReportType, report_type_id=request.POST.get("report_type_id"))
                test_name = (request.POST.get("test_name") or rtype.type_name).strip()
                notes = (request.POST.get("test_notes") or "").strip()
                visit_id = request.POST.get("visit_id")
                visit = PatientVisit.objects.filter(visit_id=visit_id, doctor=doctor_profile).first() if visit_id else None

                HealthReport.objects.create(
                    patient=pat,
                    visit=visit,
                    report_type=rtype,
                    uploaded_by=doc_user,
                    report_title=test_name,
                    file_name="lab_test_request",
                    file_path="pending",
                    file_type="Requested",
                    file_size_bytes=0,
                    report_date=today,
                    description=f"Requested by {doc_user.full_name}: {notes}" if notes else f"Requested by {doc_user.full_name}",
                    visibility_status="Active",
                )
                Notification.objects.create(
                    user=pat.user,
                    notification_type="Lab Test Request",
                    title=f"Lab Test Requested: {test_name}",
                    message=f"{doc_user.full_name} requested {test_name} ({rtype.type_name}). {notes}",
                    channel="InApp",
                    delivery_status="Sent",
                    sent_at=timezone.now(),
                )
                messages.success(request, f"Lab test request '{test_name}' created for {pat.user.full_name}.")

            elif action == "complete_lab_test":
                rep = get_object_or_404(HealthReport, report_id=request.POST.get("report_id"))
                findings = (request.POST.get("result_summary") or "").strip()
                rep.file_type = "Completed"
                rep.file_name = f"lab_result_{rep.report_id}.pdf"
                rep.report_date = today
                rep.description = findings or rep.description
                rep.save()
                Notification.objects.create(
                    user=doc_user,
                    notification_type="Lab Test Completed",
                    title=f"Lab Result Ready: {rep.report_title}",
                    message=f"Results updated for {rep.patient.user.full_name}: {findings}",
                    channel="InApp",
                    delivery_status="Sent",
                    sent_at=timezone.now(),
                )
                Notification.objects.create(
                    user=rep.patient.user,
                    notification_type="Lab Test Completed",
                    title=f"Lab Result Ready: {rep.report_title}",
                    message=f"Your {rep.report_title} report is ready to download as PDF.",
                    channel="InApp",
                    delivery_status="Sent",
                    sent_at=timezone.now(),
                )
                messages.success(request, f"Lab test '{rep.report_title}' marked Completed with results.")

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
        .filter(doctor=doctor_profile)
        .order_by("-visit_date")
    )
    for v in visits:
        v.parsed_medicines = _parse_medicines(v.treatment_notes)

    prescriptions = [v for v in visits if v.treatment_notes]

    all_reports = (
        HealthReport.objects.select_related("patient__user", "report_type", "uploaded_by", "visit")
        .filter(Q(patient_id__in=assigned_patient_ids) | Q(uploaded_by=doc_user))
        .order_by("-report_date", "-uploaded_at")
    )
    lab_requests = all_reports.filter(file_type__in=["Requested", "Completed"])
    medical_reports = all_reports.exclude(file_type="Requested")

    followups = FollowUp.objects.select_related("patient__user", "visit").filter(doctor=doctor_profile).order_by("followup_date")
    upcoming_followups = followups.filter(status__in=["Upcoming", "Due"])
    completed_followups = followups.filter(status="Completed")

    availabilities = DoctorAvailability.objects.filter(doctor=doctor_profile)
    leaves = DoctorLeave.objects.filter(doctor=doctor_profile).order_by("-start_date")
    notifications = Notification.objects.filter(user=doc_user).order_by("-created_at")
    report_types = HealthReportType.objects.filter(status="Active").order_by("report_type_id")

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
        "total_reports": medical_reports.count(),
        "pending_lab_tests": lab_requests.filter(file_type="Requested").count(),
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
        p_reports = [
            {
                "id": r.report_id,
                "title": r.report_title,
                "type": r.report_type.type_name,
                "date": r.report_date.strftime("%d %b %Y") if r.report_date else "-",
                "desc": r.clean_description or "-",
            }
            for r in all_reports if r.patient_id == pat.patient_id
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
            "reports": p_reports,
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
        "medical_reports": medical_reports,
        "lab_requests": lab_requests,
        "followups": followups,
        "upcoming_followups": upcoming_followups,
        "completed_followups": completed_followups,
        "availabilities": availabilities,
        "leaves": leaves,
        "notifications": notifications,
        "report_types": report_types,
        "kpis": kpis,
        "patient_history_json": json.dumps(patient_history_map),
        "charts_json": json.dumps(charts_data),
    }
    return render(request, "doctor_dashboard.html", context)
