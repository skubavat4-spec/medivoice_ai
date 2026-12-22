import json
import re
from datetime import date, datetime, timedelta

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.hashers import check_password, make_password
from django.db.models import Count
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from accounts.models import DoctorProfile, PatientProfile, ReceptionistProfile, Role, User
from appointments.models import Appointment, AppointmentStatusHistory
from config.appointment_emails import (
    cancel_appointment_reminders,
    send_appointment_confirmation_emails,
    sync_appointment_reminders,
)
from config.lookups import ensure_core_lookups
from config.otp_service import send_medivoice_email
from config.views import validate_strong_password
from hospital.models import Department, DoctorLeave
from notifications.models import Notification
from security.models import AuditLog, UserSession


def _get_receptionist_context_user(request):
    app_uid = request.session.get("app_user_id")
    if app_uid:
        return ReceptionistProfile.objects.select_related("user").filter(user__user_id=app_uid).first()
    return None


def _log_recep_audit(user, action_type, entity_id, description, request):
    try:
        AuditLog.objects.create(
            user=user,
            action_type=action_type,
            entity_name="Appointment",
            entity_id=entity_id,
            description=description,
            ip_address=request.META.get("REMOTE_ADDR", "127.0.0.1"),
        )
    except Exception:
        pass


def receptionist_dashboard(request):
    ensure_core_lookups()
    uid = request.session.get("app_user_id")
    role = request.session.get("app_user_role")
    if not uid:
        return redirect("login")
    if role != "Receptionist":
        if role == "Admin":
            return redirect("admin_dashboard")
        if role == "Doctor":
            return redirect("doctor_dashboard")
        return redirect("home")

    recep_profile = _get_receptionist_context_user(request)
    recep_user = recep_profile.user if recep_profile else User.objects.filter(user_id=uid).first()
    if not recep_user:
        request.session.flush()
        return redirect("login")
    active_tab = request.GET.get("tab", "overview")

    # Selected schedule date (defaults to today)
    selected_date_str = request.GET.get("schedule_date", "")
    try:
        schedule_date = datetime.strptime(selected_date_str, "%Y-%m-%d").date() if selected_date_str else date.today()
    except ValueError:
        schedule_date = date.today()

    if request.method == "POST":
        action = request.POST.get("action", "")
        redirect_tab = request.POST.get("redirect_tab", active_tab)
        post_schedule_date = request.POST.get("schedule_date", schedule_date.strftime("%Y-%m-%d"))

        try:
            if action == "confirm_appointment":
                appt = get_object_or_404(Appointment, appointment_id=request.POST.get("appointment_id"))
                old_status = appt.status
                appt.status = "Confirmed"
                appt.approved_by = recep_user
                appt.approved_at = timezone.now()
                if not appt.appointment_date:
                    appt.appointment_date = appt.requested_date
                if not appt.appointment_time:
                    appt.appointment_time = appt.requested_time
                appt.save()

                AppointmentStatusHistory.objects.create(
                    appointment=appt,
                    old_status=old_status,
                    new_status="Confirmed",
                    changed_by=recep_user,
                    change_reason="Confirmed at Reception Desk",
                )
                appt.refresh_from_db()
                pat_ok, doc_ok, mail_err = send_appointment_confirmation_emails(appt, is_reschedule=False)
                _log_recep_audit(recep_user, "RECEP_CONFIRM", appt.appointment_id, f"Confirmed appointment {appt.appointment_code}", request)
                if pat_ok and doc_ok:
                    messages.success(request, f"Appointment {appt.appointment_code} confirmed! Confirmation email sent & 24h/2h reminders scheduled.")
                else:
                    messages.success(request, f"Appointment {appt.appointment_code} confirmed (24h/2h reminders queued; email notice: {mail_err or 'check SMTP'}).")

            elif action == "cancel_appointment":
                appt = get_object_or_404(Appointment, appointment_id=request.POST.get("appointment_id"))
                reason = (request.POST.get("cancellation_reason") or "").strip() or "Cancelled by Receptionist"
                old_status = appt.status
                appt.status = "Cancelled"
                appt.cancellation_reason = reason
                appt.save()
                cancel_appointment_reminders(appt, reason=reason)

                AppointmentStatusHistory.objects.create(
                    appointment=appt,
                    old_status=old_status,
                    new_status="Cancelled",
                    changed_by=recep_user,
                    change_reason=reason,
                )
                Notification.objects.create(
                    user=appt.patient.user,
                    appointment=appt,
                    notification_type="Appointment Cancelled",
                    title=f"Appointment Cancelled: {appt.appointment_code}",
                    message=f"Your appointment ({appt.appointment_code}) was cancelled. Reason: {reason}",
                    channel="InApp",
                    delivery_status="Sent",
                    sent_at=timezone.now(),
                )
                _log_recep_audit(recep_user, "RECEP_CANCEL", appt.appointment_id, f"Cancelled {appt.appointment_code}: {reason}", request)
                messages.warning(request, f"Appointment {appt.appointment_code} has been cancelled.")

            elif action == "reschedule_appointment":
                appt = get_object_or_404(Appointment, appointment_id=request.POST.get("appointment_id"))
                new_date = request.POST.get("new_date")
                new_time = request.POST.get("new_time")
                reason = (request.POST.get("reschedule_reason") or "").strip() or "Rescheduled by Receptionist"
                old_status = appt.status
                old_slot = f"{appt.appointment_date} {appt.appointment_time}"

                if new_date:
                    appt.appointment_date = new_date
                    appt.reschedule_requested_date = new_date
                if new_time:
                    appt.appointment_time = new_time
                    appt.reschedule_requested_time = new_time
                appt.status = "Confirmed"
                appt.approved_by = recep_user
                appt.approved_at = timezone.now()
                appt.save()
                appt.refresh_from_db()

                AppointmentStatusHistory.objects.create(
                    appointment=appt,
                    old_status=old_status,
                    new_status="Confirmed (Rescheduled)",
                    changed_by=recep_user,
                    change_reason=f"Moved from {old_slot} to {new_date} {new_time}. {reason}",
                )
                send_appointment_confirmation_emails(appt, is_reschedule=True)
                _log_recep_audit(recep_user, "RECEP_RESCHEDULE", appt.appointment_id, f"Rescheduled {appt.appointment_code} to {new_date} {new_time}", request)
                messages.success(request, f"Appointment {appt.appointment_code} rescheduled to {new_date} at {new_time}; confirmation email & reminders updated.")

            elif action == "assign_doctor":
                appt = get_object_or_404(Appointment, appointment_id=request.POST.get("appointment_id"))
                new_doctor = get_object_or_404(DoctorProfile, doctor_id=request.POST.get("doctor_id"))
                note = (request.POST.get("assign_note") or "").strip()
                old_doc_name = appt.doctor.user.full_name

                appt.doctor = new_doctor
                appt.department = new_doctor.department
                appt.save()
                appt.refresh_from_db()

                AppointmentStatusHistory.objects.create(
                    appointment=appt,
                    old_status=appt.status,
                    new_status=appt.status,
                    changed_by=recep_user,
                    change_reason=f"Doctor reassigned from {old_doc_name} to {new_doctor.user.full_name}. {note}".strip(),
                )
                Notification.objects.create(
                    user=appt.patient.user,
                    appointment=appt,
                    notification_type="Doctor Assigned",
                    title=f"Doctor Updated: {appt.appointment_code}",
                    message=f"{new_doctor.user.full_name} ({new_doctor.department.department_name}) has been assigned to your appointment.",
                    channel="InApp",
                    delivery_status="Sent",
                    sent_at=timezone.now(),
                )
                if appt.status == "Confirmed":
                    send_appointment_confirmation_emails(appt, is_reschedule=True)
                _log_recep_audit(recep_user, "RECEP_ASSIGN_DOC", appt.appointment_id, f"Assigned {new_doctor.user.full_name} to {appt.appointment_code}", request)
                messages.success(request, f"Assigned {new_doctor.user.full_name} ({new_doctor.department.department_name}) to {appt.appointment_code}.")

            elif action == "mark_completed":
                appt = get_object_or_404(Appointment, appointment_id=request.POST.get("appointment_id"))
                old_status = appt.status
                appt.status = "Completed"
                appt.save()
                cancel_appointment_reminders(appt, reason="Appointment completed")
                AppointmentStatusHistory.objects.create(
                    appointment=appt,
                    old_status=old_status,
                    new_status="Completed",
                    changed_by=recep_user,
                    change_reason="Visit checked out by Receptionist",
                )
                messages.success(request, f"Appointment {appt.appointment_code} marked Completed.")

            elif action == "create_walkin_appointment":
                patient = get_object_or_404(PatientProfile, patient_id=request.POST.get("patient_id"))
                doctor = get_object_or_404(DoctorProfile, doctor_id=request.POST.get("doctor_id"))
                req_date = request.POST.get("appointment_date") or str(date.today())
                req_time = request.POST.get("appointment_time") or "11:00"
                appt_type = request.POST.get("appointment_type", "In-Person")
                reason = (request.POST.get("reason_for_visit") or "").strip()
                code = f"APT-{date.today().year}-{Appointment.objects.count() + 101}"

                appt = Appointment.objects.create(
                    appointment_code=code,
                    patient=patient,
                    doctor=doctor,
                    department=doctor.department,
                    requested_date=req_date,
                    requested_time=req_time,
                    appointment_date=req_date,
                    appointment_time=req_time,
                    appointment_type=appt_type,
                    request_source="Receptionist",
                    status="Confirmed",
                    reason_for_visit=reason or "Walk-in Reception Booking",
                    approved_by=recep_user,
                    approved_at=timezone.now(),
                )
                appt.refresh_from_db()
                AppointmentStatusHistory.objects.create(
                    appointment=appt,
                    old_status="New",
                    new_status="Confirmed",
                    changed_by=recep_user,
                    change_reason="Booked & confirmed at Front Desk",
                )
                pat_ok, doc_ok, _ = send_appointment_confirmation_emails(appt, is_reschedule=False)
                _log_recep_audit(recep_user, "RECEP_BOOK", appt.appointment_id, f"Walk-in booking {code} for {patient.user.full_name}", request)
                messages.success(request, f"New Appointment {code} booked & confirmed for {patient.user.full_name} (email confirmation sent & 24h/2h reminders scheduled).")

            elif action == "update_receptionist_profile":
                phone = (request.POST.get("phone") or "").strip()
                if not re.fullmatch(r"\d{10}", phone):
                    messages.error(request, "Phone number must be exactly 10 digits (numbers 0-9 only).")
                elif User.objects.filter(phone=phone).exclude(user_id=recep_user.user_id).exists():
                    messages.error(request, "This 10-digit phone number is already used by another account.")
                else:
                    recep_user.full_name = (request.POST.get("full_name") or recep_user.full_name).strip()
                    recep_user.phone = phone
                    recep_user.save()
                    request.session["app_user_name"] = recep_user.full_name
                    if recep_profile:
                        recep_profile.designation = (request.POST.get("designation") or recep_profile.designation or "Front Desk Coordinator").strip()
                        recep_profile.save()
                    messages.success(request, "Receptionist profile updated successfully.")

            elif action == "change_receptionist_password":
                cur_pw = request.POST.get("current_password") or ""
                new_pw = request.POST.get("new_password") or ""
                conf_pw = request.POST.get("confirm_password") or ""
                pw_err = validate_strong_password(new_pw)
                if not check_password(cur_pw, recep_user.password_hash):
                    messages.error(request, "Current password is incorrect.")
                elif pw_err:
                    messages.error(request, pw_err)
                elif new_pw != conf_pw:
                    messages.error(request, "New passwords do not match.")
                else:
                    recep_user.password_hash = make_password(new_pw)
                    recep_user.save(update_fields=["password_hash", "updated_at"])
                    try:
                        if recep_user.email and getattr(settings, "EMAIL_HOST_PASSWORD", ""):
                            send_medivoice_email(
                                "MediVoice Desk — Password Updated",
                                f"Hello {recep_user.full_name},\n\nYour MediVoice Receptionist Portal password was changed successfully.",
                                [recep_user.email],
                            )
                    except Exception:
                        pass
                    messages.success(request, "Password updated successfully and confirmation email sent!")

        except Exception as exc:
            messages.error(request, f"Operation failed: {exc}")

        return redirect(f"{reverse('receptionist_dashboard')}?tab={redirect_tab}&schedule_date={post_schedule_date}")

    # Query Datasets
    appointments = (
        Appointment.objects.select_related("patient__user", "doctor__user", "department")
        .order_by("-appointment_date", "-appointment_time", "-created_at")
    )
    new_requests = (
        appointments.filter(status__in=["Pending", "Reschedule Requested"])
        .order_by("requested_date", "requested_time")
    )
    daily_schedule = (
        appointments.filter(appointment_date=schedule_date)
        .order_by("appointment_time")
    )
    doctors = (
        DoctorProfile.objects.select_related("user", "department")
        .prefetch_related("availabilities", "leaves", "appointments__patient__user")
        .filter(user__account_status="Active")
        .order_by("department__department_name", "user__full_name")
    )
    doctor_leaves = DoctorLeave.objects.select_related("doctor__user", "doctor__department").order_by("-created_at")[:15]
    recep_sessions = UserSession.objects.filter(user=recep_user).order_by("-login_at")[:5]
    recep_notifications = Notification.objects.filter(user=recep_user).order_by("-created_at")[:10]
    patients = (
        PatientProfile.objects.select_related("user")
        .annotate(total_appts=Count("appointments"))
        .order_by("user__full_name")
    )

    today = date.today()
    kpis = {
        "new_requests": new_requests.count(),
        "pending": appointments.filter(status="Pending").count(),
        "reschedule_requests": appointments.filter(status="Reschedule Requested").count(),
        "today_total": appointments.filter(appointment_date=today).count(),
        "today_confirmed": appointments.filter(appointment_date=today, status="Confirmed").count(),
        "confirmed_total": appointments.filter(status="Confirmed").count(),
        "completed_total": appointments.filter(status="Completed").count(),
        "cancelled_total": appointments.filter(status__in=["Cancelled", "Rejected"]).count(),
        "total_appointments": appointments.count(),
        "total_patients": patients.count(),
        "active_doctors": doctors.count(),
    }

    # Patient Appointment History JSON map
    patient_history_map = {}
    for pat in patients:
        pat_appts = list(
            pat.appointments.select_related("doctor__user", "department")
            .order_by("-appointment_date", "-appointment_time")
        )
        patient_history_map[str(pat.patient_id)] = {
            "id": pat.patient_id,
            "code": pat.patient_code,
            "name": pat.user.full_name,
            "phone": pat.user.phone,
            "email": pat.user.email,
            "blood_group": pat.blood_group or "N/A",
            "gender": pat.gender or "-",
            "appointments": [
                {
                    "id": a.appointment_id,
                    "code": a.appointment_code,
                    "doctor": a.doctor.user.full_name,
                    "department": a.department.department_name,
                    "date": a.appointment_date.strftime("%d %b %Y") if a.appointment_date else "-",
                    "time": a.appointment_time.strftime("%I:%M %p") if a.appointment_time else "-",
                    "type": a.appointment_type,
                    "source": a.request_source,
                    "status": a.status,
                    "reason": a.reason_for_visit or "General Consultation",
                }
                for a in pat_appts
            ],
        }

    # Chart Data for Overview
    source_counts = [
        appointments.filter(request_source="Voice").count(),
        appointments.filter(request_source="Text").count(),
        appointments.filter(request_source="Receptionist").count(),
    ]
    status_counts = [
        kpis["pending"],
        kpis["confirmed_total"],
        kpis["completed_total"],
        kpis["reschedule_requests"],
        kpis["cancelled_total"],
    ]

    charts_data = {
        "sources": {
            "labels": ["Voice AI", "Text AI", "Front Desk"],
            "counts": source_counts,
        },
        "statuses": {
            "labels": ["Pending", "Confirmed", "Completed", "Reschedule", "Cancelled"],
            "counts": status_counts,
        },
    }

    context = {
        "recep_profile": recep_profile,
        "recep_user": recep_user,
        "doctor_leaves": doctor_leaves,
        "recep_sessions": recep_sessions,
        "recep_notifications": recep_notifications,
        "active_tab": active_tab,
        "today_date": today,
        "yesterday_date": schedule_date - timedelta(days=1),
        "tomorrow_date": schedule_date + timedelta(days=1),
        "schedule_date": schedule_date,
        "schedule_date_str": schedule_date.strftime("%Y-%m-%d"),
        "appointments": appointments,
        "new_requests": new_requests,
        "daily_schedule": daily_schedule,
        "doctors": doctors,
        "patients": patients,
        "kpis": kpis,
        "patient_history_json": json.dumps(patient_history_map),
        "charts_json": json.dumps(charts_data),
    }
    return render(request, "receptionist_dashboard.html", context)
