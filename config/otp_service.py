import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.core.mail import send_mail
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


def get_resend_cooldown_remaining(user, purpose):
    latest = (
        PasswordResetToken.objects.filter(user=user, purpose=purpose)
        .order_by("-created_at")
        .first()
    )
    if not latest:
        return 0
    sent_ref = latest.last_sent_at or latest.created_at
    elapsed = (timezone.now() - sent_ref).total_seconds()
    if elapsed < OTP_RESEND_COOLDOWN_SECONDS:
        return max(1, int(OTP_RESEND_COOLDOWN_SECONDS - elapsed))
    return 0


def issue_otp(user, purpose, recipient_email=None, enforce_cooldown=False, request=None):
    """Generate a single-use 6-digit hashed OTP, invalidate prior OTPs, and send email."""
    if enforce_cooldown:
        wait_sec = get_resend_cooldown_remaining(user, purpose)
        if wait_sec > 0:
            return False, wait_sec, None

    target_email = (recipient_email or user.email).strip().lower()
    now = timezone.now()

    # Invalidate all previous unused OTPs for same user + purpose (old OTP cannot be reused)
    PasswordResetToken.objects.filter(
        user=user, purpose=purpose, is_used=False
    ).update(is_used=True)

    otp = f"{secrets.randbelow(900000) + 100000}"
    PasswordResetToken.objects.create(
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
    subject = f"MediVoice AI — {label} OTP: {otp}"
    body = (
        f"Hello {user.full_name},\n\n"
        f"Your 6-digit MediVoice AI verification code for {label} is: {otp}\n\n"
        f"This OTP is valid for {OTP_EXPIRY_MINUTES} minutes and can only be used once.\n"
        f"Do not share this code with anyone.\n\n"
        f"— MediVoice AI Hospital Security"
    )

    delivery_status = "Sent"
    err_msg = None
    try:
        send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, [target_email], fail_silently=False)
    except Exception as exc:
        delivery_status = "Failed"
        err_msg = str(exc)[:250]

    try:
        Notification.objects.create(
            user=user,
            notification_type=f"OTP ({purpose})",
            title=f"{label} OTP Sent",
            message=f"6-digit verification OTP dispatched to {target_email}.",
            channel="Email",
            delivery_status=delivery_status,
            error_message=err_msg,
            sent_at=now if delivery_status == "Sent" else None,
        )
        AuditLog.objects.create(
            user=user,
            action_type="OTP_ISSUED",
            entity_name="PasswordResetToken",
            description=f"Issued {purpose} OTP to {target_email} ({delivery_status})",
            ip_address=request.META.get("REMOTE_ADDR", "127.0.0.1") if request else "127.0.0.1",
        )
    except Exception:
        pass

    return True, 0, otp


def verify_otp(user, purpose, entered_otp, request=None):
    """Validate OTP with expiry, single-use, and 5-attempt lockout checks."""
    otp_clean = (entered_otp or "").strip()
    token = (
        PasswordResetToken.objects.filter(user=user, purpose=purpose)
        .order_by("-created_at")
        .first()
    )

    if not token:
        return False, "No active OTP found. Please request a new OTP.", None

    if token.is_blocked or token.attempt_count >= OTP_MAX_ATTEMPTS:
        return False, "OTP blocked after 5 wrong attempts. Please click Resend OTP for a new code.", token

    if token.is_used:
        return False, "This OTP has already been used or invalidated. Please request a new OTP.", token

    if timezone.now() > token.expires_at:
        token.is_used = True
        token.save()
        return False, "OTP has expired. Please click Resend OTP to receive a new code.", token

    if not otp_clean or not check_password(otp_clean, token.token_hash):
        token.attempt_count += 1
        if token.attempt_count >= OTP_MAX_ATTEMPTS:
            token.is_blocked = True
            token.is_used = True
            token.save()
            try:
                AuditLog.objects.create(
                    user=user,
                    action_type="OTP_BLOCKED",
                    entity_name="PasswordResetToken",
                    entity_id=token.reset_id,
                    description=f"Blocked {purpose} OTP after 5 failed attempts",
                    ip_address=request.META.get("REMOTE_ADDR", "127.0.0.1") if request else "127.0.0.1",
                )
            except Exception:
                pass
            return False, "5 wrong attempts reached! This OTP is now blocked. Please request a new OTP.", token

        token.save()
        remaining = OTP_MAX_ATTEMPTS - token.attempt_count
        return False, f"Incorrect OTP. {remaining} attempt(s) remaining.", token

    # Valid OTP -> mark used immediately so it can never be reused
    token.is_used = True
    token.save()
    try:
        AuditLog.objects.create(
            user=user,
            action_type="OTP_VERIFIED",
            entity_name="PasswordResetToken",
            entity_id=token.reset_id,
            description=f"Verified {purpose} OTP for {token.target_email or user.email}",
            ip_address=request.META.get("REMOTE_ADDR", "127.0.0.1") if request else "127.0.0.1",
        )
    except Exception:
        pass
    return True, "OTP verified successfully.", token
