from django.contrib.auth.hashers import make_password

from accounts.models import Role, User
from assistant.models import IntentCategory
from hospital.models import Department
from patientcare.models import HealthReportType

ADMIN_DEFAULT_EMAIL = "admin@medivoice.ai"
ADMIN_DEFAULT_PASSWORD = "MediVoice@2026"
DOCTOR_INVITE_CODE = "MV-DOC-2026"
RECEPTIONIST_INVITE_CODE = "MV-REC-2026"


def ensure_core_lookups():
    """Ensure core lookup rows and the single system Admin account exist."""
    roles = [
        ("Admin", "Hospital system administrator"),
        ("Doctor", "Medical specialist and consulting physician"),
        ("Receptionist", "Front-desk appointment coordinator"),
        ("Patient", "Registered hospital patient"),
    ]
    for rname, rdesc in roles:
        Role.objects.get_or_create(role_name=rname, defaults={"description": rdesc})

    # Ensure the single system Admin account always exists (Admin does not self-register)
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
                "email_verified": True,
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
