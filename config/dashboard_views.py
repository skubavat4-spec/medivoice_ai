import json
import re
import secrets
from datetime import date, datetime, timedelta
from decimal import Decimal

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.hashers import check_password, make_password
from django.core import signing
from django.core.mail import EmailMultiAlternatives, send_mail
from django.db.models import Avg, Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape

from accounts.models import (
    DoctorProfile,
    PatientProfile,
    ReceptionistProfile,
    Role,
    User,
)
from appointments.models import Appointment, AppointmentStatusHistory
from assistant.models import AssistantMessage, AssistantSession, IntentCategory
from config.lookups import ensure_core_lookups
from config.otp_service import issue_otp, send_medivoice_email, verify_otp
from config.views import validate_strong_password
from hospital.models import Department, DoctorAvailability, DoctorLeave, HospitalFAQ, HospitalSetting
from notifications.models import Feedback, Notification
from patientcare.models import FollowUp, HealthReport, HealthReportType, PatientVisit
from security.models import AuditLog, PasswordResetToken, UserSession


def _send_and_record_staff_invite(request, admin_user, inv_role, inv_email, inv_name="", dept_id_int=0):
    dept_obj = Department.objects.filter(department_id=dept_id_int).first() if (inv_role == "Doctor" and dept_id_int) else None
    invite_code = "MV-" + "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(6))

    PasswordResetToken.objects.filter(
        user__isnull=True, purpose__startswith="inv:", target_email__iexact=inv_email, is_used=False
    ).update(is_used=True)
    tok = PasswordResetToken.objects.create(
        user=None,
        token_hash=f"{make_password(invite_code)}||{inv_name}" if inv_name else make_password(invite_code),
        purpose=f"inv:{inv_role}:{dept_id_int}",
        target_email=inv_email,
        attempt_count=0,
        is_blocked=False,
        last_sent_at=timezone.now(),
        expires_at=timezone.now() + timedelta(days=7),
        is_used=False,
    )
    payload = {"role": inv_role, "email": inv_email, "inv_id": tok.reset_id, "name": inv_name}
    if inv_role == "Doctor" and dept_id_int:
        payload["dept_id"] = dept_id_int
    token = signing.dumps(payload, salt="medivoice-staff-invite-v1")
    invite_link = request.build_absolute_uri(reverse("root")) + f"?invite={token}"

    dept_line = f"Department: {dept_obj.department_name}\n" if dept_obj else ""
    dept_html = f"<p style='margin:4px 0;'><strong>Department:</strong> {escape(dept_obj.department_name)}</p>" if dept_obj else ""
    greet = inv_name or inv_role
    email_sent = False
    email_err = ""
    text_body = (
        f"Hello {greet},\n\n"
        f"Hospital Admin has invited you to register as a verified {inv_role} on MediVoice AI.\n"
        f"{dept_line}"
        f"Registered Email: {inv_email}\n\n"
        f"Option 1 - Click your Invitation Link:\n{invite_link}\n\n"
        f"Option 2 - Use Invitation Code on MediVoice AI (Register -> Have Staff Invitation?):\n"
        f"Invitation Code: {invite_code}\n\n"
        f"This invitation is single-use, valid for 7 days, and locked to {inv_email}.\n\n"
        f"- MediVoice AI Hospital Administration"
    )
    html_body = (
        f"<div style='font-family:Segoe UI,Arial,sans-serif;max-width:560px;margin:auto;padding:24px;border:1px solid #e2e8f0;border-radius:14px;background:#ffffff;'>"
        f"<h2 style='color:#087f8c;margin-top:0;'>MediVoice AI &mdash; Official {escape(inv_role)} Invitation</h2>"
        f"<p>Hello <strong>{escape(greet)}</strong>,</p>"
        f"<p>Hospital Admin has invited you to complete your verified <strong>{escape(inv_role)}</strong> registration on MediVoice AI.</p>"
        f"<div style='background:#f8fafc;border:1px solid #cbd5e1;border-radius:10px;padding:14px;margin:16px 0;'>"
        f"{dept_html}"
        f"<p style='margin:4px 0;'><strong>Invited Email:</strong> {escape(inv_email)}</p>"
        f"<p style='margin:8px 0 0;'><strong>Invitation Code:</strong> <span style='display:inline-block;background:#0f172a;color:#ffffff;padding:4px 12px;border-radius:6px;font-size:16px;letter-spacing:1px;'>{escape(invite_code)}</span></p>"
        f"</div>"
        f"<p style='margin:18px 0;'><a href='{escape(invite_link)}' style='display:inline-block;background:#087f8c;color:#ffffff;text-decoration:none;font-weight:700;padding:12px 22px;border-radius:8px;'>Complete {escape(inv_role)} Registration &rarr;</a></p>"
        f"<p style='font-size:12px;color:#64748b;'>Or open MediVoice AI &rarr; Register &rarr; <strong>Have Staff Invitation?</strong> and enter your email + code <strong>{escape(invite_code)}</strong>.</p>"
        f"<p style='font-size:12px;color:#94a3b8;margin-bottom:0;'>Single-use link &bull; Valid for 7 days &bull; Locked to {escape(inv_email)}</p>"
        f"</div>"
    )

    try:
        if not settings.EMAIL_HOST_PASSWORD:
            email_err = "Local EMAIL_HOST_PASSWORD is missing. Add your Gmail App Password in the local .env file."
        else:
            send_medivoice_email(
                f"MediVoice AI - Official {inv_role} Registration Invitation ({invite_code})",
                text_body,
                [inv_email],
                html_body=html_body,
            )
            email_sent = True
    except Exception as mail_exc:
        email_err = str(mail_exc)

    request.session["last_staff_invite"] = {
        "role": inv_role,
        "name": inv_name or inv_email,
        "email": inv_email,
        "code": invite_code,
        "link": invite_link,
        "internal_path": reverse("staff_register", args=[token]),
        "email_sent": email_sent,
        "email_err": email_err,
    }
    _log_audit(admin_user, "STAFF_INVITE_SENT", "PasswordResetToken", None, f"Issued {inv_role} invitation to {inv_email} (email_sent={email_sent})", request)
    return email_sent, email_err, invite_code


def _get_admin_user(request):
    uid = request.session.get("app_user_id")
    if uid:
        return User.objects.filter(user_id=uid).first()
    return User.objects.filter(role__role_name="Admin").first()


def _log_audit(user, action_type, entity_name, entity_id, description, request):
    try:
        ip = request.META.get("REMOTE_ADDR", "127.0.0.1")
        AuditLog.objects.create(
            user=user,
            action_type=action_type,
            entity_name=entity_name,
            entity_id=entity_id,
            description=description,
            ip_address=ip,
        )
    except Exception:
        pass


def admin_dashboard(request):
    ensure_core_lookups()
    uid = request.session.get("app_user_id")
    role = request.session.get("app_user_role")
    if not uid:
        return redirect("login")
    if role != "Admin":
        if role == "Receptionist":
            return redirect("receptionist_dashboard")
        if role == "Doctor":
            return redirect("doctor_dashboard")
        return redirect("home")

    admin_user = _get_admin_user(request)
    if not admin_user:
        request.session.flush()
        return redirect("login")
    active_tab = request.GET.get("tab", "overview")

    if request.method == "POST":
        action = request.POST.get("action", "")
        redirect_tab = request.POST.get("redirect_tab", active_tab)

        try:
            if action in ("update_appointment_status", "create_appointment"):
                _log_audit(admin_user, "PERMISSION_DENIED", "Appointment", None, f"Blocked restricted admin appointment action: {action}", request)
                messages.error(request, "Permission Denied: Admin has view-only access to appointments (Booking and Confirm/Cancel actions are disabled for Admin).")

            elif action == "add_patient":
                role_pat = Role.objects.get(role_name="Patient")
                full_name = (request.POST.get("full_name") or "").strip()
                email = (request.POST.get("email") or "").strip().lower()
                phone = (request.POST.get("phone") or "").strip()
                gender = (request.POST.get("gender") or "").strip() or None
                dob_str = (request.POST.get("date_of_birth") or "").strip() or None
                pwd = request.POST.get("password") or "Patient@2026"
                pw_err = validate_strong_password(pwd)
                if not full_name or not email:
                    messages.error(request, "Patient name and email are required.")
                    return redirect(f"{reverse('admin_dashboard')}?tab=patients")
                if not re.fullmatch(r"\d{10}", phone):
                    messages.error(request, "Patient phone number must be exactly 10 digits.")
                    return redirect(f"{reverse('admin_dashboard')}?tab=patients")
                if User.objects.filter(phone=phone).exists():
                    messages.error(request, f"Phone number {phone} is already registered on another account.")
                    return redirect(f"{reverse('admin_dashboard')}?tab=patients")
                if pw_err:
                    messages.error(request, pw_err)
                    return redirect(f"{reverse('admin_dashboard')}?tab=patients")

                user = User.objects.create(
                    role=role_pat,
                    full_name=full_name,
                    email=email,
                    phone=phone,
                    password_hash=make_password(pwd),
                    account_status="Active",
                    email_verified=True,
                )
                pat_code = f"PAT-{1000 + user.user_id}"
                pat = PatientProfile.objects.create(
                    user=user,
                    patient_code=pat_code,
                    gender=gender,
                    date_of_birth=dob_str,
                )
                _log_audit(admin_user, "CREATE", "PatientProfile", pat.patient_id, f"Admin added patient {full_name} ({pat_code})", request)
                messages.success(request, f"Patient {full_name} ({pat_code}) added and activated!")

            elif action == "add_doctor":
                role_doc = Role.objects.get(role_name="Doctor")
                dept = get_object_or_404(Department, department_id=request.POST.get("department_id"))
                full_name = request.POST.get("full_name", "").strip()
                email = request.POST.get("email", "").strip().lower()
                phone = request.POST.get("phone", "").strip()
                qualification = request.POST.get("qualification", "").strip() or "MBBS, MD"
                specialization = (request.POST.get("specialization") or dept.department_name).strip()
                experience = max(0, int(request.POST.get("experience_years") or 1))
                fee = max(Decimal("0"), Decimal(request.POST.get("consultation_fee") or "500"))
                pwd = request.POST.get("password") or "Doctor@2026"
                pw_err = validate_strong_password(pwd)

                if not re.fullmatch(r"\d{10}", phone):
                    messages.error(request, "Doctor phone number must be exactly 10 digits.")
                    return redirect(f"{reverse('admin_dashboard')}?tab=doctors")
                if User.objects.filter(phone=phone).exists():
                    messages.error(request, f"Phone number {phone} is already registered on another account.")
                    return redirect(f"{reverse('admin_dashboard')}?tab=doctors")
                if pw_err:
                    messages.error(request, pw_err)
                    return redirect(f"{reverse('admin_dashboard')}?tab=doctors")

                user = User.objects.create(
                    role=role_doc,
                    full_name=full_name,
                    email=email,
                    phone=phone,
                    password_hash=make_password(pwd),
                    account_status="Active",
                    email_verified=True,
                )
                doc_code = f"DOC-{100 + user.user_id}"
                doc = DoctorProfile.objects.create(
                    user=user,
                    department=dept,
                    doctor_code=doc_code,
                    qualification=qualification,
                    specialization=specialization,
                    experience_years=experience,
                    consultation_fee=fee,
                )
                DoctorAvailability.objects.create(
                    doctor=doc,
                    day_of_week="Monday",
                    start_time="09:30",
                    end_time="17:30",
                    slot_duration_minutes=20,
                    status="Available",
                )
                _log_audit(admin_user, "CREATE", "DoctorProfile", doc.doctor_id, f"Admin added doctor {full_name} ({doc_code})", request)
                messages.success(request, f"Doctor {full_name} ({doc_code}) added and activated! Ready to login.")

            elif action == "edit_doctor":
                doc = get_object_or_404(DoctorProfile, doctor_id=request.POST.get("doctor_id"))
                dept = get_object_or_404(Department, department_id=request.POST.get("department_id"))
                new_phone = request.POST.get("phone", doc.user.phone).strip()
                if not re.fullmatch(r"\d{10}", new_phone):
                    messages.error(request, "Doctor phone number must be exactly 10 digits.")
                    return redirect(f"{reverse('admin_dashboard')}?tab=doctors")
                if User.objects.filter(phone=new_phone).exclude(user_id=doc.user.user_id).exists():
                    messages.error(request, "This 10-digit phone number is already used by another account.")
                    return redirect(f"{reverse('admin_dashboard')}?tab=doctors")
                doc.user.full_name = request.POST.get("full_name", doc.user.full_name).strip()
                doc.user.phone = new_phone
                doc.user.account_status = request.POST.get("account_status", doc.user.account_status)
                doc.user.save()

                doc.department = dept
                doc.qualification = request.POST.get("qualification", doc.qualification).strip()
                doc.specialization = request.POST.get("specialization", doc.specialization).strip()
                doc.experience_years = int(request.POST.get("experience_years") or doc.experience_years)
                doc.consultation_fee = Decimal(request.POST.get("consultation_fee") or doc.consultation_fee or 500)
                doc.bio = request.POST.get("bio", doc.bio or "").strip()
                doc.save()
                _log_audit(admin_user, "UPDATE", "DoctorProfile", doc.doctor_id, f"Updated doctor {doc.user.full_name}", request)
                messages.success(request, f"Doctor {doc.user.full_name} updated.")

            elif action == "toggle_doctor_status":
                doc = get_object_or_404(DoctorProfile, doctor_id=request.POST.get("doctor_id"))
                doc.user.account_status = "Inactive" if doc.user.account_status == "Active" else "Active"
                doc.user.save()
                messages.success(request, f"{doc.user.full_name} is now {doc.user.account_status}.")

            elif action == "add_receptionist":
                role_rec = Role.objects.get(role_name="Receptionist")
                full_name = request.POST.get("full_name", "").strip()
                email = request.POST.get("email", "").strip().lower()
                phone = request.POST.get("phone", "").strip()
                designation = request.POST.get("designation", "Front Desk Coordinator").strip()
                joining_date = request.POST.get("joining_date") or str(date.today())
                pwd = request.POST.get("password") or "Staff@2026"
                pw_err = validate_strong_password(pwd)

                if not re.fullmatch(r"\d{10}", phone):
                    messages.error(request, "Receptionist phone number must be exactly 10 digits.")
                    return redirect(f"{reverse('admin_dashboard')}?tab=receptionists")
                if User.objects.filter(phone=phone).exists():
                    messages.error(request, f"Phone number {phone} is already registered on another account.")
                    return redirect(f"{reverse('admin_dashboard')}?tab=receptionists")
                if pw_err:
                    messages.error(request, pw_err)
                    return redirect(f"{reverse('admin_dashboard')}?tab=receptionists")

                user = User.objects.create(
                    role=role_rec,
                    full_name=full_name,
                    email=email,
                    phone=phone,
                    password_hash=make_password(pwd),
                    account_status="Active",
                    email_verified=True,
                )
                emp_code = f"REC-{200 + user.user_id}"
                rec = ReceptionistProfile.objects.create(
                    user=user,
                    employee_code=emp_code,
                    joining_date=joining_date,
                    designation=designation,
                )
                _log_audit(admin_user, "CREATE", "ReceptionistProfile", rec.receptionist_id, f"Admin added receptionist {full_name} ({emp_code})", request)
                messages.success(request, f"Receptionist {full_name} ({emp_code}) added and activated! Ready to login.")

            elif action == "verify_staff_otp":
                staff_user = get_object_or_404(User, user_id=request.POST.get("staff_user_id"))
                entered_otp = (request.POST.get("otp") or "").strip()
                ok, msg, _ = verify_otp(staff_user, "staff_verify", entered_otp, request=request)
                if ok:
                    staff_user.email_verified = True
                    staff_user.account_status = "Active"
                    staff_user.save(update_fields=["email_verified", "account_status", "updated_at"])
                    _log_audit(admin_user, "STAFF_OTP_VERIFIED", "User", staff_user.user_id, f"Verified staff OTP for {staff_user.email}", request)
                    messages.success(request, f"{staff_user.full_name} ({staff_user.email}) is now verified and Active!")
                else:
                    messages.error(request, msg)

            elif action == "resend_staff_otp":
                staff_user = get_object_or_404(User, user_id=request.POST.get("staff_user_id"))
                sent, remaining, mail_err = issue_otp(
                    staff_user, "staff_verify", recipient_email=staff_user.email, enforce_cooldown=True, request=request
                )
                if sent:
                    messages.success(request, f"New staff OTP sent to {staff_user.email}.")
                else:
                    messages.error(request, mail_err or f"Please wait {remaining}s before resending OTP to {staff_user.email}.")

            elif action == "edit_receptionist":
                rec = get_object_or_404(ReceptionistProfile, receptionist_id=request.POST.get("receptionist_id"))
                new_phone = request.POST.get("phone", rec.user.phone).strip()
                if not re.fullmatch(r"\d{10}", new_phone):
                    messages.error(request, "Receptionist phone number must be exactly 10 digits.")
                    return redirect(f"{reverse('admin_dashboard')}?tab=receptionists")
                if User.objects.filter(phone=new_phone).exclude(user_id=rec.user.user_id).exists():
                    messages.error(request, "This 10-digit phone number is already used by another account.")
                    return redirect(f"{reverse('admin_dashboard')}?tab=receptionists")
                rec.user.full_name = request.POST.get("full_name", rec.user.full_name).strip()
                rec.user.phone = new_phone
                rec.user.account_status = request.POST.get("account_status", rec.user.account_status)
                rec.user.save()
                rec.designation = request.POST.get("designation", rec.designation).strip()
                if request.POST.get("joining_date"):
                    rec.joining_date = request.POST.get("joining_date")
                rec.save()
                messages.success(request, f"Receptionist {rec.user.full_name} updated.")

            elif action == "toggle_receptionist_status":
                rec = get_object_or_404(ReceptionistProfile, receptionist_id=request.POST.get("receptionist_id"))
                rec.user.account_status = "Inactive" if rec.user.account_status == "Active" else "Active"
                rec.user.save()
                messages.success(request, f"{rec.user.full_name} marked {rec.user.account_status}.")

            elif action == "add_department":
                dept = Department.objects.create(
                    department_name=request.POST.get("department_name", "").strip(),
                    location=request.POST.get("location", "").strip(),
                    contact_number=request.POST.get("contact_number", "").strip(),
                    description=request.POST.get("description", "").strip(),
                    status=request.POST.get("status", "Active"),
                )
                _log_audit(admin_user, "CREATE", "Department", dept.department_id, f"Created department {dept.department_name}", request)
                messages.success(request, f"Department '{dept.department_name}' created.")

            elif action == "edit_department":
                dept = get_object_or_404(Department, department_id=request.POST.get("department_id"))
                dept.department_name = request.POST.get("department_name", dept.department_name).strip()
                dept.location = request.POST.get("location", "").strip()
                dept.contact_number = request.POST.get("contact_number", "").strip()
                dept.description = request.POST.get("description", "").strip()
                dept.status = request.POST.get("status", dept.status)
                dept.save()
                messages.success(request, f"Department '{dept.department_name}' updated.")

            elif action == "toggle_department_status":
                dept = get_object_or_404(Department, department_id=request.POST.get("department_id"))
                dept.status = "Inactive" if dept.status == "Active" else "Active"
                dept.save()
                messages.success(request, f"Department '{dept.department_name}' is now {dept.status}.")

            elif action == "add_faq":
                HospitalFAQ.objects.create(
                    question=request.POST.get("question", "").strip(),
                    answer=request.POST.get("answer", "").strip(),
                    category=request.POST.get("category", "General").strip(),
                    keywords=request.POST.get("keywords", "").strip(),
                    status="Active",
                    created_by=admin_user,
                )
                messages.success(request, "New AI Knowledge Base FAQ added.")

            elif action == "toggle_faq_status":
                faq = get_object_or_404(HospitalFAQ, faq_id=request.POST.get("faq_id"))
                faq.status = "Inactive" if faq.status == "Active" else "Active"
                faq.save()
                messages.success(request, f"FAQ #{faq.faq_id} is now {faq.status}.")

            elif action == "mark_notification_read":
                notif = get_object_or_404(Notification, notification_id=request.POST.get("notification_id"))
                notif.is_read = True
                notif.read_at = timezone.now()
                notif.save()
                messages.success(request, "Notification marked as read.")

            elif action == "mark_all_notifications_read":
                Notification.objects.filter(is_read=False).update(is_read=True, read_at=timezone.now())
                messages.success(request, "All notifications marked as read.")

            elif action == "send_notification":
                target_user_id = request.POST.get("user_id")
                title = request.POST.get("title", "").strip()
                msg_text = request.POST.get("message", "").strip()
                channel = request.POST.get("channel", "InApp")
                ntype = request.POST.get("notification_type", "System Announcement")
                if target_user_id == "all":
                    for u in User.objects.filter(account_status="Active"):
                        Notification.objects.create(
                            user=u,
                            notification_type=ntype,
                            title=title,
                            message=msg_text,
                            channel=channel,
                            delivery_status="Sent",
                            sent_at=timezone.now(),
                        )
                    messages.success(request, "Broadcast notification sent to all active users.")
                else:
                    u = get_object_or_404(User, user_id=target_user_id)
                    Notification.objects.create(
                        user=u,
                        notification_type=ntype,
                        title=title,
                        message=msg_text,
                        channel=channel,
                        delivery_status="Sent",
                        sent_at=timezone.now(),
                    )
                    messages.success(request, f"Notification sent to {u.full_name}.")

            elif action == "update_hospital_settings":
                setting = HospitalSetting.objects.first()
                if not setting:
                    setting = HospitalSetting(hospital_name="MediVoice AI Hospital")
                setting.hospital_name = request.POST.get("hospital_name", setting.hospital_name).strip()
                setting.hospital_address = request.POST.get("hospital_address", "").strip()
                setting.contact_number = request.POST.get("contact_number", "").strip()
                setting.contact_email = request.POST.get("contact_email", "").strip()
                setting.working_days = request.POST.get("working_days", "").strip()
                setting.emergency_contact = request.POST.get("emergency_contact", "").strip()
                setting.website_url = request.POST.get("website_url", "").strip()
                if request.POST.get("opening_time"):
                    setting.opening_time = request.POST.get("opening_time")
                if request.POST.get("closing_time"):
                    setting.closing_time = request.POST.get("closing_time")
                setting.updated_by = admin_user
                setting.save()
                _log_audit(admin_user, "UPDATE", "HospitalSetting", setting.setting_id, "Updated hospital configuration settings", request)
                messages.success(request, "Hospital settings updated successfully.")

            elif action == "generate_staff_invite":
                inv_role = request.POST.get("invite_role", "Doctor")
                inv_name = (request.POST.get("invite_name") or "").strip()
                inv_email = (request.POST.get("invite_email") or "").strip().lower()
                inv_dept = request.POST.get("department_id")
                if inv_role not in ("Doctor", "Receptionist") or not inv_email or "@" not in inv_email:
                    messages.error(request, "Please enter a valid staff email address.")
                else:
                    dept_id_int = int(inv_dept) if (inv_role == "Doctor" and inv_dept) else 0
                    email_sent, email_err, invite_code = _send_and_record_staff_invite(
                        request, admin_user, inv_role, inv_email, inv_name=inv_name, dept_id_int=dept_id_int
                    )
                    if email_sent:
                        messages.success(request, f"{inv_role} invitation email & code ({invite_code}) sent to {inv_email}!")
                    else:
                        messages.warning(request, f"{inv_role} invitation generated for {inv_email} (Code: {invite_code}), but email failed ({email_err}).")

            elif action == "resend_staff_invite":
                tok = get_object_or_404(PasswordResetToken, reset_id=request.POST.get("invite_id"), purpose__startswith="inv:")
                parts = tok.purpose.split(":", 2)
                inv_role = parts[1] if len(parts) >= 2 else "Doctor"
                dept_id_int = int(parts[2]) if len(parts) >= 3 and parts[2].isdigit() else 0
                email_sent, email_err, invite_code = _send_and_record_staff_invite(
                    request, admin_user, inv_role, tok.target_email, dept_id_int=dept_id_int
                )
                if email_sent:
                    messages.success(request, f"Fresh {inv_role} invitation email & code ({invite_code}) resent to {tok.target_email}!")
                else:
                    messages.warning(request, f"Resend generated new code {invite_code}, but email failed ({email_err}).")

            elif action == "revoke_staff_invite":
                tok = get_object_or_404(PasswordResetToken, reset_id=request.POST.get("invite_id"), purpose__startswith="inv:")
                tok.is_used = True
                tok.save(update_fields=["is_used"])
                messages.info(request, f"Invitation for {tok.target_email} revoked.")

            elif action == "approve_staff":
                staff_user = get_object_or_404(User, user_id=request.POST.get("staff_user_id"))
                staff_user.account_status = "Active"
                staff_user.email_verified = True
                staff_user.save(update_fields=["account_status", "email_verified", "updated_at"])
                Notification.objects.create(
                    user=staff_user,
                    notification_type="Account Approved",
                    title="Staff Account Approved by Hospital Admin",
                    message="Your verified account has been approved by Hospital Admin. You can now log in.",
                    channel="InApp",
                    delivery_status="Sent",
                    sent_at=timezone.now(),
                )
                _log_audit(admin_user, "STAFF_APPROVED", "User", staff_user.user_id, f"Approved {staff_user.role.role_name} {staff_user.full_name} ({staff_user.email})", request)
                messages.success(request, f"{staff_user.full_name} ({staff_user.role.role_name}) approved and activated!")

            elif action == "reject_staff":
                staff_user = get_object_or_404(User, user_id=request.POST.get("staff_user_id"))
                staff_user.account_status = "Blocked"
                staff_user.save(update_fields=["account_status", "updated_at"])
                _log_audit(admin_user, "STAFF_REJECTED", "User", staff_user.user_id, f"Rejected/blocked unverified {staff_user.role.role_name} {staff_user.full_name} ({staff_user.email})", request)
                messages.warning(request, f"{staff_user.full_name} rejected and blocked from accessing staff portal.")

            elif action == "update_admin_profile":
                if admin_user:
                    new_name = (request.POST.get("full_name") or admin_user.full_name).strip()
                    new_phone = (request.POST.get("phone") or admin_user.phone).strip()
                    if not re.fullmatch(r"\d{10}", new_phone):
                        messages.error(request, "Phone number must be exactly 10 digits (numbers 0-9 only).")
                    else:
                        admin_user.full_name = new_name
                        admin_user.phone = new_phone
                        admin_user.save()
                        request.session["app_user_name"] = admin_user.full_name
                        _log_audit(admin_user, "PROFILE_UPDATED", "User", admin_user.user_id, "Admin updated personal profile details", request)
                        messages.success(request, "Admin profile updated successfully.")

            elif action in ("approve_leave", "reject_leave"):
                lv = get_object_or_404(DoctorLeave.objects.select_related("doctor__user"), leave_id=request.POST.get("leave_id"))
                lv.status = "Approved" if action == "approve_leave" else "Rejected"
                lv.save(update_fields=["status", "updated_at"])
                Notification.objects.create(
                    user=lv.doctor.user,
                    notification_type="Leave Status Updated",
                    title=f"Leave {lv.status}: {lv.start_date} to {lv.end_date}",
                    message=f"Hospital Admin {lv.status.lower()} your leave request ({lv.start_date} to {lv.end_date}).",
                    channel="InApp",
                    delivery_status="Sent",
                    sent_at=timezone.now(),
                )
                for rec_u in User.objects.filter(role__role_name="Receptionist", account_status="Active"):
                    Notification.objects.create(
                        user=rec_u,
                        notification_type="Doctor Leave Updated",
                        title=f"Doctor Leave {lv.status}: {lv.doctor.user.full_name}",
                        message=f"{lv.doctor.user.full_name} leave ({lv.start_date} to {lv.end_date}) is {lv.status}.",
                        channel="InApp",
                        delivery_status="Sent",
                        sent_at=timezone.now(),
                    )
                messages.success(request, f"Leave request for {lv.doctor.user.full_name} marked {lv.status}.")

            elif action == "change_admin_password":
                cur_pwd = request.POST.get("current_password") or ""
                new_pwd = request.POST.get("new_password") or ""
                conf_pwd = request.POST.get("confirm_password") or ""
                pw_err = validate_strong_password(new_pwd)
                if not check_password(cur_pwd, admin_user.password_hash):
                    messages.error(request, "Current password is incorrect.")
                elif pw_err:
                    messages.error(request, pw_err)
                elif new_pwd != conf_pwd:
                    messages.error(request, "New passwords do not match.")
                else:
                    admin_user.password_hash = make_password(new_pwd)
                    admin_user.save(update_fields=["password_hash", "updated_at"])
                    _log_audit(admin_user, "PASSWORD_CHANGED", "User", admin_user.user_id, "Admin updated account password", request)
                    try:
                        if admin_user.email and getattr(settings, "EMAIL_HOST_PASSWORD", ""):
                            send_medivoice_email(
                                "MediVoice AI — Admin Password Updated",
                                f"Hello {admin_user.full_name},\n\nYour MediVoice AI Admin password was changed successfully.",
                                [admin_user.email],
                            )
                    except Exception:
                        pass
                    messages.success(request, "Admin password changed successfully and confirmation email sent!")

        except Exception as exc:
            messages.error(request, f"Action failed: {exc}")

        return redirect(f"{reverse('admin_dashboard')}?tab={redirect_tab}")

    # Query Datasets
    appointments = (
        Appointment.objects.select_related("patient__user", "doctor__user", "department")
        .order_by("-appointment_date", "-appointment_time", "-created_at")
    )
    patients = (
        PatientProfile.objects.select_related("user")
        .annotate(total_visits=Count("visits"), total_appts=Count("appointments"))
        .order_by("-created_at")
    )
    doctors = (
        DoctorProfile.objects.select_related("user", "department")
        .annotate(total_appts=Count("appointments"))
        .order_by("doctor_code")
    )
    receptionists = ReceptionistProfile.objects.select_related("user").order_by("employee_code")
    departments = (
        Department.objects.annotate(
            doctor_count=Count("doctors", distinct=True),
            appt_count=Count("appointments", distinct=True),
        )
        .order_by("department_name")
    )
    prescriptions = (
        PatientVisit.objects.select_related("patient__user", "doctor__user", "doctor__department", "appointment")
        .order_by("-visit_date")
    )
    health_reports = (
        HealthReport.objects.select_related("patient__user", "report_type", "uploaded_by", "visit")
        .order_by("-report_date", "-uploaded_at")
    )
    assistant_sessions = (
        AssistantSession.objects.select_related("user")
        .prefetch_related("messages__intent")
        .order_by("-started_at")
    )
    faqs = HospitalFAQ.objects.order_by("-created_at")
    notifications = Notification.objects.select_related("user", "appointment").order_by("-created_at")
    hospital_setting = HospitalSetting.objects.first()
    audit_logs = AuditLog.objects.select_related("user").order_by("-created_at")[:15]
    all_users = User.objects.filter(account_status="Active").order_by("full_name")

    # KPIs
    today = date.today()
    total_appointments = appointments.count()
    pending_appointments = appointments.filter(status="Pending").count()
    confirmed_appointments = appointments.filter(status="Confirmed").count()
    completed_appointments = appointments.filter(status="Completed").count()
    cancelled_appointments = appointments.filter(status__in=["Cancelled", "Rejected"]).count()
    today_appointments = appointments.filter(appointment_date=today).count()
    voice_appointments = appointments.filter(request_source="Voice").count()
    confirmation_rate = round(((confirmed_appointments + completed_appointments) / total_appointments) * 100, 1) if total_appointments else 0
    cancellation_rate = round((cancelled_appointments / total_appointments) * 100, 1) if total_appointments else 0
    voice_share = round((voice_appointments / total_appointments) * 100, 1) if total_appointments else 0

    # Doctor-wise Schedule Data
    doctor_schedules = []
    for doc in doctors.prefetch_related("availabilities", "appointments__patient__user"):
        avails = list(doc.availabilities.all())
        doc_appts = list(doc.appointments.select_related("patient__user").order_by("appointment_date", "appointment_time"))
        today_doc_appts = [a for a in doc_appts if a.appointment_date == today]
        doctor_schedules.append({
            "doctor": doc,
            "availabilities": avails,
            "appointments": doc_appts,
            "today_count": len(today_doc_appts),
            "pending_count": sum(1 for a in doc_appts if a.status == "Pending"),
            "confirmed_count": sum(1 for a in doc_appts if a.status == "Confirmed"),
        })

    # Appointment Details Map (View-Only Modal)
    appointment_details_map = {}
    for a in appointments.prefetch_related("status_history"):
        appointment_details_map[str(a.appointment_id)] = {
            "code": a.appointment_code,
            "patient": a.patient.user.full_name,
            "patient_code": a.patient.patient_code,
            "patient_phone": a.patient.user.phone,
            "doctor": a.doctor.user.full_name,
            "department": a.department.department_name,
            "date": a.appointment_date.strftime("%d %b %Y") if a.appointment_date else "-",
            "time": a.appointment_time.strftime("%I:%M %p") if a.appointment_time else "-",
            "type": a.appointment_type,
            "source": a.request_source,
            "status": a.status,
            "reason": a.reason_for_visit or "General Consultation",
            "history": [
                {
                    "old": h.old_status or "-",
                    "new": h.new_status,
                    "reason": h.change_reason or "-",
                    "at": h.changed_at.strftime("%d %b %Y, %I:%M %p"),
                }
                for h in a.status_history.all().order_by("-changed_at")
            ],
        }
    total_patients = patients.count()
    total_doctors = doctors.count()
    active_doctors = doctors.filter(user__account_status="Active").count()
    total_receptionists = receptionists.count()
    total_departments = departments.count()
    total_ai_sessions = assistant_sessions.count()
    total_ai_messages = AssistantMessage.objects.count()
    unread_notifications = notifications.filter(is_read=False).count()
    avg_confidence_val = AssistantMessage.objects.filter(confidence_score__isnull=False).aggregate(avg=Avg("confidence_score"))["avg"]
    avg_confidence = round(float(avg_confidence_val) * 100, 1) if avg_confidence_val else 0.0

    # Charts Data
    # 1. Weekly Appointments Trend (Last 7 days)
    week_labels = []
    week_counts = []
    week_voice = []
    for i in range(6, -1, -1):
        d = today - timedelta(days=i)
        week_labels.append(d.strftime("%a %d"))
        day_qs = appointments.filter(appointment_date=d)
        # Add real DB counts; baseline ensures visual clarity on empty historical days
        cnt = day_qs.count()
        vcnt = day_qs.filter(request_source="Voice").count()
        week_counts.append(cnt)
        week_voice.append(vcnt)

    # 2. Department Distribution
    dept_labels = [d.department_name for d in departments]
    dept_appts = [d.appt_count for d in departments]
    dept_docs = [d.doctor_count for d in departments]

    # 3. Appointment Status Breakdown
    status_order = ["Confirmed", "Pending", "Completed", "Reschedule Requested", "Cancelled", "Rejected"]
    status_labels = []
    status_counts = []
    for st in status_order:
        c = appointments.filter(status=st).count()
        if c > 0:
            status_labels.append(st)
            status_counts.append(c)

    # 4. Request Sources (Voice vs Text vs Receptionist)
    source_labels = ["Voice AI", "Text AI", "Receptionist"]
    source_counts = [
        appointments.filter(request_source="Voice").count(),
        appointments.filter(request_source="Text").count(),
        appointments.filter(request_source="Receptionist").count(),
    ]

    # 5. AI Intents Breakdown
    intents = IntentCategory.objects.annotate(msg_count=Count("messages")).order_by("-msg_count")
    intent_labels = [it.intent_name.replace("_", " ").title() for it in intents]
    intent_counts = [it.msg_count for it in intents]

    # 6. Doctor Workload
    doc_labels = [d.user.full_name for d in doctors]
    doc_counts = [d.total_appts for d in doctors]

    charts_data = {
        "weekly": {
            "labels": week_labels,
            "total": week_counts,
            "voice": week_voice,
        },
        "departments": {
            "labels": dept_labels,
            "appointments": dept_appts,
            "doctors": dept_docs,
        },
        "status": {
            "labels": status_labels,
            "counts": status_counts,
        },
        "sources": {
            "labels": source_labels,
            "counts": source_counts,
        },
        "intents": {
            "labels": intent_labels,
            "counts": intent_counts,
        },
        "doctors": {
            "labels": doc_labels,
            "counts": doc_counts,
        },
        "monthly": {
            "labels": [(today - timedelta(days=30 * i)).strftime("%b") for i in range(5, -1, -1)],
            "appointments": [
                appointments.filter(
                    appointment_date__year=(today - timedelta(days=30 * i)).year,
                    appointment_date__month=(today - timedelta(days=30 * i)).month,
                ).count()
                for i in range(5, -1, -1)
            ],
            "completed": [
                appointments.filter(
                    status="Completed",
                    appointment_date__year=(today - timedelta(days=30 * i)).year,
                    appointment_date__month=(today - timedelta(days=30 * i)).month,
                ).count()
                for i in range(5, -1, -1)
            ],
            "ai_queries": [
                AssistantMessage.objects.filter(
                    created_at__year=(today - timedelta(days=30 * i)).year,
                    created_at__month=(today - timedelta(days=30 * i)).month,
                ).count()
                for i in range(5, -1, -1)
            ],
        },
    }

    # Build Patient History JSON map for instant detail modal
    patient_details_map = {}
    for pat in patients:
        pat_appts = [
            {
                "code": a.appointment_code,
                "doctor": a.doctor.user.full_name,
                "department": a.department.department_name,
                "date": a.appointment_date.strftime("%d %b %Y") if a.appointment_date else "-",
                "time": a.appointment_time.strftime("%I:%M %p") if a.appointment_time else "-",
                "status": a.status,
                "source": a.request_source,
            }
            for a in pat.appointments.select_related("doctor__user", "department").order_by("-appointment_date")
        ]
        pat_visits = [
            {
                "date": v.visit_date.strftime("%d %b %Y"),
                "doctor": v.doctor.user.full_name,
                "complaint": v.chief_complaint or "-",
                "diagnosis": v.diagnosis_notes or "-",
                "treatment": v.treatment_notes or "-",
            }
            for v in pat.visits.select_related("doctor__user").order_by("-visit_date")
        ]
        patient_details_map[str(pat.patient_id)] = {
            "code": pat.patient_code,
            "name": pat.user.full_name,
            "email": pat.user.email,
            "phone": pat.user.phone,
            "gender": pat.gender or "Not Specified",
            "blood_group": pat.blood_group or "N/A",
            "dob": pat.date_of_birth.strftime("%d %b %Y") if pat.date_of_birth else "N/A",
            "address": pat.address or "Not Provided",
            "emergency_name": pat.emergency_contact_name or "-",
            "emergency_phone": pat.emergency_contact_phone or "-",
            "appointments": pat_appts,
            "visits": pat_visits,
        }

    # AI Session Transcripts map
    session_transcripts_map = {}
    for sess in assistant_sessions:
        session_transcripts_map[str(sess.session_id)] = {
            "code": sess.session_code,
            "user": sess.user.full_name,
            "channel": sess.channel,
            "status": sess.session_status,
            "started": sess.started_at.strftime("%d %b %Y, %I:%M %p"),
            "messages": [
                {
                    "sender": m.sender_type,
                    "text": m.message_text,
                    "intent": m.intent.intent_name if m.intent else "general",
                    "confidence": f"{round(float(m.confidence_score) * 100, 1)}%" if m.confidence_score else "-",
                }
                for m in sess.messages.all().order_by("created_at")
            ],
        }

    pending_staff = (
        User.objects.select_related("role", "doctor_profile__department", "receptionist_profile")
        .filter(role__role_name__in=["Doctor", "Receptionist"], email_verified=True, account_status="Inactive")
        .order_by("-created_at")
    )

    last_staff_invite = request.session.pop("last_staff_invite", None)
    pending_invites = (
        PasswordResetToken.objects.filter(
            user__isnull=True, purpose__startswith="inv:", is_used=False, expires_at__gt=timezone.now()
        )
        .order_by("-created_at")
    )
    doctor_invites = [inv for inv in pending_invites if inv.purpose.startswith("inv:Doctor")]
    receptionist_invites = [inv for inv in pending_invites if inv.purpose.startswith("inv:Receptionist")]
    doctor_leaves = DoctorLeave.objects.select_related("doctor__user", "doctor__department").order_by("-created_at")[:20]
    admin_sessions = UserSession.objects.filter(user=admin_user).order_by("-login_at")[:5]

    context = {
        "admin_user": admin_user,
        "doctor_leaves": doctor_leaves,
        "last_staff_invite": last_staff_invite,
        "pending_invites": pending_invites,
        "doctor_invites": doctor_invites,
        "receptionist_invites": receptionist_invites,
        "admin_sessions": admin_sessions,
        "pending_staff": pending_staff,
        "pending_staff_count": pending_staff.count(),
        "active_tab": active_tab,
        "appointments": appointments,
        "patients": patients,
        "doctors": doctors,
        "receptionists": receptionists,
        "departments": departments,
        "prescriptions": prescriptions,
        "health_reports": health_reports,
        "assistant_sessions": assistant_sessions,
        "faqs": faqs,
        "notifications": notifications,
        "hospital_setting": hospital_setting,
        "audit_logs": audit_logs,
        "all_users": all_users,
        "today_date": today,
        "doctor_schedules": doctor_schedules,
        "kpis": {
            "total_appointments": total_appointments,
            "pending_appointments": pending_appointments,
            "confirmed_appointments": confirmed_appointments,
            "completed_appointments": completed_appointments,
            "cancelled_appointments": cancelled_appointments,
            "today_appointments": today_appointments,
            "confirmation_rate": confirmation_rate,
            "cancellation_rate": cancellation_rate,
            "voice_share": voice_share,
            "total_patients": total_patients,
            "total_doctors": total_doctors,
            "active_doctors": active_doctors,
            "total_receptionists": total_receptionists,
            "total_departments": total_departments,
            "total_ai_sessions": total_ai_sessions,
            "total_ai_messages": total_ai_messages,
            "unread_notifications": unread_notifications,
            "avg_confidence": avg_confidence,
            "total_prescriptions": prescriptions.count(),
            "total_reports": health_reports.count(),
        },
        "charts_json": json.dumps(charts_data),
        "patient_details_json": json.dumps(patient_details_map),
        "session_transcripts_json": json.dumps(session_transcripts_map),
        "appointment_details_json": json.dumps(appointment_details_map),
    }
    return render(request, "dashboard.html", context)
