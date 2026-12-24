import logging
import os
import sys
import threading
import time
from datetime import datetime, timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from config.otp_service import send_medivoice_email
from notifications.models import Notification

logger = logging.getLogger(__name__)

REMINDER_24H_TYPE = "Appointment Reminder 24h"
REMINDER_2H_TYPE = "Appointment Reminder 2h"
CONFIRM_TYPE = "Appointment Confirmed"

_LAST_DISPATCH_TS = 0.0
_DISPATCH_LOCK = threading.Lock()
_POLLER_STARTED = False


def get_appointment_aware_datetime(appt):
    """Combine appointment_date & appointment_time into timezone-aware local datetime."""
    appt_date = appt.appointment_date or appt.requested_date
    appt_time = appt.appointment_time or appt.requested_time
    if not appt_date or not appt_time:
        return None
    if isinstance(appt_date, str):
        appt_date = datetime.strptime(appt_date[:10], "%Y-%m-%d").date()
    if isinstance(appt_time, str):
        fmt = "%H:%M:%S" if len(appt_time.strip()) > 5 else "%H:%M"
        appt_time = datetime.strptime(appt_time.strip()[:8], fmt).time()
    naive_dt = datetime.combine(appt_date, appt_time)
    if timezone.is_naive(naive_dt):
        return timezone.make_aware(naive_dt, timezone.get_current_timezone())
    return naive_dt


def _format_appt_summary(appt):
    appt_dt = get_appointment_aware_datetime(appt)
    date_str = appt_dt.strftime("%d %b %Y (%A)") if appt_dt else str(appt.requested_date)
    time_str = appt_dt.strftime("%I:%M %p") if appt_dt else str(appt.requested_time)
    return {
        "code": appt.appointment_code,
        "patient_name": appt.patient.user.full_name,
        "patient_email": appt.patient.user.email,
        "patient_phone": appt.patient.user.phone,
        "doctor_name": appt.doctor.user.full_name,
        "doctor_email": appt.doctor.user.email,
        "department": appt.department.department_name,
        "date_str": date_str,
        "time_str": time_str,
        "appt_type": appt.appointment_type,
        "reason": appt.reason_for_visit or "General Consultation",
    }


def _send_and_record(user, appt, ntype, subject, title, text_body, html_body=None):
    """Send email safely and store/update Notification record in existing `notifications` table."""
    now = timezone.now()
    status_val = "Sent"
    err_msg = None
    try:
        if user.email:
            send_medivoice_email(subject, text_body, [user.email], html_body=html_body)
        else:
            status_val = "Failed"
            err_msg = "Missing recipient email address"
    except Exception as exc:
        status_val = "Failed"
        err_msg = str(exc)[:250]
        logger.warning("Appointment email failed for %s (%s): %s", user.email, ntype, exc)

    Notification.objects.create(
        user=user,
        appointment=appt,
        notification_type=ntype,
        title=title[:150],
        message=text_body,
        channel="Email",
        scheduled_at=now,
        sent_at=now if status_val == "Sent" else None,
        delivery_status=status_val,
        error_message=err_msg,
    )
    # Also ensure InApp bell shows the update clearly inside dashboards
    Notification.objects.create(
        user=user,
        appointment=appt,
        notification_type=ntype,
        title=title[:150],
        message=text_body,
        channel="InApp",
        sent_at=now,
        delivery_status="Sent",
    )
    return status_val == "Sent", err_msg


def _build_email_html(badge_text, heading, intro, info, footer_note):
    return (
        "<div style='font-family:Segoe UI,Arial,sans-serif;max-width:580px;margin:0 auto;border:1px solid #e2e8f0;"
        "border-radius:14px;overflow:hidden;background:#ffffff;'>"
        "<div style='background:linear-gradient(135deg,#0b3a4a,#087f8c);padding:20px 24px;color:#ffffff;'>"
        f"<div style='font-size:11px;font-weight:700;letter-spacing:1px;text-transform:uppercase;color:#a5f3fc;'>{badge_text}</div>"
        f"<h2 style='margin:6px 0 0;font-size:20px;'>{heading}</h2>"
        "</div>"
        "<div style='padding:22px 24px;color:#1e293b;'>"
        f"<p style='margin-top:0;font-size:14px;line-height:1.6;'>{intro}</p>"
        "<table style='width:100%;border-collapse:collapse;background:#f8fafc;border-radius:10px;overflow:hidden;font-size:13px;'>"
        f"<tr><td style='padding:9px 12px;color:#64748b;width:36%;border-bottom:1px solid #e2e8f0;'>Appointment ID</td><td style='padding:9px 12px;font-weight:700;border-bottom:1px solid #e2e8f0;'>{info['code']}</td></tr>"
        f"<tr><td style='padding:9px 12px;color:#64748b;border-bottom:1px solid #e2e8f0;'>Patient</td><td style='padding:9px 12px;font-weight:600;border-bottom:1px solid #e2e8f0;'>{info['patient_name']} ({info['patient_phone']})</td></tr>"
        f"<tr><td style='padding:9px 12px;color:#64748b;border-bottom:1px solid #e2e8f0;'>Doctor</td><td style='padding:9px 12px;font-weight:600;border-bottom:1px solid #e2e8f0;'>{info['doctor_name']} ({info['department']})</td></tr>"
        f"<tr><td style='padding:9px 12px;color:#64748b;border-bottom:1px solid #e2e8f0;'>Date &amp; Time</td><td style='padding:9px 12px;font-weight:700;color:#087f8c;border-bottom:1px solid #e2e8f0;'>{info['date_str']} at {info['time_str']}</td></tr>"
        f"<tr><td style='padding:9px 12px;color:#64748b;'>Consultation Type</td><td style='padding:9px 12px;font-weight:600;'>{info['appt_type']} — {info['reason']}</td></tr>"
        "</table>"
        f"<p style='margin:18px 0 0;font-size:12px;color:#64748b;'>{footer_note}</p>"
        "</div>"
        "</div>"
    )


def send_appointment_confirmation_emails(appt, is_reschedule=False):
    """Immediately email both Patient and Doctor when an appointment is Confirmed/Rescheduled, and schedule 24h & 2h reminders."""
    info = _format_appt_summary(appt)
    action_label = "Rescheduled & Confirmed" if is_reschedule else "Confirmed"
    badge = "APPOINTMENT RESCHEDULED" if is_reschedule else "APPOINTMENT CONFIRMED"

    pat_subj = f"MediVoice AI — Appointment {action_label} ({info['code']})"
    pat_text = (
        f"Hello {info['patient_name']},\n\n"
        f"Your hospital appointment {info['code']} has been {action_label.lower()}.\n"
        f"Doctor: {info['doctor_name']} ({info['department']})\n"
        f"Date & Time: {info['date_str']} at {info['time_str']}\n"
        f"Type: {info['appt_type']}\n"
        f"Reason: {info['reason']}\n\n"
        "You will also receive reminder emails 24 hours and 2 hours before your scheduled time.\n"
        "Thank you for choosing MediVoice AI."
    )
    pat_html = _build_email_html(
        badge,
        f"Your Appointment Is {action_label}",
        f"Hello <strong>{info['patient_name']}</strong>, your consultation booking has been verified and confirmed.",
        info,
        "Automatic reminder emails will be sent <strong>24 hours</strong> and <strong>2 hours</strong> prior to your visit.",
    )
    pat_ok, pat_err = _send_and_record(
        appt.patient.user,
        appt,
        "Appointment Rescheduled" if is_reschedule else CONFIRM_TYPE,
        pat_subj,
        f"Appointment {action_label}: {info['code']}",
        pat_text,
        pat_html,
    )

    doc_subj = f"MediVoice MD — {action_label} Patient Slot ({info['code']})"
    doc_text = (
        f"Hello {info['doctor_name']},\n\n"
        f"Appointment {info['code']} has been {action_label.lower()} on your clinical schedule.\n"
        f"Patient: {info['patient_name']} (Phone: {info['patient_phone']})\n"
        f"Date & Time: {info['date_str']} at {info['time_str']}\n"
        f"Type: {info['appt_type']}\n"
        f"Reason: {info['reason']}\n\n"
        "Reminder emails will also be sent 24 hours and 2 hours before the appointment."
    )
    doc_html = _build_email_html(
        f"DOCTOR SCHEDULE • {badge}",
        f"Patient Appointment {action_label}",
        f"Hello <strong>{info['doctor_name']}</strong>, a confirmed consultation has been added to your schedule.",
        info,
        "MediVoice AI will automatically send reminders <strong>24 hours</strong> and <strong>2 hours</strong> before the appointment.",
    )
    doc_ok, doc_err = _send_and_record(
        appt.doctor.user,
        appt,
        "Appointment Rescheduled" if is_reschedule else CONFIRM_TYPE,
        doc_subj,
        f"Schedule {action_label}: {info['code']} ({info['patient_name']})",
        doc_text,
        doc_html,
    )

    sync_appointment_reminders(appt, reset_pending=is_reschedule)
    return pat_ok, doc_ok, (pat_err or doc_err)


def cancel_appointment_reminders(appt, reason="Appointment no longer active"):
    """Remove or cancel unsent Pending 24h/2h reminders if appointment is Cancelled/Rejected/Completed."""
    Notification.objects.filter(
        appointment=appt,
        channel="Email",
        delivery_status="Pending",
        notification_type__in=[REMINDER_24H_TYPE, REMINDER_2H_TYPE],
    ).delete()


def sync_appointment_reminders(appt, reset_pending=False):
    """Ensure 24h and 2h Pending email reminder rows exist for both Patient and Doctor."""
    if appt.status != "Confirmed":
        cancel_appointment_reminders(appt)
        return

    appt_dt = get_appointment_aware_datetime(appt)
    if not appt_dt:
        return

    if reset_pending:
        Notification.objects.filter(
            appointment=appt,
            channel="Email",
            notification_type__in=[REMINDER_24H_TYPE, REMINDER_2H_TYPE],
        ).delete()

    now = timezone.now()
    if appt_dt <= now:
        cancel_appointment_reminders(appt, reason="Appointment time passed")
        return

    info = _format_appt_summary(appt)
    targets = [
        (REMINDER_24H_TYPE, appt_dt - timedelta(hours=24), "24 Hours Remaining"),
        (REMINDER_2H_TYPE, appt_dt - timedelta(hours=2), "2 Hours Remaining"),
    ]
    recipients = [appt.patient.user, appt.doctor.user]

    for ntype, sched_at, label in targets:
        # Don't queue the 24h reminder if we're already inside the final 2-hour window
        if ntype == REMINDER_24H_TYPE and now >= (appt_dt - timedelta(hours=2)):
            continue
        for usr in recipients:
            exists = Notification.objects.filter(
                appointment=appt,
                user=usr,
                channel="Email",
                notification_type=ntype,
            ).exists()
            if not exists:
                Notification.objects.create(
                    user=usr,
                    appointment=appt,
                    notification_type=ntype,
                    title=f"Reminder ({label}): {info['code']}",
                    message=f"Upcoming appointment {info['code']} on {info['date_str']} at {info['time_str']}.",
                    channel="Email",
                    scheduled_at=sched_at,
                    delivery_status="Pending",
                )

    # Dispatch immediately if any scheduled window is already due (e.g. confirmed 10h or 1h before slot)
    dispatch_due_reminders_for_appointment(appt)


def _send_reminder_notification(notif):
    appt = notif.appointment
    usr = notif.user
    if not appt or appt.status != "Confirmed":
        notif.delete()
        return False

    appt_dt = get_appointment_aware_datetime(appt)
    now = timezone.now()
    if not appt_dt or appt_dt <= now:
        notif.delivery_status = "Failed"
        notif.error_message = "Appointment slot already passed"
        notif.save(update_fields=["delivery_status", "error_message"])
        return False

    if notif.notification_type == REMINDER_24H_TYPE and now >= (appt_dt - timedelta(hours=2)):
        # Already inside the 2h reminder window — drop stale 24h pending row so user gets the crisp 2h alert instead
        notif.delete()
        return False

    info = _format_appt_summary(appt)
    is_patient = usr.user_id == appt.patient.user_id
    is_2h = notif.notification_type == REMINDER_2H_TYPE
    window_label = "Final 2-Hour Reminder" if is_2h else "24-Hour Reminder"
    time_hint = "starts in about 2 hours" if is_2h else "is scheduled within the next 24 hours"

    if is_patient:
        subj = f"MediVoice AI — {window_label}: Appointment Today/Upcoming ({info['code']})" if is_2h else f"MediVoice AI — {window_label}: Upcoming Appointment ({info['code']})"
        greeting = f"Hello <strong>{info['patient_name']}</strong>, this is your friendly reminder that your hospital appointment {time_hint}."
        text_body = (
            f"Hello {info['patient_name']},\n\n"
            f"Reminder ({window_label}): Your appointment {info['code']} {time_hint}.\n"
            f"Doctor: {info['doctor_name']} ({info['department']})\n"
            f"Date & Time: {info['date_str']} at {info['time_str']}\n"
            f"Type: {info['appt_type']}\n\n"
            "Please arrive 15 minutes early (or join online on time)."
        )
        footer = "Please arrive 15 minutes before your slot with any previous reports."
    else:
        subj = f"MediVoice MD — {window_label}: Patient Consultation ({info['code']})"
        greeting = f"Hello <strong>{info['doctor_name']}</strong>, this is a clinical reminder that your consultation with <strong>{info['patient_name']}</strong> {time_hint}."
        text_body = (
            f"Hello {info['doctor_name']},\n\n"
            f"Reminder ({window_label}): Patient appointment {info['code']} {time_hint}.\n"
            f"Patient: {info['patient_name']} (Phone: {info['patient_phone']})\n"
            f"Date & Time: {info['date_str']} at {info['time_str']}\n"
            f"Reason: {info['reason']}\n"
        )
        footer = "Open Doctor Portal -> My Appointments to review patient medical history."

    html_body = _build_email_html(
        window_label.upper(),
        f"{window_label}: Appointment {info['code']}",
        greeting,
        info,
        footer,
    )

    try:
        send_medivoice_email(subj, text_body, [usr.email], html_body=html_body)
        notif.delivery_status = "Sent"
        notif.sent_at = now
        notif.error_message = None
        notif.message = text_body
        notif.save(update_fields=["delivery_status", "sent_at", "error_message", "message"])

        # Add InApp reminder too so dashboard bell shows it
        Notification.objects.create(
            user=usr,
            appointment=appt,
            notification_type=notif.notification_type,
            title=f"{window_label}: {info['code']}",
            message=text_body,
            channel="InApp",
            sent_at=now,
            delivery_status="Sent",
        )
        return True
    except Exception as exc:
        notif.delivery_status = "Failed"
        notif.error_message = str(exc)[:250]
        notif.save(update_fields=["delivery_status", "error_message"])
        logger.warning("Failed sending %s to %s: %s", notif.notification_type, usr.email, exc)
        return False


def dispatch_due_reminders_for_appointment(appt):
    now = timezone.now()
    due = list(
        Notification.objects.select_related("user", "appointment__patient__user", "appointment__doctor__user", "appointment__department")
        .filter(
            appointment=appt,
            channel="Email",
            delivery_status="Pending",
            notification_type__in=[REMINDER_24H_TYPE, REMINDER_2H_TYPE],
            scheduled_at__lte=now,
        )
        .order_by("scheduled_at")
    )
    sent_count = 0
    for notif in due:
        if _send_reminder_notification(notif):
            sent_count += 1
    return sent_count


def process_due_appointment_reminders(limit=25):
    """Ensure all Confirmed upcoming appointments have reminder rows and dispatch any due 24h / 2h emails."""
    from appointments.models import Appointment

    now = timezone.now()
    local_today = timezone.localdate()

    # Sync any Confirmed upcoming appointments that may not have reminder rows yet
    upcoming_confirmed = (
        Appointment.objects.select_related("patient__user", "doctor__user", "department")
        .filter(status="Confirmed", appointment_date__gte=local_today, appointment_date__lte=local_today + timedelta(days=3))
    )
    for appt in upcoming_confirmed:
        has_any = Notification.objects.filter(
            appointment=appt,
            channel="Email",
            notification_type__in=[REMINDER_24H_TYPE, REMINDER_2H_TYPE],
        ).exists()
        if not has_any:
            sync_appointment_reminders(appt, reset_pending=False)

    with transaction.atomic():
        due_rows = list(
            Notification.objects.select_related("user", "appointment__patient__user", "appointment__doctor__user", "appointment__department")
            .filter(
                channel="Email",
                delivery_status="Pending",
                notification_type__in=[REMINDER_24H_TYPE, REMINDER_2H_TYPE],
                scheduled_at__lte=now,
            )
            .order_by("scheduled_at")[:limit]
        )

    sent_count = 0
    for notif in due_rows:
        # Claim row atomically before sending to avoid duplicate sends across threads
        updated = Notification.objects.filter(notification_id=notif.notification_id, delivery_status="Pending").update(
            delivery_status="Sent", sent_at=now
        )
        if not updated:
            continue
        notif.delivery_status = "Pending"
        if _send_reminder_notification(notif):
            sent_count += 1
    return sent_count


def _is_test_runtime():
    return (
        "test" in sys.argv
        or "locmem" in str(getattr(settings, "EMAIL_BACKEND", ""))
        or any("test_otp_flows" in str(a) for a in sys.argv)
    )


def maybe_dispatch_due_reminders_throttled(min_interval_seconds=60):
    """Non-blocking throttled check used on incoming requests (Vercel + Local parity)."""
    if _is_test_runtime():
        return False
    global _LAST_DISPATCH_TS
    now_ts = time.time()
    with _DISPATCH_LOCK:
        if now_ts - _LAST_DISPATCH_TS < min_interval_seconds:
            return False
        _LAST_DISPATCH_TS = now_ts

    def _run():
        try:
            process_due_appointment_reminders()
        except Exception as exc:
            logger.debug("Reminder dispatch skipped: %s", exc)

    if "VERCEL" in os.environ:
        # On serverless, complete before response ends so Vercel doesn't freeze background thread mid-SMTP
        _run()
    else:
        t = threading.Thread(target=_run, daemon=True, name="medivoice-reminder-dispatch")
        t.start()
    return True


def start_local_reminder_daemon():
    """Start a lightweight 60-second background daemon when running locally (`python manage.py runserver`)."""
    global _POLLER_STARTED
    if _POLLER_STARTED or "VERCEL" in os.environ or _is_test_runtime():
        return
    _POLLER_STARTED = True

    def _loop():
        time.sleep(5)
        while True:
            try:
                process_due_appointment_reminders()
            except Exception as exc:
                logger.debug("Local reminder loop tick error: %s", exc)
            time.sleep(60)

    t = threading.Thread(target=_loop, daemon=True, name="medivoice-local-reminder-daemon")
    t.start()


class ReminderDispatchMiddleware:
    """Keeps Vercel and local server in full sync by dispatching due 24h & 2h reminders smoothly."""

    def __init__(self, get_response):
        self.get_response = get_response
        start_local_reminder_daemon()

    def __call__(self, request):
        path = request.path or ""
        if path.startswith(("/dashboard/", "/doctor/", "/receptionist/", "/profile/")):
            maybe_dispatch_due_reminders_throttled(min_interval_seconds=300)
        return self.get_response(request)
