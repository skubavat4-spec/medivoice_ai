import json
import re
from datetime import date, timedelta
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.hashers import check_password, make_password
from django.core import signing
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from accounts.models import DoctorProfile, PatientProfile, ReceptionistProfile, Role, User
from appointments.models import Appointment
from assistant.models import AssistantMessage, AssistantSession, IntentCategory
from django.conf import settings
from config.lookups import ensure_core_lookups
from config.otp_service import PURPOSE_LABELS, get_resend_cooldown_remaining, issue_otp, verify_otp
from config.pdf_utils import generate_medical_pdf
from hospital.models import Department, HospitalFAQ, HospitalSetting
from notifications.models import Notification
from patientcare.models import FollowUp, HealthReport, PatientVisit
from security.models import AuditLog, UserSession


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
    if request.method == "POST":
        email = (request.POST.get("email") or "").strip()
        password = request.POST.get("password") or ""

        app_user = User.objects.select_related("role").filter(email__iexact=email).first()
        if not app_user:
            error = "Account not found. Please register first before logging in."
        elif not check_password(password, app_user.password_hash):
            error = "Incorrect password. Please try again."
        elif app_user.account_status == "Blocked":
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
            error = f"Account is {app_user.account_status}. Please contact hospital administrator."
        else:
            sent, _, mail_err = _start_otp_flow(request, app_user, "login_otp", next_step="dashboard")
            if not sent:
                error = mail_err or "Failed to send login OTP email."
            else:
                return redirect("verify_otp")

    return render(request, "login.html", {"error": error})


def register_view(request):
    """Public registration is strictly for Patients only (prevents staff role spoofing)."""
    ensure_core_lookups()
    if request.session.get("app_user_id") and request.session.get("app_user_role"):
        return _redirect_by_role(request.session.get("app_user_role"))

    error = ""
    form_data = {}

    if request.method == "POST":
        full_name = (request.POST.get("full_name") or "").strip()
        phone = (request.POST.get("phone") or "").strip()
        email = (request.POST.get("email") or "").strip().lower()
        password = request.POST.get("password") or ""
        confirm_password = request.POST.get("confirm_password") or ""
        form_data = {"full_name": full_name, "phone": phone, "email": email}

        if not full_name:
            error = "Full name is required."
        elif not re.fullmatch(r"\d{10}", phone):
            error = "Phone number must be exactly 10 digits (numbers 0-9 only)."
        elif len(password) < 8:
            error = "Password must be at least 8 characters long."
        elif password != confirm_password:
            error = "Passwords do not match."
        elif User.objects.filter(email__iexact=email).exists():
            error = "An account with this email already exists. Please login."
        elif User.objects.filter(phone=phone).exists():
            error = "An account with this 10-digit phone number already exists."
        else:
            request.session["pending_register_data"] = {
                "full_name": full_name,
                "phone": phone,
                "email": email,
                "password_hash": make_password(password),
                "gender": (request.POST.get("gender") or "").strip() or None,
                "date_of_birth": request.POST.get("date_of_birth") or None,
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

    return render(request, "register.html", {"error": error, "form_data": form_data})


def staff_register_view(request, token):
    """Tamper-proof, email-locked invite registration for Doctors & Receptionists."""
    ensure_core_lookups()
    try:
        payload = signing.loads(token, salt=STAFF_INVITE_SALT, max_age=60 * 60 * 24 * 7)
        invite_role = payload.get("role")
        invite_email = (payload.get("email") or "").strip().lower()
        dept_id = payload.get("dept_id")
        if invite_role not in ("Doctor", "Receptionist") or not invite_email:
            raise ValueError("Invalid payload")
    except Exception:
        return render(request, "staff_register.html", {"invalid_reason": "Invalid or Expired Staff Invite Link", "invite_role": "Staff"})

    if User.objects.filter(email__iexact=invite_email).exists():
        return render(request, "staff_register.html", {"invalid_reason": "This invite link has already been used. Please login with your email.", "invite_role": invite_role})

    invite_dept = Department.objects.filter(department_id=dept_id).first() if invite_role == "Doctor" else None
    if invite_role == "Doctor" and not invite_dept:
        invite_dept = Department.objects.filter(status="Active").first()

    error = ""
    form_data = {}

    if request.method == "POST":
        full_name = (request.POST.get("full_name") or "").strip()
        phone = (request.POST.get("phone") or "").strip()
        password = request.POST.get("password") or ""
        confirm_password = request.POST.get("confirm_password") or ""
        form_data = {"full_name": full_name, "phone": phone}

        if not full_name:
            error = "Full name is required."
        elif not re.fullmatch(r"\d{10}", phone):
            error = "Phone number must be exactly 10 digits (numbers 0-9 only)."
        elif invite_role == "Doctor" and not (request.POST.get("license_number") or "").strip():
            error = "Medical Registration / License Number is required."
        elif len(password) < 8:
            error = "Password must be at least 8 characters long."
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
                "specialization": (request.POST.get("specialization") or "Consultant").strip(),
                "experience_years": int(request.POST.get("experience_years") or 1),
                "consultation_fee": str(request.POST.get("consultation_fee") or "500"),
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

    is_pre_reg_patient = (not uid and purpose == "register_verify" and bool(pending_reg))
    is_pre_reg_staff = (not uid and purpose == "staff_verify" and bool(pending_staff))

    if not purpose or (not uid and not is_pre_reg_patient and not is_pre_reg_staff):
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
                if len(new_password) < 8:
                    error = "New password must be at least 8 characters long."
                elif new_password != confirm_password:
                    error = "New passwords do not match. Please verify both fields."

            if not error:
                ok, msg, token_obj = verify_otp(
                    target_user, purpose, entered_otp, request=request, target_email=target_email
                )
                if not ok:
                    error = msg
                elif is_pre_reg_patient:
                    if User.objects.filter(email__iexact=pending_reg["email"]).exists() or User.objects.filter(phone=pending_reg["phone"]).exists():
                        _clear_pending_otp(request)
                        messages.error(request, "An account with this email or phone was already registered.")
                        return redirect("register")
                    role_obj = get_object_or_404(Role, role_name="Patient")
                    user = User.objects.create(
                        role=role_obj,
                        full_name=pending_reg["full_name"],
                        email=pending_reg["email"],
                        phone=pending_reg["phone"],
                        password_hash=pending_reg["password_hash"],
                        account_status="Active",
                        email_verified=True,
                    )
                    PatientProfile.objects.create(
                        user=user,
                        patient_code=f"PAT-{1000 + user.user_id}",
                        gender=pending_reg.get("gender"),
                        date_of_birth=pending_reg.get("date_of_birth"),
                    )
                    if token_obj:
                        token_obj.user = user
                        token_obj.save(update_fields=["user"])
                    AuditLog.objects.create(
                        user=user,
                        action_type="PATIENT_REGISTERED_VERIFIED",
                        entity_name="User",
                        entity_id=user.user_id,
                        description=f"Patient {user.email} verified email OTP before completing registration",
                        ip_address=request.META.get("REMOTE_ADDR", "127.0.0.1"),
                    )
                    _clear_pending_otp(request)
                    messages.success(request, "Email verified and registration completed! Please sign in.")
                    return redirect("login")
                elif is_pre_reg_staff:
                    if User.objects.filter(email__iexact=pending_staff["invite_email"]).exists() or User.objects.filter(phone=pending_staff["phone"]).exists():
                        _clear_pending_otp(request)
                        messages.error(request, "This staff email or phone is already registered.")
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
                    _clear_pending_otp(request)
                    messages.success(request, f"{invite_role} email verified and registration completed! Please sign in.")
                    return redirect("login")
                elif purpose == "forgot_password":
                    target_user.password_hash = make_password(new_password)
                    target_user.email_verified = True
                    if target_user.account_status == "Inactive":
                        target_user.account_status = "Active"
                    target_user.save(update_fields=["password_hash", "email_verified", "account_status", "updated_at"])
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
                    if User.objects.filter(email__iexact=new_email).exclude(user_id=target_user.user_id).exists():
                        error = "That email address is already registered to another account."
                    else:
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
    if request.method == "POST":
        email = (request.POST.get("email") or "").strip()
        target_user = User.objects.filter(email__iexact=email).first()
        if not target_user:
            error = "No account found with that email address."
        elif target_user.account_status == "Blocked":
            error = "Account is Blocked. Please contact hospital administrator."
        else:
            sent, _, mail_err = _start_otp_flow(request, target_user, "forgot_password", next_step="login")
            if not sent:
                error = mail_err or "Could not send password reset OTP email."
            else:
                messages.info(request, f"A 6-digit password reset OTP has been sent to {target_user.email}.")
                return redirect("verify_otp")
    return render(request, "forgot_password.html", {"error": error, "email": email})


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
        elif User.objects.filter(email__iexact=new_email).exclude(user_id=cur_user.user_id).exists():
            messages.error(request, "This email address is already registered to another user.")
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
            if not re.fullmatch(r"\d{10}", phone):
                messages.error(request, "Phone number must be exactly 10 digits (numbers only).")
            elif em_phone and not re.fullmatch(r"\d{10}", em_phone):
                messages.error(request, "Emergency contact phone must be exactly 10 digits (numbers only).")
            elif User.objects.filter(phone=phone).exclude(user_id=user.user_id).exists():
                messages.error(request, "This phone number is already used by another account.")
            else:
                user.full_name = (request.POST.get("full_name") or user.full_name).strip()
                user.phone = phone
                user.save()
                request.session["app_user_name"] = user.full_name

                patient_profile.gender = (request.POST.get("gender") or "").strip() or None
                patient_profile.blood_group = (request.POST.get("blood_group") or "").strip() or None
                patient_profile.date_of_birth = request.POST.get("date_of_birth") or None
                patient_profile.address = (request.POST.get("address") or "").strip() or None
                patient_profile.emergency_contact_name = (request.POST.get("emergency_contact_name") or "").strip() or None
                patient_profile.emergency_contact_phone = em_phone or None
                patient_profile.save()
                messages.success(request, "Profile updated successfully.")
            return redirect("patient_profile")

        elif action == "book_appointment":
            doc = get_object_or_404(DoctorProfile, doctor_id=request.POST.get("doctor_id"))
            req_date = request.POST.get("requested_date") or str(date.today())
            req_time = request.POST.get("requested_time") or "10:30"
            code = f"APT-{date.today().year}-{Appointment.objects.count() + 101}"
            Appointment.objects.create(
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
            messages.success(request, f"Appointment request {code} submitted! Reception desk will confirm shortly.")
            return redirect("patient_profile")

    appointments = Appointment.objects.select_related("doctor__user", "department").filter(patient=patient_profile).order_by("-appointment_date", "-appointment_time")
    visits_qs = list(PatientVisit.objects.select_related("doctor__user", "doctor__department", "appointment").filter(patient=patient_profile).order_by("-visit_date"))
    for v in visits_qs:
        v.formatted_medicines = _format_prescription_lines(v.treatment_notes)
    followups = FollowUp.objects.select_related("doctor__user", "doctor__department").filter(patient=patient_profile).order_by("followup_date")
    reports = HealthReport.objects.select_related("report_type", "visit").filter(patient=patient_profile).order_by("-report_date", "-uploaded_at")
    doctors = DoctorProfile.objects.select_related("user", "department").filter(user__account_status="Active").order_by("user__full_name")

    return render(
        request,
        "patient_profile.html",
        {
            "app_user": user,
            "patient_profile": patient_profile,
            "appointments": appointments,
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
        rep.description or "No additional clinical notes.",
    ]
    pdf_bytes = generate_medical_pdf(f"Medical Report: {rep.report_title}", f"Category: {rep.report_type.type_name}", lines)
    resp = HttpResponse(pdf_bytes, content_type="application/pdf")
    resp["Content-Disposition"] = f'attachment; filename="report_{rep.report_id}.pdf"'
    return resp


def _match_health_guidance(q: str):
    health_rules = [
        (("fever", "bukhar", "temperature", "viral", "chills"), "General Medicine",
         "For mild fever: stay well hydrated (water, ORS, soups), take adequate rest, wear light clothes, and monitor temperature every 4-6 hours. Seek immediate care if fever exceeds 103 F, lasts >3 days, or comes with breathing difficulty or severe weakness."),
        (("cold", "cough", "khansi", "jukam", "sore throat", "flu", "throat"), "General Medicine",
         "For cold & cough: drink warm fluids/ginger-honey water, do warm saline gargles 2-3 times daily, and try steam inhalation. Consult a doctor if cough persists beyond 7 days or if you notice chest pain/shortness of breath."),
        (("headache", "migraine", "sir dard", "sar dard", "dizzy", "dizziness"), "Neurology",
         "For headache/migraine: rest in a quiet, dimly lit room, drink plenty of water, and limit screen strain. Consult Neurology immediately if headache is sudden/severe, or accompanied by vision changes, vomiting, or numbness."),
        (("chest pain", "heart", "bp", "blood pressure", "hypertension", "palpitation", "breath"), "Cardiology",
         "Heart/BP Note: Monitor blood pressure calmly while seated and avoid excess salt or exertion. URGENT: If you experience crushing chest pain, sweating, left arm/jaw pain, or severe breathlessness, visit Emergency / Cardiology immediately."),
        (("stomach", "acidity", "gas", "pet dard", "vomit", "diarrhea", "ulcer", "digestion"), "General Medicine",
         "For stomach/acidity issues: eat small bland meals (khichdi, curd, banana), stay hydrated with ORS, and avoid spicy/fried food or lying down right after eating. See a doctor if pain is sharp/severe or persists >24 hours."),
        (("sugar", "diabetes", "insulin", "glucose"), "General Medicine",
         "Diabetes Care: Track fasting and post-meal glucose regularly, follow balanced high-fiber low-sugar meals, take prescribed medicines on time, and stay physically active (30 min brisk walk daily)."),
        (("skin", "rash", "allergy", "itching", "khujli", "acne", "eczema"), "Dermatology",
         "Skin Care: Avoid scratching, use mild fragrance-free cleansers, and keep the area clean and dry. Consult Dermatology before applying steroid creams, or urgently if rash spreads with swelling/breathing trouble."),
        (("bone", "joint", "knee", "back pain", "fracture", "neck", "ortho", "sprain"), "Orthopedics",
         "Bone & Joint Care: Rest the affected joint, apply an ice pack for acute swelling (15 mins), and maintain good posture. Visit Orthopedics if there is severe swelling, inability to bear weight, or pain after injury."),
        (("child", "baby", "kid", "pediatric", "baccha", "vaccination", "vaccine"), "Pediatrics",
         "Child Care: Keep children well hydrated and monitor fever/activity closely. Seek Pediatrics care promptly if a young child is lethargic, refusing fluids, or has high fever/breathing fast."),
        (("diet", "sleep", "stress", "water", "nutrition", "exercise", "health", "wellness", "healthy"), "General Medicine",
         "Daily Wellness Tip: Drink 2.5-3L water daily, eat balanced protein + seasonal vegetables, sleep 7-8 hours consistently, and aim for 30 minutes of daily moderate movement."),
    ]
    for keywords, dept_name, advice in health_rules:
        if any(k in q for k in keywords):
            return dept_name, advice
    return None, None


def assistant_api(request):
    user, redir = _require_patient_user(request)
    if redir:
        return JsonResponse({"reply": "Please login to use MediVoice AI Assistant."}, status=401)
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
    if not text:
        return JsonResponse({"reply": "Please share your health or hospital question so I can assist."})

    q = text.lower()
    patient_profile = PatientProfile.objects.filter(user=user).first()
    setting = HospitalSetting.objects.first()
    docs = DoctorProfile.objects.select_related("user", "department").filter(user__account_status="Active")
    depts = Department.objects.filter(status="Active").order_by("department_name")

    intent_name = "hospital_faq"
    reply = ""

    # 1. Check Patient's own medical records / appointments / reports / medicines / follow-ups
    if any(w in q for w in ("my ", "report", "pdf", "medicine", "prescription", "follow", "visit", "status")) and not any(w in q for w in ("book", "emergency")):
        intent_name = "fetch_report"
        appt_cnt = Appointment.objects.filter(patient=patient_profile).count() if patient_profile else 0
        vis_cnt = PatientVisit.objects.filter(patient=patient_profile).count() if patient_profile else 0
        fu_qs = FollowUp.objects.filter(patient=patient_profile, status__in=["Upcoming", "Due"]).order_by("followup_date") if patient_profile else []
        rep_cnt = HealthReport.objects.filter(patient=patient_profile).count() if patient_profile else 0
        next_fu = f" Next follow-up: {fu_qs[0].followup_date.strftime('%d %b %Y')} ({fu_qs[0].instructions})." if fu_qs else ""
        reply = f"Your Care Summary ({user.full_name}): {appt_cnt} appointment(s), {vis_cnt} doctor visit(s)/prescription(s), {len(fu_qs)} upcoming follow-up(s), and {rep_cnt} downloadable PDF report(s). Open your Profile page to view medicines or download PDFs!{next_fu}"

    # 2. Check General Health Questions
    elif _match_health_guidance(q)[0] is not None:
        intent_name = "general_health"
        rec_dept, advice = _match_health_guidance(q)
        dept_docs = docs.filter(department__department_name__iexact=rec_dept)
        if dept_docs.exists():
            doc_str = ", ".join(f"{d.user.full_name} (Fee ₹{d.consultation_fee or 500})" for d in dept_docs[:3])
            reply = f"{advice} Recommended Department: {rec_dept}. Available specialist(s): {doc_str}. (Note: For accurate diagnosis, always consult our doctor.)"
        else:
            reply = f"{advice} Recommended Department: {rec_dept}. You can book an appointment with a specialist in your Profile."

    # 3. Appointment Booking queries
    elif any(w in q for w in ("book", "appointment", "schedule", "slot")):
        intent_name = "book_appointment"
        if docs.exists():
            doc_names = ", ".join(f"{d.user.full_name} ({d.department.department_name})" for d in docs[:5])
            reply = f"You can book an appointment anytime from Profile -> Book Appointment! Registered doctors: {doc_names}."
        else:
            reply = "You can book appointments from your Profile page once doctors register on MediVoice AI."

    # 4. Hospital Departments, Doctors, Timings, Contact, Emergency
    elif any(w in q for w in ("hospital", "department", "doctor", "specialist", "timing", "time", "hour", "emergency", "address", "contact", "phone", "service", "location", "fee")):
        intent_name = "doctor_timings"
        hosp_name = setting.hospital_name if setting else "MediVoice AI Hospital"
        hours = f"{setting.opening_time.strftime('%I:%M %p')} - {setting.closing_time.strftime('%I:%M %p')} ({setting.working_days or 'Mon-Sat'})" if setting and setting.opening_time and setting.closing_time else "Mon-Sat OPD Hours (Emergency 24/7)"
        emerg = setting.emergency_contact if setting and setting.emergency_contact else (setting.contact_number if setting and setting.contact_number else "Visit Contact Us page")
        dept_list = ", ".join(d.department_name for d in depts)
        doc_list = ", ".join(f"{d.user.full_name} ({d.department.department_name}, ₹{d.consultation_fee or 500})" for d in docs[:5]) if docs.exists() else "No doctors registered yet"
        reply = f"{hosp_name} | OPD: {hours} | Emergency: {emerg}. Departments: {dept_list}. Doctors: {doc_list}."

    else:
        # Match Hospital FAQs dynamically
        matched_faq = None
        for faq in HospitalFAQ.objects.filter(status="Active"):
            kws = [k.strip().lower() for k in (faq.keywords or "").split(",") if k.strip()]
            if any(k in q for k in kws) or any(word in faq.question.lower() for word in q.split() if len(word) > 3):
                matched_faq = faq
                break
        if matched_faq:
            reply = matched_faq.answer
        else:
            reply = (
                f"Hello {user.full_name}! I can answer normal health questions (fever, headache, BP, stomach, skin, diet, etc.) "
                f"AND all hospital queries (departments, doctors, timings, emergency info, or your medicines, follow-ups & PDF reports). What would you like to ask?"
            )

    session = AssistantSession.objects.filter(user=user, channel=channel, session_status="Active").first()
    if not session:
        session = AssistantSession.objects.create(
            session_code=f"SES-{user.user_id}-{int(timezone.now().timestamp())}",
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
    return JsonResponse({"reply": reply})
