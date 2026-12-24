import json
import os
import re
import secrets
from datetime import date, datetime, timedelta
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.hashers import check_password, make_password
from django.core import signing
from django.db import transaction
from django.db.models import Q
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from accounts.models import DoctorProfile, PatientProfile, ReceptionistProfile, Role, User
from appointments.models import Appointment, AppointmentStatusHistory
from assistant.models import AssistantMessage, AssistantSession, IntentCategory
from django.conf import settings
from config.appointment_emails import process_due_appointment_reminders
from config.assistant_engine import _latest_appt_payload, process_assistant_turn
from config.lookups import ensure_core_lookups
from config.otp_service import PURPOSE_LABELS, get_resend_cooldown_remaining, issue_otp, send_medivoice_email, verify_otp


def validate_strong_password(pwd: str):
    """Enforce strong password: min 8 chars, 1 upper, 1 lower, 1 digit, 1 special char."""
    if not pwd or len(pwd) < 8:
        return "Password must be at least 8 characters long."
    if not re.search(r"[A-Z]", pwd):
        return "Password must include at least 1 uppercase letter (A-Z)."
    if not re.search(r"[a-z]", pwd):
        return "Password must include at least 1 lowercase letter (a-z)."
    if not re.search(r"\d", pwd):
        return "Password must include at least 1 number (0-9)."
    if not re.search(r"[^A-Za-z0-9]", pwd):
        return "Password must include at least 1 special character (e.g. @, #, $, !)."
    return None
from config.pdf_utils import generate_medical_pdf
from hospital.models import Department, DoctorAvailability, DoctorLeave, HospitalFAQ, HospitalSetting
from notifications.models import Feedback, Notification
from patientcare.models import FollowUp, HealthReport, PatientVisit
from security.models import AuditLog, PasswordResetToken, UserSession


def _validate_dob(dob_str: str):
    """Validate optional Date of Birth ensuring it does not exceed today's date/year."""
    raw = (dob_str or "").strip()
    if not raw:
        return None, None
    try:
        parsed = datetime.strptime(raw, "%Y-%m-%d").date()
    except ValueError:
        return None, "Please enter a valid Date of Birth."
    today = timezone.localdate()
    if parsed > today or parsed.year > today.year:
        return None, f"Date of Birth cannot be in the future (must be {today.strftime('%d %b %Y')} or earlier)."
    if parsed.year < 1900:
        return None, "Date of Birth year must be 1900 or later."
    return raw, None


def delete_users_cascade(users_qs):
    """Safely delete non-admin user(s) and all protected dependent records in dependency order."""
    target_users = list(users_qs)
    if not target_users:
        return 0
    user_ids = [u.user_id for u in target_users]
    user_emails = [u.email.strip().lower() for u in target_users if u.email]

    with transaction.atomic():
        pat_ids = list(PatientProfile.objects.filter(user_id__in=user_ids).values_list("patient_id", flat=True))
        doc_ids = list(DoctorProfile.objects.filter(user_id__in=user_ids).values_list("doctor_id", flat=True))
        appt_ids = list(Appointment.objects.filter(Q(patient_id__in=pat_ids) | Q(doctor_id__in=doc_ids)).values_list("appointment_id", flat=True))
        visit_ids = list(PatientVisit.objects.filter(Q(patient_id__in=pat_ids) | Q(doctor_id__in=doc_ids) | Q(appointment_id__in=appt_ids)).values_list("visit_id", flat=True))

        FollowUp.objects.filter(Q(patient_id__in=pat_ids) | Q(doctor_id__in=doc_ids) | Q(visit_id__in=visit_ids)).delete()
        reports_qs = HealthReport.objects.filter(Q(patient_id__in=pat_ids) | Q(visit_id__in=visit_ids) | Q(uploaded_by_id__in=user_ids))
        for rep in reports_qs:
            if rep.file_path and os.path.isfile(rep.file_path):
                try:
                    os.remove(rep.file_path)
                except Exception:
                    pass
        reports_qs.delete()

        Feedback.objects.filter(Q(patient_id__in=pat_ids) | Q(appointment_id__in=appt_ids)).delete()
        Notification.objects.filter(Q(user_id__in=user_ids) | Q(appointment_id__in=appt_ids)).delete()
        AppointmentStatusHistory.objects.filter(appointment_id__in=appt_ids).delete()
        PatientVisit.objects.filter(visit_id__in=visit_ids).delete()
        Appointment.objects.filter(appointment_id__in=appt_ids).delete()
        DoctorLeave.objects.filter(doctor_id__in=doc_ids).delete()
        DoctorAvailability.objects.filter(doctor_id__in=doc_ids).delete()
        AssistantMessage.objects.filter(session__user_id__in=user_ids).delete()
        AssistantSession.objects.filter(user_id__in=user_ids).delete()
        PasswordResetToken.objects.filter(Q(user_id__in=user_ids) | Q(target_email__in=user_emails)).delete()
        UserSession.objects.filter(user_id__in=user_ids).delete()
        AuditLog.objects.filter(user_id__in=user_ids).delete()
        PatientProfile.objects.filter(patient_id__in=pat_ids).delete()
        DoctorProfile.objects.filter(doctor_id__in=doc_ids).delete()
        ReceptionistProfile.objects.filter(user_id__in=user_ids).delete()
        deleted_count, _ = User.objects.filter(user_id__in=user_ids).delete()
    return len(target_users)


def _start_otp_flow(request, target_user, purpose, recipient_email=None, recipient_name=None, next_step="login", enforce_cooldown=False):
    email_to = (recipient_email or (target_user.email if target_user else "")).strip().lower()
    sent, cooldown_remaining, err_msg = issue_otp(
        target_user,
        purpose,
        recipient_email=email_to,
        recipient_name=recipient_name,
        enforce_cooldown=enforce_cooldown,
        request=request,
    )
    if sent:
        request.session["pending_otp_user_id"] = target_user.user_id if target_user else None
        request.session["pending_otp_purpose"] = purpose
        request.session["pending_otp_email"] = email_to
        request.session["pending_otp_next"] = next_step
    return sent, cooldown_remaining, err_msg


def _redirect_by_role(role_name):
    if role_name == "Admin":
        return redirect("admin_dashboard")
    if role_name == "Receptionist":
        return redirect("receptionist_dashboard")
    if role_name == "Doctor":
        return redirect("doctor_dashboard")
    return redirect("home")


def _require_patient_user(request):
    uid = request.session.get("app_user_id")
    role = request.session.get("app_user_role")
    if not uid:
        return None, redirect("login")
    if role != "Patient":
        return None, _redirect_by_role(role)
    user = User.objects.filter(user_id=uid, account_status="Active").first()
    if not user:
        request.session.flush()
        return None, redirect("login")
    return user, None


STAFF_INVITE_SALT = "medivoice-staff-invite-v1"


def root_view(request):
    invite_token = (request.GET.get("invite") or "").strip()
    return render(request, "spa_shell.html", {"invite_token": invite_token})


def app_entry_view(request):
    invite_token = (request.GET.get("invite") or "").strip()
    if invite_token:
        return redirect("staff_register", token=invite_token)
    uid = request.session.get("app_user_id")
    role = request.session.get("app_user_role")
    if uid and role:
        return _redirect_by_role(role)
    return login_view(request)


def login_view(request):
    ensure_core_lookups()
    if request.session.get("app_user_id") and request.session.get("app_user_role"):
        return _redirect_by_role(request.session.get("app_user_role"))

    error = ""
    account_choices = []
    submitted_email = ""
    submitted_password = ""
    if request.method == "POST":
        identifier = (request.POST.get("email") or "").strip()
        password = request.POST.get("password") or ""
        selected_uid = (request.POST.get("selected_user_id") or "").strip()
        submitted_email = identifier
        submitted_password = password

        if selected_uid.isdigit():
            candidates = list(User.objects.select_related("role").filter(user_id=int(selected_uid)))
        else:
            candidates = list(
                User.objects.select_related("role")
                .filter(Q(email__iexact=identifier) | Q(phone=identifier))
                .order_by("user_id")
            )

        if not candidates:
            error = "Account not found. Please register first before logging in."
        else:
            pw_matches = [u for u in candidates if check_password(password, u.password_hash)]
            if not pw_matches:
                error = "Incorrect password. Please try again."
            elif len(pw_matches) > 1 and not selected_uid:
                account_choices = pw_matches
            else:
                app_user = pw_matches[0]
                if app_user.account_status == "Blocked":
                    error = "Account is Blocked. Please contact hospital administrator."
                elif not app_user.email_verified:
                    if app_user.role.role_name == "Admin":
                        purpose = "admin_setup"
                    elif app_user.role.role_name == "Patient":
                        purpose = "register_verify"
                    else:
                        purpose = "staff_verify"
                    sent, _, mail_err = _start_otp_flow(request, app_user, purpose, next_step="login")
                    if not sent:
                        error = mail_err or "Failed to send verification OTP email."
                    else:
                        messages.info(request, f"Please verify your email with the 6-digit OTP sent to {app_user.email}.")
                        return redirect("verify_otp")
                elif app_user.account_status != "Active":
                    if app_user.account_status == "Inactive" and app_user.email_verified and app_user.role.role_name in ("Doctor", "Receptionist"):
                        error = f"Your email is verified, and your {app_user.role.role_name} account is awaiting Hospital Admin approval. Once Admin approves, you can sign in."
                    else:
                        error = f"Account is {app_user.account_status}. Please contact hospital administrator."
                else:
                    sent, _, mail_err = _start_otp_flow(request, app_user, "login_otp", next_step="dashboard")
                    if not sent:
                        error = mail_err or "Failed to send login OTP email."
                    else:
                        return redirect("verify_otp")

    return render(
        request,
        "login.html",
        {
            "error": error,
            "account_choices": account_choices,
            "submitted_email": submitted_email,
            "submitted_password": submitted_password,
        },
    )


def register_view(request):
    """Patient registration OR Staff Invitation Code redemption for Doctors & Receptionists."""
    ensure_core_lookups()
    if request.session.get("app_user_id") and request.session.get("app_user_role"):
        return _redirect_by_role(request.session.get("app_user_role"))

    error = ""
    invite_error = ""
    active_mode = (request.GET.get("mode") or "patient").strip()
    if active_mode not in ("patient", "staff_invite"):
        active_mode = "patient"
    form_data = {}
    invite_form_data = {}

    if request.method == "POST":
        form_mode = (request.POST.get("form_mode") or "patient").strip()
        if form_mode == "staff_invite":
            active_mode = "staff_invite"
            inv_email = (request.POST.get("invite_email") or "").strip().lower()
            inv_code = (request.POST.get("invite_code") or "").strip().upper()
            invite_form_data = {"invite_email": inv_email, "invite_code": inv_code}

            if not inv_email or not inv_code:
                invite_error = "Please enter both your invited email address and the invitation code."
            else:
                tok = (
                    PasswordResetToken.objects.filter(
                        user__isnull=True,
                        purpose__startswith="inv:",
                        target_email__iexact=inv_email,
                        is_used=False,
                    )
                    .order_by("-created_at")
                    .first()
                )
                if not tok:
                    invite_error = "No active Hospital Admin invitation found for this email. Contact Admin first."
                elif tok.is_blocked or tok.attempt_count >= 5:
                    invite_error = "Invitation code blocked after 5 invalid attempts. Ask Hospital Admin for a new invitation."
                elif timezone.now() > tok.expires_at:
                    tok.is_used = True
                    tok.save(update_fields=["is_used"])
                    invite_error = "This invitation has expired. Please ask Hospital Admin to resend an invitation."
                elif not check_password(inv_code, tok.token_hash.split("||", 1)[0]):
                    tok.attempt_count += 1
                    if tok.attempt_count >= 5:
                        tok.is_blocked = True
                        tok.is_used = True
                    tok.save(update_fields=["attempt_count", "is_blocked", "is_used"])
                    invite_error = "Invalid invitation code. Please check your email and try again."
                else:
                    parts = tok.purpose.split(":", 2)
                    inv_role = parts[1] if len(parts) >= 2 else "Doctor"
                    dept_id = int(parts[2]) if len(parts) >= 3 and parts[2].isdigit() and int(parts[2]) > 0 else None
                    inv_name = tok.token_hash.split("||", 1)[1].strip() if "||" in tok.token_hash else ""
                    payload = {"role": inv_role, "email": inv_email, "inv_id": tok.reset_id, "name": inv_name}
                    if inv_role == "Doctor" and dept_id:
                        payload["dept_id"] = dept_id
                    signed_token = signing.dumps(payload, salt=STAFF_INVITE_SALT)
                    return redirect("staff_register", token=signed_token)
        else:
            active_mode = "patient"
            full_name = (request.POST.get("full_name") or "").strip()
            phone = (request.POST.get("phone") or "").strip()
            email = (request.POST.get("email") or "").strip().lower()
            password = request.POST.get("password") or ""
            confirm_password = request.POST.get("confirm_password") or ""

            form_data = {
                "full_name": full_name,
                "phone": phone,
                "email": email,
                "gender": (request.POST.get("gender") or "").strip(),
                "date_of_birth": request.POST.get("date_of_birth") or "",
            }

            dob_val, dob_err = _validate_dob(form_data["date_of_birth"])
            pw_err = validate_strong_password(password)
            if not full_name:
                error = "Full name is required."
            elif not re.fullmatch(r"\d{10}", phone):
                error = "Phone number must be exactly 10 digits (numbers 0-9 only)."
            elif not email or "@" not in email:
                error = "Please enter a valid email address."
            elif dob_err:
                error = dob_err
            elif pw_err:
                error = pw_err
            elif password != confirm_password:
                error = "Passwords do not match."
            elif User.objects.filter(phone=phone).exists():
                error = "An account with this 10-digit phone number already exists."
            else:
                request.session["pending_register_data"] = {
                    "role": "Patient",
                    "full_name": full_name,
                    "phone": phone,
                    "email": email,
                    "password_hash": make_password(password),
                    "gender": form_data["gender"] or None,
                    "date_of_birth": dob_val,
                }
                sent, _, mail_err = _start_otp_flow(
                    request,
                    None,
                    "register_verify",
                    recipient_email=email,
                    recipient_name=full_name,
                    next_step="login",
                )
                if not sent:
                    request.session.pop("pending_register_data", None)
                    error = mail_err or "Could not send verification OTP to your email."
                else:
                    messages.info(request, f"A 6-digit OTP has been sent to {email}. Verify it below to complete registration.")
                    return redirect("verify_otp")

    return render(
        request,
        "register.html",
        {
            "error": error,
            "invite_error": invite_error,
            "active_mode": active_mode,
            "form_data": form_data,
            "invite_form_data": invite_form_data,
        },
    )


def staff_register_view(request, token):
    """Tamper-proof, email-locked invite registration for Doctors & Receptionists."""
    ensure_core_lookups()
    try:
        payload = signing.loads(token, salt=STAFF_INVITE_SALT, max_age=60 * 60 * 24 * 7)
        invite_role = payload.get("role")
        invite_email = (payload.get("email") or "").strip().lower()
        invite_name = (payload.get("name") or "").strip()
        dept_id = payload.get("dept_id")
        inv_id = payload.get("inv_id")
        if invite_role not in ("Doctor", "Receptionist") or not invite_email:
            raise ValueError("Invalid payload")
    except Exception:
        return render(request, "staff_register.html", {"invalid_reason": "Invalid or Expired Staff Invite Link", "invite_role": "Staff"})

    if inv_id:
        tok_row = PasswordResetToken.objects.filter(reset_id=inv_id).first()
        if tok_row:
            if tok_row.is_used:
                return render(request, "staff_register.html", {"invalid_reason": "This invite link has already been used. Please sign in or request a new invite.", "invite_role": invite_role})
            if not invite_name and "||" in (tok_row.token_hash or ""):
                invite_name = tok_row.token_hash.split("||", 1)[1].strip()
    elif User.objects.filter(email__iexact=invite_email, role__role_name=invite_role).exists():
        return render(request, "staff_register.html", {"invalid_reason": "This invite link has already been used. Please login with your email.", "invite_role": invite_role})

    invite_dept = Department.objects.filter(department_id=dept_id).first() if invite_role == "Doctor" else None
    if invite_role == "Doctor" and not invite_dept:
        invite_dept = Department.objects.filter(status="Active").first()

    error = ""
    form_data = {"full_name": invite_name}

    if request.method == "POST":
        full_name = invite_name or (request.POST.get("full_name") or "").strip()
        phone = (request.POST.get("phone") or "").strip()
        password = request.POST.get("password") or ""
        confirm_password = request.POST.get("confirm_password") or ""
        form_data = {"full_name": full_name, "phone": phone}

        pw_err = validate_strong_password(password)
        if not full_name:
            error = "Full name is required."
        elif not re.fullmatch(r"\d{10}", phone):
            error = "Phone number must be exactly 10 digits (numbers 0-9 only)."
        elif invite_role == "Doctor" and not (request.POST.get("license_number") or "").strip():
            error = "Medical Registration / License Number is required."
        elif pw_err:
            error = pw_err
        elif password != confirm_password:
            error = "Passwords do not match."
        elif User.objects.filter(phone=phone).exists():
            error = "An account with this 10-digit phone number already exists."
        else:
            request.session.flush()
            staff_payload = {
                "invite_role": invite_role,
                "invite_email": invite_email,
                "dept_id": invite_dept.department_id if invite_dept else None,
                "full_name": full_name,
                "phone": phone,
                "password_hash": make_password(password),
                "license_number": (request.POST.get("license_number") or "").strip(),
                "qualification": (request.POST.get("qualification") or "MBBS, MD").strip(),
                "specialization": (request.POST.get("specialization") or (invite_dept.department_name if invite_dept else "Consultant")).strip(),
                "experience_years": max(0, int(request.POST.get("experience_years") or 1)),
                "consultation_fee": str(max(Decimal("0"), Decimal(request.POST.get("consultation_fee") or "500"))),
                "designation": (request.POST.get("designation") or "Front Desk Coordinator").strip(),
            }
            request.session["pending_staff_register_data"] = staff_payload
            sent, _, mail_err = _start_otp_flow(
                request,
                None,
                "staff_verify",
                recipient_email=invite_email,
                recipient_name=full_name,
                next_step="login",
            )
            if not sent:
                request.session.pop("pending_staff_register_data", None)
                error = mail_err or "Could not send verification OTP email."
            else:
                messages.info(request, f"A 6-digit OTP has been sent to {invite_email}. Verify it below to complete your {invite_role} registration.")
                return redirect("verify_otp")

    return render(
        request,
        "staff_register.html",
        {
            "invite_role": invite_role,
            "invite_email": invite_email,
            "invite_name": invite_name,
            "invite_dept": invite_dept,
            "error": error,
            "form_data": form_data,
        },
    )


def logout_view(request):
    uid = request.session.get("app_user_id")
    if uid:
        UserSession.objects.filter(user_id=uid, session_status="Active").update(
            session_status="Logged Out", logout_at=timezone.now()
        )
    request.session.flush()
    messages.success(request, "You have been logged out safely.")
    return redirect("login")


def _complete_login_session(request, app_user):
    request.session["app_user_id"] = app_user.user_id
    request.session["app_user_name"] = app_user.full_name
    request.session["app_user_role"] = app_user.role.role_name
    request.session.set_expiry(60 * 60 * 24 * 30)  # Persist login for 30 days
    UserSession.objects.create(
        user=app_user,
        session_token_hash=f"sess_{app_user.user_id}_{int(timezone.now().timestamp())}",
        ip_address=request.META.get("REMOTE_ADDR", "127.0.0.1"),
        user_agent=(request.META.get("HTTP_USER_AGENT") or "")[:490],
        login_at=timezone.now(),
        last_activity_at=timezone.now(),
        expires_at=timezone.now() + timedelta(days=7),
        session_status="Active",
    )


def _clear_pending_otp(request):
    for key in (
        "pending_otp_user_id",
        "pending_otp_purpose",
        "pending_otp_email",
        "pending_otp_next",
        "pending_register_data",
        "pending_staff_register_data",
    ):
        request.session.pop(key, None)


def verify_otp_view(request):
    ensure_core_lookups()
    uid = request.session.get("pending_otp_user_id")
    purpose = request.session.get("pending_otp_purpose")
    target_email = request.session.get("pending_otp_email")
    pending_reg = request.session.get("pending_register_data")
    pending_staff = request.session.get("pending_staff_register_data")

    is_pre_reg_patient = (not uid and purpose in ("register_verify", "staff_verify") and bool(pending_reg))
    is_pre_reg_staff = (not uid and purpose == "staff_verify" and bool(pending_staff) and not pending_reg)

    if not purpose or (not uid and not is_pre_reg_patient and not is_pre_reg_staff):
        if request.session.get("app_user_id") and request.session.get("app_user_role"):
            return _redirect_by_role(request.session.get("app_user_role"))
        messages.info(request, "No active OTP verification session. Please sign in or register.")
        return redirect("login")

    target_user = None
    if uid:
        target_user = User.objects.select_related("role").filter(user_id=uid).first()
        if not target_user:
            _clear_pending_otp(request)
            messages.error(request, "Account no longer exists.")
            return redirect("login")

    error = ""
    info_msg = ""

    if request.method == "POST":
        action = request.POST.get("action", "verify")
        if action == "resend":
            recipient_name = (
                pending_reg.get("full_name") if is_pre_reg_patient
                else (pending_staff.get("full_name") if is_pre_reg_staff else None)
            )
            sent, remaining, mail_err = _start_otp_flow(
                request,
                target_user,
                purpose,
                recipient_email=target_email,
                recipient_name=recipient_name,
                next_step=request.session.get("pending_otp_next", "login"),
                enforce_cooldown=True,
            )
            if sent:
                info_msg = f"A fresh 6-digit OTP has been sent to {target_email}."
            else:
                error = mail_err or f"Please wait {remaining} seconds before requesting another OTP."
        else:
            entered_otp = (request.POST.get("otp") or "").strip()
            new_password = request.POST.get("new_password") or ""
            confirm_password = request.POST.get("confirm_password") or ""
            if purpose == "forgot_password":
                pw_err = validate_strong_password(new_password)
                if pw_err:
                    error = pw_err
                elif new_password != confirm_password:
                    error = "New passwords do not match. Please verify both fields."

            if not error:
                ok, msg, token_obj = verify_otp(
                    target_user, purpose, entered_otp, request=request, target_email=target_email
                )
                if not ok:
                    error = msg
                elif is_pre_reg_patient:
                    if User.objects.filter(phone=pending_reg["phone"]).exists():
                        _clear_pending_otp(request)
                        messages.error(request, "An account with this 10-digit phone number was already registered.")
                        return redirect("register")
                    reg_role = pending_reg.get("role", "Patient")
                    role_obj = get_object_or_404(Role, role_name=reg_role)
                    is_patient = (reg_role == "Patient")
                    user = User.objects.create(
                        role=role_obj,
                        full_name=pending_reg["full_name"],
                        email=pending_reg["email"],
                        phone=pending_reg["phone"],
                        password_hash=pending_reg["password_hash"],
                        account_status="Active" if is_patient else "Inactive",
                        email_verified=True,
                    )
                    if is_patient:
                        PatientProfile.objects.create(
                            user=user,
                            patient_code=f"PAT-{1000 + user.user_id}",
                            gender=pending_reg.get("gender"),
                            date_of_birth=pending_reg.get("date_of_birth"),
                        )
                    elif reg_role == "Doctor":
                        dept = Department.objects.filter(department_id=pending_reg.get("department_id")).first() or Department.objects.filter(status="Active").first()
                        lic_no = pending_reg.get("license_number", "")
                        doc_prof = DoctorProfile.objects.create(
                            user=user,
                            department=dept,
                            doctor_code=f"DOC-{100 + user.user_id}",
                            qualification=pending_reg.get("qualification", "MBBS, MD"),
                            specialization=pending_reg.get("specialization", "Consultant"),
                            experience_years=int(pending_reg.get("experience_years") or 1),
                            consultation_fee=Decimal("500"),
                            bio=f"Medical License / Reg No: {lic_no}",
                        )
                        DoctorAvailability.objects.create(
                            doctor=doc_prof,
                            day_of_week="Monday",
                            start_time="09:30",
                            end_time="17:30",
                            slot_duration_minutes=20,
                            status="Available",
                        )
                        admin_u = User.objects.filter(role__role_name="Admin").first()
                        if admin_u:
                            Notification.objects.create(
                                user=admin_u,
                                notification_type="Staff Approval Required",
                                title=f"Doctor Approval Request: {user.full_name}",
                                message=f"Email OTP verified. License: {lic_no} ({dept.department_name}). Approve in Doctors tab.",
                                channel="InApp",
                                delivery_status="Sent",
                                sent_at=timezone.now(),
                            )
                    else:
                        staff_id_val = (pending_reg.get("staff_id") or "").strip()
                        emp_code = staff_id_val[:20] if staff_id_val and not ReceptionistProfile.objects.filter(employee_code__iexact=staff_id_val[:20]).exists() else f"REC-{200 + user.user_id}"
                        desig = pending_reg.get("designation", "Front Desk Coordinator")
                        if staff_id_val and emp_code != staff_id_val[:20]:
                            desig = f"{desig} (ID: {staff_id_val})"
                        ReceptionistProfile.objects.create(
                            user=user,
                            employee_code=emp_code,
                            joining_date=date.today(),
                            designation=desig,
                        )
                        admin_u = User.objects.filter(role__role_name="Admin").first()
                        if admin_u:
                            Notification.objects.create(
                                user=admin_u,
                                notification_type="Staff Approval Required",
                                title=f"Receptionist Approval Request: {user.full_name}",
                                message=f"Email OTP verified. Staff ID: {staff_id_val or emp_code}. Approve in Receptionists tab.",
                                channel="InApp",
                                delivery_status="Sent",
                                sent_at=timezone.now(),
                            )

                    if token_obj:
                        token_obj.user = user
                        token_obj.save(update_fields=["user"])
                    AuditLog.objects.create(
                        user=user,
                        action_type=f"{reg_role.upper()}_REGISTERED_VERIFIED",
                        entity_name="User",
                        entity_id=user.user_id,
                        description=f"{reg_role} {user.email} verified email OTP" + ("" if is_patient else " (awaiting Admin approval)"),
                        ip_address=request.META.get("REMOTE_ADDR", "127.0.0.1"),
                    )
                    _clear_pending_otp(request)
                    if is_patient:
                        messages.success(request, "Email verified and registration completed! Please sign in.")
                    else:
                        messages.success(request, f"Email verified! Your {reg_role} account is waiting for Hospital Admin 1-click approval before login.")
                    return redirect("login")
                elif is_pre_reg_staff:
                    if User.objects.filter(phone=pending_staff["phone"]).exists():
                        _clear_pending_otp(request)
                        messages.error(request, "An account with this 10-digit phone number is already registered.")
                        return redirect("login")
                    invite_role = pending_staff["invite_role"]
                    role_obj = get_object_or_404(Role, role_name=invite_role)
                    user = User.objects.create(
                        role=role_obj,
                        full_name=pending_staff["full_name"],
                        email=pending_staff["invite_email"],
                        phone=pending_staff["phone"],
                        password_hash=pending_staff["password_hash"],
                        account_status="Active",
                        email_verified=True,
                    )
                    if invite_role == "Doctor":
                        dept = Department.objects.filter(department_id=pending_staff.get("dept_id")).first() or Department.objects.filter(status="Active").first()
                        lic_no = pending_staff.get("license_number", "")
                        doc_prof = DoctorProfile.objects.create(
                            user=user,
                            department=dept,
                            doctor_code=f"DOC-{100 + user.user_id}",
                            qualification=pending_staff.get("qualification", "MBBS, MD"),
                            specialization=pending_staff.get("specialization", "Consultant"),
                            experience_years=int(pending_staff.get("experience_years") or 1),
                            consultation_fee=Decimal(pending_staff.get("consultation_fee") or "500"),
                            bio=f"Medical License / Reg No: {lic_no}",
                        )
                        DoctorAvailability.objects.create(
                            doctor=doc_prof,
                            day_of_week="Monday",
                            start_time="09:30",
                            end_time="17:30",
                            slot_duration_minutes=20,
                            status="Available",
                        )
                        admin_u = User.objects.filter(role__role_name="Admin").first()
                        if admin_u:
                            Notification.objects.create(
                                user=admin_u,
                                notification_type="Doctor Registered",
                                title=f"Doctor Onboarded: {user.full_name}",
                                message=f"{user.full_name} ({dept.department_name}, License: {lic_no}) completed OTP verified registration.",
                                channel="InApp",
                                delivery_status="Sent",
                                sent_at=timezone.now(),
                            )
                        AuditLog.objects.create(
                            user=user,
                            action_type="DOCTOR_ONBOARDED",
                            entity_name="DoctorProfile",
                            entity_id=doc_prof.doctor_id,
                            description=f"Doctor {user.full_name} onboarded via verified OTP invite (License: {lic_no})",
                            ip_address=request.META.get("REMOTE_ADDR", "127.0.0.1"),
                        )
                    else:
                        rec_prof = ReceptionistProfile.objects.create(
                            user=user,
                            employee_code=f"REC-{200 + user.user_id}",
                            joining_date=date.today(),
                            designation=pending_staff.get("designation", "Front Desk Coordinator"),
                        )
                        admin_u = User.objects.filter(role__role_name="Admin").first()
                        if admin_u:
                            Notification.objects.create(
                                user=admin_u,
                                notification_type="Receptionist Registered",
                                title=f"Receptionist Onboarded: {user.full_name}",
                                message=f"{user.full_name} ({rec_prof.employee_code}) completed OTP verified registration.",
                                channel="InApp",
                                delivery_status="Sent",
                                sent_at=timezone.now(),
                            )
                        AuditLog.objects.create(
                            user=user,
                            action_type="RECEPTIONIST_ONBOARDED",
                            entity_name="ReceptionistProfile",
                            entity_id=rec_prof.receptionist_id,
                            description=f"Receptionist {user.full_name} onboarded via verified OTP invite",
                            ip_address=request.META.get("REMOTE_ADDR", "127.0.0.1"),
                        )
                    if token_obj:
                        token_obj.user = user
                        token_obj.save(update_fields=["user"])
                    PasswordResetToken.objects.filter(
                        user__isnull=True,
                        purpose__startswith="inv:",
                        target_email__iexact=pending_staff["invite_email"],
                        is_used=False,
                    ).update(is_used=True)
                    _clear_pending_otp(request)
                    messages.success(request, f"{invite_role} email verified and registration completed! Please sign in.")
                    return redirect("login")
                elif purpose == "forgot_password":
                    target_user.password_hash = make_password(new_password)
                    target_user.email_verified = True
                    if target_user.account_status == "Inactive":
                        target_user.account_status = "Active"
                    target_user.save(update_fields=["password_hash", "email_verified", "account_status", "updated_at"])
                    try:
                        if target_user.email and getattr(settings, "EMAIL_HOST_PASSWORD", ""):
                            send_medivoice_email(
                                "MediVoice AI — Your Password Was Reset",
                                f"Hello {target_user.full_name},\n\nYour MediVoice AI password was successfully reset.\nIf this wasn't you, contact Hospital Admin immediately.",
                                [target_user.email],
                            )
                    except Exception:
                        pass
                    AuditLog.objects.create(
                        user=target_user,
                        action_type="PASSWORD_RESET",
                        entity_name="User",
                        entity_id=target_user.user_id,
                        description="Password reset via Email OTP",
                        ip_address=request.META.get("REMOTE_ADDR", "127.0.0.1"),
                    )
                    _clear_pending_otp(request)
                    messages.success(request, "Password reset successful! You can now sign in with your new password.")
                    return redirect("login")
                elif purpose in ("register_verify", "staff_verify", "admin_setup"):
                    target_user.email_verified = True
                    target_user.account_status = "Active"
                    target_user.save(update_fields=["email_verified", "account_status", "updated_at"])
                    _clear_pending_otp(request)
                    if purpose == "admin_setup":
                        _complete_login_session(request, target_user)
                        messages.success(request, "Initial Admin email verified! Welcome to MediVoice AI Command Center.")
                        return _redirect_by_role(target_user.role.role_name)
                    messages.success(request, "Email verified and account activated! Please sign in.")
                    return redirect("login")
                elif purpose == "login_otp":
                    _clear_pending_otp(request)
                    _complete_login_session(request, target_user)
                    return _redirect_by_role(target_user.role.role_name)
                elif purpose == "change_email":
                    new_email = (token_obj.target_email or target_email or "").strip()
                    old_email = target_user.email
                    target_user.email = new_email
                    target_user.email_verified = True
                    target_user.save(update_fields=["email", "email_verified", "updated_at"])
                    AuditLog.objects.create(
                        user=target_user,
                        action_type="EMAIL_CHANGED",
                        entity_name="User",
                        entity_id=target_user.user_id,
                        description=f"Email updated from {old_email} to {new_email} via OTP",
                        ip_address=request.META.get("REMOTE_ADDR", "127.0.0.1"),
                    )
                    _clear_pending_otp(request)
                    messages.success(request, f"Email updated and verified to {new_email}!")
                    if request.session.get("app_user_id") == target_user.user_id:
                        return _redirect_by_role(target_user.role.role_name)
                    return redirect("login")

    cooldown_remaining = get_resend_cooldown_remaining(target_user, purpose, target_email=target_email)
    return render(
        request,
        "verify_otp.html",
        {
            "purpose": purpose,
            "purpose_label": PURPOSE_LABELS.get(purpose, "Email Verification"),
            "target_email": target_email,
            "cooldown_remaining": cooldown_remaining,
            "error": error,
            "info_msg": info_msg,
        },
    )


def cancel_otp_view(request):
    purpose = request.session.get("pending_otp_purpose")
    uid = request.session.get("app_user_id")
    role = request.session.get("app_user_role")
    _clear_pending_otp(request)
    if purpose == "change_email" and uid and role:
        return _redirect_by_role(role)
    return redirect("login")


def forgot_password_view(request):
    ensure_core_lookups()
    error = ""
    email = ""
    account_choices = []
    if request.method == "POST":
        email = (request.POST.get("email") or "").strip()
        selected_uid = (request.POST.get("selected_user_id") or "").strip()
        if selected_uid.isdigit():
            matches = list(User.objects.select_related("role").filter(user_id=int(selected_uid)))
        else:
            matches = list(
                User.objects.select_related("role")
                .filter(Q(email__iexact=email) | Q(phone=email))
                .order_by("user_id")
            )
        if not matches:
            error = "No account found with that email or phone number."
        elif len(matches) > 1 and not selected_uid:
            account_choices = matches
        else:
            target_user = matches[0]
            if target_user.account_status == "Blocked":
                error = "Account is Blocked. Please contact hospital administrator."
            else:
                sent, _, mail_err = _start_otp_flow(request, target_user, "forgot_password", next_step="login")
                if not sent:
                    error = mail_err or "Could not send password reset OTP email."
                else:
                    messages.info(request, f"A 6-digit password reset OTP has been sent to {target_user.email}.")
                    return redirect("verify_otp")
    return render(request, "forgot_password.html", {"error": error, "email": email, "account_choices": account_choices})


def request_change_email_view(request):
    uid = request.session.get("app_user_id")
    if not uid:
        messages.error(request, "Please sign in first to change your email address.")
        return redirect("login")
    cur_user = User.objects.select_related("role").filter(user_id=uid).first()
    if not cur_user:
        request.session.flush()
        return redirect("login")

    if request.method == "POST":
        new_email = (request.POST.get("new_email") or "").strip()
        if not new_email or "@" not in new_email or "." not in new_email.split("@")[-1]:
            messages.error(request, "Please enter a valid new email address.")
        elif new_email.lower() == cur_user.email.lower():
            messages.error(request, "New email must be different from your current email.")
        else:
            sent, _, mail_err = _start_otp_flow(request, cur_user, "change_email", recipient_email=new_email, next_step="dashboard")
            if not sent:
                messages.error(request, mail_err or "Could not send verification OTP to the new email.")
            else:
                messages.info(request, f"Enter the 6-digit verification OTP sent to your new email ({new_email}).")
                return redirect("verify_otp")

    return _redirect_by_role(cur_user.role.role_name)


def home(request):
    user, redir = _require_patient_user(request)
    if redir:
        return redir
    return render(request, "home.html", {"current_user": user})


def about(request):
    user, redir = _require_patient_user(request)
    if redir:
        return redir
    return render(request, "about.html", {"current_user": user})


def services(request):
    user, redir = _require_patient_user(request)
    if redir:
        return redir
    return render(request, "services.html", {"current_user": user})


def contact_view(request):
    user, redir = _require_patient_user(request)
    if redir:
        return redir
    hospital_setting = HospitalSetting.objects.first()
    if request.method == "POST":
        subject = (request.POST.get("subject") or "Patient Inquiry").strip()
        msg_body = (request.POST.get("message") or "").strip()
        admin_or_rec = User.objects.filter(role__role_name__in=["Admin", "Receptionist"]).first()
        if admin_or_rec:
            Notification.objects.create(
                user=admin_or_rec,
                notification_type="Contact Inquiry",
                title=f"Patient Inquiry: {subject}",
                message=f"From {user.full_name} ({user.phone}): {msg_body}",
                channel="InApp",
                delivery_status="Sent",
                sent_at=timezone.now(),
            )
        messages.success(request, "Your message has been sent to the hospital reception desk.")
        return redirect("contact")
    return render(request, "contact.html", {"current_user": user, "hospital_setting": hospital_setting})


def patient_profile(request):
    user, redir = _require_patient_user(request)
    if redir:
        return redir

    patient_profile, _ = PatientProfile.objects.get_or_create(
        user=user,
        defaults={"patient_code": f"PAT-{1000 + user.user_id}"},
    )

    if request.method == "POST":
        action = request.POST.get("action", "")
        if action == "update_profile":
            phone = (request.POST.get("phone") or "").strip()
            em_phone = (request.POST.get("emergency_contact_phone") or "").strip()
            dob_val, dob_err = _validate_dob(request.POST.get("date_of_birth"))
            if not re.fullmatch(r"\d{10}", phone):
                messages.error(request, "Phone number must be exactly 10 digits (numbers only).")
            elif em_phone and not re.fullmatch(r"\d{10}", em_phone):
                messages.error(request, "Emergency contact phone must be exactly 10 digits (numbers only).")
            elif dob_err:
                messages.error(request, dob_err)
            elif User.objects.filter(phone=phone).exclude(user_id=user.user_id).exists():
                messages.error(request, "This phone number is already used by another account.")
            else:
                user.full_name = (request.POST.get("full_name") or user.full_name).strip()
                user.phone = phone
                user.save()
                request.session["app_user_name"] = user.full_name

                patient_profile.gender = (request.POST.get("gender") or "").strip() or None
                patient_profile.blood_group = (request.POST.get("blood_group") or "").strip() or None
                patient_profile.date_of_birth = dob_val
                patient_profile.address = (request.POST.get("address") or "").strip() or None
                patient_profile.emergency_contact_name = (request.POST.get("emergency_contact_name") or "").strip() or None
                patient_profile.emergency_contact_phone = em_phone or None
                patient_profile.save()
                messages.success(request, "Profile updated successfully.")
            return redirect("patient_profile")

        elif action == "delete_patient_account":
            if request.POST.get("confirm_delete") != "yes":
                messages.error(request, "Please confirm permanent account deletion before submitting.")
                return redirect("patient_profile")
            delete_users_cascade([user])
            request.session.flush()
            messages.success(
                request,
                "Your patient account and profile data have been permanently deleted. Please register again to use MediVoice AI.",
            )
            return redirect("register")

        elif action == "book_appointment":
            doc = get_object_or_404(DoctorProfile, doctor_id=request.POST.get("doctor_id"))
            req_date = request.POST.get("requested_date") or str(date.today())
            req_time = request.POST.get("requested_time") or "10:30"
            code = f"APT-{date.today().year}-{Appointment.objects.count() + 101}"
            appt = Appointment.objects.create(
                appointment_code=code,
                patient=patient_profile,
                doctor=doc,
                department=doc.department,
                requested_date=req_date,
                requested_time=req_time,
                appointment_date=req_date,
                appointment_time=req_time,
                appointment_type=request.POST.get("appointment_type", "In-Person"),
                request_source="Text",
                status="Pending",
                reason_for_visit=(request.POST.get("reason_for_visit") or "").strip(),
            )
            for rec_user in User.objects.filter(role__role_name="Receptionist", account_status="Active"):
                Notification.objects.create(
                    user=rec_user,
                    appointment=appt,
                    notification_type="New Appointment Request",
                    title=f"New Appointment Request: {code}",
                    message=f"{user.full_name} requested {doc.user.full_name} ({doc.department.department_name}) on {req_date} at {req_time}.",
                    channel="InApp",
                    delivery_status="Sent",
                    sent_at=timezone.now(),
                )
            messages.success(request, f"Appointment request {code} submitted! Once Reception confirms, you and your doctor will receive a confirmation email & automatic 24h/2h reminders.")
            return redirect("patient_profile")

    appointments = Appointment.objects.select_related("doctor__user", "department").filter(patient=patient_profile).order_by("-appointment_date", "-appointment_time")
    visits_qs = list(PatientVisit.objects.select_related("doctor__user", "doctor__department", "appointment").filter(patient=patient_profile).order_by("-visit_date"))
    for v in visits_qs:
        v.formatted_medicines = _format_prescription_lines(v.treatment_notes)
    followups = FollowUp.objects.select_related("doctor__user", "doctor__department").filter(patient=patient_profile).order_by("followup_date")
    reports = HealthReport.objects.select_related("report_type", "visit").filter(patient=patient_profile).order_by("-report_date", "-uploaded_at")
    doctors = DoctorProfile.objects.select_related("user", "department").filter(user__account_status="Active").order_by("user__full_name")
    appt_reminders = (
        Notification.objects.select_related("appointment__doctor__user")
        .filter(user=user, channel="Email", notification_type__in=["Appointment Reminder 24h", "Appointment Reminder 2h"])
        .order_by("scheduled_at")
    )

    return render(
        request,
        "patient_profile.html",
        {
            "app_user": user,
            "patient_profile": patient_profile,
            "appointments": appointments,
            "appt_reminders": appt_reminders,
            "visits": visits_qs,
            "followups": followups,
            "reports": reports,
            "doctors": doctors,
        },
    )


def _format_prescription_lines(treatment_notes):
    if not treatment_notes:
        return ["No medicines listed."]
    try:
        items = json.loads(treatment_notes)
        if isinstance(items, list):
            out = []
            for idx, m in enumerate(items, 1):
                name = m.get("name", "-")
                dosage = m.get("dosage", "-")
                freq = m.get("frequency", "-")
                dur = m.get("duration", "-")
                food = m.get("food", "-")
                instr = m.get("instructions", "")
                out.append(f"{idx}. {name} | Dosage: {dosage} | {freq} | {dur} | {food}")
                if instr:
                    out.append(f"   Note: {instr}")
            return out or ["No medicines listed."]
    except Exception:
        pass
    return [treatment_notes]


def _get_logged_in_user(request):
    uid = request.session.get("app_user_id")
    if not uid:
        return None
    return User.objects.select_related("role").filter(user_id=uid, account_status="Active").first()


def download_visit_pdf(request, visit_id):
    cur_user = _get_logged_in_user(request)
    if not cur_user:
        return redirect("login")

    qs = PatientVisit.objects.select_related("patient__user", "doctor__user", "doctor__department", "appointment")
    if cur_user.role.role_name == "Patient":
        visit = get_object_or_404(qs, visit_id=visit_id, patient__user=cur_user)
    elif cur_user.role.role_name in ("Doctor", "Admin"):
        visit = get_object_or_404(qs, visit_id=visit_id)
    else:
        return redirect("login")

    lines = [
        f"Appointment Code: {visit.appointment.appointment_code}",
        f"Patient Name: {visit.patient.user.full_name} ({visit.patient.patient_code})",
        f"Phone: {visit.patient.user.phone}",
        f"Doctor: {visit.doctor.user.full_name} ({visit.doctor.department.department_name})",
        f"Visit Date: {visit.visit_date.strftime('%d %b %Y, %I:%M %p')}",
        "------------------------------------------------------------------",
        f"Symptoms / Chief Complaint: {visit.chief_complaint or '-'}",
        f"Clinical Observations: {visit.observations or '-'}",
        f"Diagnosis: {visit.diagnosis_notes or '-'}",
        f"Doctor Notes: {visit.clinical_notes or '-'}",
        "",
        "PRESCRIBED MEDICINES & TREATMENT:",
        *_format_prescription_lines(visit.treatment_notes),
    ]
    pdf_bytes = generate_medical_pdf("Clinical Visit & Prescription Summary", "Official Patient Prescription Document", lines)
    resp = HttpResponse(pdf_bytes, content_type="application/pdf")
    resp["Content-Disposition"] = f'attachment; filename="prescription_{visit.visit_id}.pdf"'
    return resp


def download_report_pdf(request, report_id):
    import mimetypes
    import os
    cur_user = _get_logged_in_user(request)
    if not cur_user:
        return redirect("login")

    qs = HealthReport.objects.select_related("patient__user", "report_type", "uploaded_by")
    if cur_user.role.role_name == "Patient":
        rep = get_object_or_404(qs, report_id=report_id, patient__user=cur_user)
    elif cur_user.role.role_name in ("Doctor", "Admin"):
        rep = get_object_or_404(qs, report_id=report_id)
    else:
        return redirect("login")

    # Serve original uploaded file (PDF, image, doc, etc.) if available on disk or embedded
    mime_emb, bytes_emb = rep.embedded_file_tuple()
    if bytes_emb:
        resp = HttpResponse(bytes_emb, content_type=mime_emb)
        resp["Content-Disposition"] = f'attachment; filename="{rep.file_name or f"report_{rep.report_id}"}"'
        return resp
    if rep.file_path and os.path.isfile(rep.file_path):
        guessed_mime = mimetypes.guess_type(rep.file_name or rep.file_path)[0] or "application/octet-stream"
        with open(rep.file_path, "rb") as f:
            resp = HttpResponse(f.read(), content_type=guessed_mime)
        resp["Content-Disposition"] = f'attachment; filename="{rep.file_name or os.path.basename(rep.file_path)}"'
        return resp

    lines = [
        f"Report Title: {rep.report_title}",
        f"Report Category: {rep.report_type.type_name}",
        f"Patient Name: {rep.patient.user.full_name} ({rep.patient.patient_code})",
        f"Phone: {rep.patient.user.phone}",
        f"Report Date: {rep.report_date.strftime('%d %b %Y') if rep.report_date else '-'}",
        f"Uploaded By: {rep.uploaded_by.full_name}",
        f"Status: {rep.file_type}",
        "------------------------------------------------------------------",
        "DIAGNOSTIC FINDINGS & DOCTOR REMARKS:",
        rep.clean_description or "No additional clinical notes.",
    ]
    pdf_bytes = generate_medical_pdf(f"Medical Report: {rep.report_title}", f"Category: {rep.report_type.type_name}", lines)
    resp = HttpResponse(pdf_bytes, content_type="application/pdf")
    resp["Content-Disposition"] = f'attachment; filename="report_{rep.report_id}.pdf"'
    return resp


def assistant_api(request):
    user = _get_logged_in_user(request)
    if not user:
        return JsonResponse({"reply": "Your session expired. Please refresh or sign in again to continue."}, status=401)
    if request.method != "POST":
        return JsonResponse({"error": "POST required"}, status=405)

    try:
        payload = json.loads(request.body.decode("utf-8"))
    except Exception:
        payload = {}
    text = (payload.get("message") or "").strip()
    channel = payload.get("channel", "Text")
    if channel not in ("Voice", "Text"):
        channel = "Text"
    explicit_lang = payload.get("language")
    if not text:
        return JsonResponse({"reply": "Please type or speak your health or hospital question so I can help."})

    result = process_assistant_turn(
        request,
        user,
        text,
        channel=channel,
        explicit_lang=explicit_lang,
        client_booking_state=payload.get("booking_state"),
        format_prescriptions_fn=_format_prescription_lines,
    )
    reply = result["reply"]
    intent_name = result.get("intent", "hospital_faq")

    session = AssistantSession.objects.filter(user=user, channel=channel, session_status="Active").first()
    if not session:
        session = AssistantSession.objects.create(
            session_code=f"SES-{user.user_id}-{channel[:1]}-{secrets.token_hex(4)}",
            user=user,
            channel=channel,
            session_status="Active",
        )
    intent_obj = IntentCategory.objects.filter(intent_name=intent_name).first()
    AssistantMessage.objects.create(
        session=session,
        sender_type="User",
        message_text=text,
        intent=intent_obj,
        confidence_score=Decimal("0.9500"),
    )
    AssistantMessage.objects.create(
        session=session,
        sender_type="Assistant",
        message_text=reply,
        intent=intent_obj,
        confidence_score=Decimal("0.9800"),
    )
    return JsonResponse(result)


def _split_tts_chunks(text: str, max_len: int = 170):
    clean = re.sub(r"[|•]+", ", ", (text or "").strip())
    clean = re.sub(r"\s+", " ", clean).strip()
    if not clean:
        return []
    parts = re.split(r"(?<=[.!?।])\s+", clean)
    chunks = []
    cur = ""
    for part in parts:
        if len(cur) + len(part) + 1 <= max_len:
            cur = f"{cur} {part}".strip() if cur else part
        else:
            if cur:
                chunks.append(cur)
            if len(part) <= max_len:
                cur = part
            else:
                words = part.split(" ")
                cur = ""
                for w in words:
                    if len(cur) + len(w) + 1 <= max_len:
                        cur = f"{cur} {w}".strip() if cur else w
                    else:
                        if cur:
                            chunks.append(cur)
                        cur = w[:max_len]
    if cur:
        chunks.append(cur)
    return chunks[:8]


def assistant_tts_view(request):
    """Serve native Gujarati, Hindi, and English neural MP3 audio for clear Voice Assistant playback."""
    import urllib.parse
    import urllib.request

    user = _get_logged_in_user(request)
    if not user:
        return HttpResponse(status=401)

    text = (request.GET.get("text") or "").strip()
    lang = (request.GET.get("lang") or "en").strip().lower()
    tl_map = {"gu": "gu", "hi": "hi", "en": "en"}
    tl = tl_map.get(lang, "en")
    chunks = _split_tts_chunks(text)
    if not chunks:
        return HttpResponse(status=400)

    audio_parts = []
    for chunk in chunks:
        q = urllib.parse.quote(chunk)
        url = f"https://translate.google.com/translate_tts?ie=UTF-8&tl={tl}&client=tw-ob&q={q}"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
        try:
            with urllib.request.urlopen(req, timeout=8) as resp:
                data = resp.read()
                if data:
                    audio_parts.append(data)
        except Exception:
            return HttpResponse(status=503)

    if not audio_parts:
        return HttpResponse(status=503)
    resp = HttpResponse(b"".join(audio_parts), content_type="audio/mpeg")
    resp["Cache-Control"] = "no-store"
    return resp


def assistant_status_api(request):
    """Return latest patient appointment status for live Voice/Chat AI status syncing."""
    user = _get_logged_in_user(request)
    if not user:
        return JsonResponse({"latest_appointment": None}, status=401)
    patient_profile = PatientProfile.objects.filter(user=user).first()
    return JsonResponse({"latest_appointment": _latest_appt_payload(patient_profile)})


def cron_appointment_reminders_view(request):
    """Idempotent endpoint to dispatch due 24-hour and 2-hour appointment reminders (Vercel + Local parity)."""
    sent_count = process_due_appointment_reminders(limit=50)
    return JsonResponse({"ok": True, "reminders_sent": sent_count, "timezone": str(timezone.get_current_timezone())})
