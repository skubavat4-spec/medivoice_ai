import threading

from django.contrib.auth.hashers import make_password
from django.core.management import call_command
from django.db import OperationalError, ProgrammingError, connection

from accounts.models import Role, User
from assistant.models import IntentCategory
from hospital.models import Department, HospitalSetting
from patientcare.models import HealthReportType

ADMIN_DEFAULT_EMAIL = "pythonproject620@gmail.com"
ADMIN_DEFAULT_PASSWORD = "MediVoice@2026"
_LOOKUPS_BOOTSTRAPPED = False
_MIGRATE_LOCK = threading.Lock()


def _ensure_migrations_applied():
    """Auto-run pending Django migrations on fresh cloud Postgres databases once."""
    with _MIGRATE_LOCK:
        try:
            existing_tables = set(connection.introspection.table_names())
            if {"roles", "users", "hospital_settings"}.issubset(existing_tables):
                # Still ensure accounts 0004 (shared email) ran cleanly
                with connection.cursor() as cur:
                    cur.execute("SELECT 1 FROM django_migrations WHERE app='accounts' AND name='0004_alter_user_email'")
                    if cur.fetchone():
                        return
        except Exception:
            pass
        call_command("migrate", interactive=False, verbosity=0)


def ensure_core_lookups(force=False):
    """Ensure migrations, core lookup rows, and the single system Admin account exist (cached per worker)."""
    global _LOOKUPS_BOOTSTRAPPED
    if _LOOKUPS_BOOTSTRAPPED and not force:
        return
    try:
        ready = (
            not force
            and Role.objects.count() >= 4
            and HospitalSetting.objects.exists()
            and User.objects.filter(role__role_name="Admin").exists()
        )
        if ready:
            _LOOKUPS_BOOTSTRAPPED = True
            return
    except (OperationalError, ProgrammingError):
        pass

    _ensure_migrations_applied()
    roles = [
        ("Admin", "Hospital system administrator"),
        ("Doctor", "Medical specialist and consulting physician"),
        ("Receptionist", "Front-desk appointment coordinator"),
        ("Patient", "Registered hospital patient"),
    ]
    for rname, rdesc in roles:
        Role.objects.get_or_create(role_name=rname, defaults={"description": rdesc})

    # Ensure the single system Admin account exists (requires Initial Admin OTP verification on first login)
    admin_role = Role.objects.get(role_name="Admin")
    if not User.objects.filter(role=admin_role).exists():
        User.objects.get_or_create(
            email=ADMIN_DEFAULT_EMAIL,
            defaults={
                "role": admin_role,
                "full_name": "Hospital Admin",
                "phone": "9876500000",
                "password_hash": make_password(ADMIN_DEFAULT_PASSWORD),
                "account_status": "Active",
                "email_verified": False,
            },
        )

    departments = [
        ("Cardiology", "Heart care, ECG, echocardiography & cardiac clinic."),
        ("Neurology", "Brain, spine & nervous system care."),
        ("Orthopedics", "Bone, joint replacement & sports injury care."),
        ("Pediatrics", "Child, infant & adolescent healthcare."),
        ("Dermatology", "Clinical skin care & allergy management."),
        ("General Medicine", "Primary care & internal medicine."),
    ]
    for dname, ddesc in departments:
        Department.objects.get_or_create(
            department_name=dname,
            defaults={"description": ddesc, "status": "Active"},
        )

    report_types = [
        ("Blood Test", "Complete Blood Count, Lipid & Metabolic Panels"),
        ("Urine Test", "Routine Urine Examination & Culture Reports"),
        ("X-Ray Imaging", "Digital Radiography Reports"),
        ("ECG / Cardiac", "Electrocardiogram & Echo Reports"),
        ("MRI / CT Scan", "High-resolution Imaging Scans"),
        ("Other Lab Test", "Other Pathology, Thyroid, Sugar & Clinical Lab Tests"),
    ]
    for tname, tdesc in report_types:
        HealthReportType.objects.get_or_create(
            type_name=tname,
            defaults={"description": tdesc, "status": "Active"},
        )

    intents = [
        ("book_appointment", "Requesting an appointment booking"),
        ("doctor_timings", "Checking specialist availability"),
        ("fetch_report", "Checking lab reports or prescriptions"),
        ("hospital_faq", "General hospital inquiries"),
        ("general_health", "General health symptoms and wellness guidance"),
    ]
    for iname, idesc in intents:
        IntentCategory.objects.get_or_create(
            intent_name=iname,
            defaults={"description": idesc, "status": "Active"},
        )

    if not HospitalSetting.objects.exists():
        HospitalSetting.objects.create(
            hospital_name="MediVoice AI Hospital",
            working_days="Mon - Sat",
        )

    _LOOKUPS_BOOTSTRAPPED = True
