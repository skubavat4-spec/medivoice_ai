import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.core.mail import EmailMultiAlternatives, get_connection
from django.utils import timezone

from notifications.models import Notification
from security.models import AuditLog, PasswordResetToken

OTP_EXPIRY_MINUTES = 10
OTP_RESEND_COOLDOWN_SECONDS = 60
OTP_MAX_ATTEMPTS = 5

PURPOSE_LABELS = {
    "register_verify": "Patient Email Verification",
    "staff_verify": "Staff Account Email Verification",
    "admin_setup": "Initial Admin Account Verification",
    "login_otp": "Two-Step Login Verification",
    "forgot_password": "Password Reset Verification",
    "change_email": "New Email Address Verification",
}


def _token_scope_queryset(user, purpose, target_email=None):
    qs = PasswordResetToken.objects.filter(purpose=purpose)
    if user is not None:
        return qs.filter(user=user)
    clean_email = (target_email or "").strip().lower()
    return qs.filter(user__isnull=True, target_email__iexact=clean_email)


def get_resend_cooldown_remaining(user, purpose, target_email=None):
    latest = _token_scope_queryset(user, purpose, target_email).order_by("-created_at").first()
    if not latest:
        return 0
    sent_ref = latest.last_sent_at or latest.created_at
    elapsed = (timezone.now() - sent_ref).total_seconds()
    if elapsed < OTP_RESEND_COOLDOWN_SECONDS:
        return max(1, int(OTP_RESEND_COOLDOWN_SECONDS - elapsed))
    return 0


def send_medivoice_email(subject, text_body, recipient_list, html_body=None):
    """Send email via configured backend; if SMTP SSL(465) fails, automatically try STARTTLS(587) fallback."""
    def _build_msg(connection=None):
        msg = EmailMultiAlternatives(
            subject=subject,
            body=text_body,
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=recipient_list,
            connection=connection,
        )
        if html_body:
            msg.attach_alternative(html_body, "text/html")
        return msg

    try:
        _build_msg().send(fail_silently=False)
        return
    except Exception as first_exc:
        if settings.EMAIL_BACKEND != "django.core.mail.backends.smtp.EmailBackend":
            raise first_exc
        alt_port = 587 if int(getattr(settings, "EMAIL_PORT", 465)) == 465 else 465
        alt_conn = get_connection(
            backend="django.core.mail.backends.smtp.EmailBackend",
            host=settings.EMAIL_HOST,
            port=alt_port,
            username=settings.EMAIL_HOST_USER,
            password=settings.EMAIL_HOST_PASSWORD,
            use_tls=(alt_port == 587),
            use_ssl=(alt_port == 465),
            timeout=15,
        )
        _build_msg(connection=alt_conn).send(fail_silently=False)


def issue_otp(user, purpose, recipient_email=None, recipient_name=None, enforce_cooldown=False, request=None):
    """Generate a single-use 6-digit hashed OTP, invalidate prior OTPs, and send email via SMTP."""
    target_email = (recipient_email or (user.email if user else "")).strip().lower()
    display_name = (recipient_name or (user.full_name if user else "") or "User").strip()

    if enforce_cooldown:
        wait_sec = get_resend_cooldown_remaining(user, purpose, target_email=target_email)
        if wait_sec > 0:
            return False, wait_sec, f"Please wait {wait_sec} seconds before requesting another OTP."

    if not settings.EMAIL_HOST_PASSWORD:
        return (
            False,
            0,
            "Local EMAIL_HOST_PASSWORD is missing. Add your Gmail App Password in the local .env file to send real OTP emails from runserver.",
        )

    now = timezone.now()

    # Invalidate all previous unused OTPs for same user/email + purpose
    _token_scope_queryset(user, purpose, target_email).filter(is_used=False).update(is_used=True)

    otp = f"{secrets.randbelow(900000) + 100000}"
    token = PasswordResetToken.objects.create(
        user=user,
        token_hash=make_password(otp),
        purpose=purpose,
        target_email=target_email,
        attempt_count=0,
        is_blocked=False,
        last_sent_at=now,
        expires_at=now + timedelta(minutes=OTP_EXPIRY_MINUTES),
        is_used=False,
    )

    label = PURPOSE_LABELS.get(purpose, "Account Verification")
    subject = f"MediVoice AI - {label} OTP: {otp}"
    body = (
        f"Hello {display_name},\n\n"
        f"Your 6-digit MediVoice AI verification OTP for {label} is: {otp}\n\n"
        f"This OTP is valid for {OTP_EXPIRY_MINUTES} minutes and can only be used once.\n"
        f"Do not share this code with anyone.\n\n"
        f"- MediVoice AI Hospital Security"
    )

    try:
        send_medivoice_email(subject, body, [target_email])
    except Exception as exc:
        token.is_used = True
        token.save(update_fields=["is_used"])
        return False, 0, f"Could not deliver OTP email to {target_email}: {exc}"

    try:
        if user is not None:
            Notification.objects.create(
                user=user,
                notification_type=f"OTP ({purpose})",
                title=f"{label} OTP Sent",
                message=f"6-digit verification OTP sent to {target_email}.",
                channel="Email",
                delivery_status="Sent",
                sent_at=now,
            )
        AuditLog.objects.create(
            user=user,
            action_type="OTP_ISSUED",
            entity_name="PasswordResetToken",
            entity_id=token.reset_id,
            description=f"Issued {purpose} OTP to {target_email}",
            ip_address=request.META.get("REMOTE_ADDR", "127.0.0.1") if request else "127.0.0.1",
        )
    except Exception:
        pass

    return True, 0, ""


def verify_otp(user, purpose, entered_otp, request=None, target_email=None):
    """Validate OTP with expiry, single-use, and 5-attempt lockout checks."""
    otp_clean = (entered_otp or "").strip()
    token = _token_scope_queryset(user, purpose, target_email).order_by("-created_at").first()

    if not token:
        return False, "No active OTP found. Please request a new OTP.", None

    if token.is_blocked or token.attempt_count >= OTP_MAX_ATTEMPTS:
        return False, "OTP blocked after 5 wrong attempts. Please click Resend OTP for a new code.", token

    if token.is_used:
        return False, "This OTP has already been used or invalidated. Please request a new OTP.", token

    if timezone.now() > token.expires_at:
        token.is_used = True
        token.save(update_fields=["is_used"])
        return False, "OTP has expired. Please click Resend OTP to receive a new code.", token

    if not otp_clean or not check_password(otp_clean, token.token_hash):
        token.attempt_count += 1
        if token.attempt_count >= OTP_MAX_ATTEMPTS:
            token.is_blocked = True
            token.is_used = True
            token.save(update_fields=["attempt_count", "is_blocked", "is_used"])
            try:
                AuditLog.objects.create(
                    user=user,
                    action_type="OTP_BLOCKED",
                    entity_name="PasswordResetToken",
                    entity_id=token.reset_id,
                    description=f"Blocked {purpose} OTP after 5 failed attempts ({token.target_email})",
                    ip_address=request.META.get("REMOTE_ADDR", "127.0.0.1") if request else "127.0.0.1",
                )
            except Exception:
                pass
            return False, "5 wrong attempts reached! This OTP is now blocked. Please request a new OTP.", token

        token.save(update_fields=["attempt_count"])
        remaining = OTP_MAX_ATTEMPTS - token.attempt_count
        return False, f"Incorrect OTP. {remaining} attempt(s) remaining.", token

    token.is_used = True
    token.save(update_fields=["is_used"])
    try:
        AuditLog.objects.create(
            user=user,
            action_type="OTP_VERIFIED",
            entity_name="PasswordResetToken",
            entity_id=token.reset_id,
            description=f"Verified {purpose} OTP for {token.target_email or (user.email if user else '')}",
            ip_address=request.META.get("REMOTE_ADDR", "127.0.0.1") if request else "127.0.0.1",
        )
    except Exception:
        pass
    return True, "OTP verified successfully.", token
