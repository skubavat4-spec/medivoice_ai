from accounts.models import Role
from assistant.models import IntentCategory
from hospital.models import Department
from patientcare.models import HealthReportType


def ensure_core_lookups():
    """Ensure only structural lookup records exist (no dummy users or clinical data)."""
    roles = [
        ("Admin", "Hospital system administrator"),
        ("Doctor", "Medical specialist and consulting physician"),
        ("Receptionist", "Front-desk appointment coordinator"),
        ("Patient", "Registered hospital patient"),
    ]
    for rname, rdesc in roles:
        Role.objects.get_or_create(role_name=rname, defaults={"description": rdesc})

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
