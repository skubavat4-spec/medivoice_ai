from django.db import models


# TABLE 11: patient_visits
class PatientVisit(models.Model):
    VISIT_STATUS_CHOICES = [
        ("In-Progress", "In-Progress"),
        ("Completed", "Completed"),
    ]

    visit_id = models.AutoField(primary_key=True)

    appointment = models.ForeignKey(
        "appointments.Appointment",
        on_delete=models.PROTECT,
        db_column="appointment_id",
        related_name="visits"
    )

    patient = models.ForeignKey(
        "accounts.PatientProfile",
        on_delete=models.PROTECT,
        db_column="patient_id",
        related_name="visits"
    )

    doctor = models.ForeignKey(
        "accounts.DoctorProfile",
        on_delete=models.PROTECT,
        db_column="doctor_id",
        related_name="visits"
    )

    visit_date = models.DateTimeField()
    chief_complaint = models.TextField(null=True, blank=True)
    clinical_notes = models.TextField(null=True, blank=True)
    observations = models.TextField(null=True, blank=True)
    diagnosis_notes = models.TextField(null=True, blank=True)
    treatment_notes = models.TextField(null=True, blank=True)

    visit_status = models.CharField(
        max_length=12,
        choices=VISIT_STATUS_CHOICES,
        default="In-Progress"
    )

    completed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "patient_visits"

    def __str__(self):
        return f"Visit {self.visit_id} - {self.patient.patient_code}"


# TABLE 12: prescriptions
class Prescription(models.Model):
    MEAL_CHOICES = [
        ("Before Food", "Before Food"),
        ("After Food", "After Food"),
        ("Anytime", "Anytime"),
    ]

    prescription_id = models.AutoField(primary_key=True)
    visit = models.ForeignKey(
        PatientVisit,
        on_delete=models.CASCADE,
        db_column="visit_id",
        related_name="prescriptions"
    )
    patient = models.ForeignKey(
        "accounts.PatientProfile",
        on_delete=models.PROTECT,
        db_column="patient_id",
        related_name="prescriptions"
    )
    doctor = models.ForeignKey(
        "accounts.DoctorProfile",
        on_delete=models.PROTECT,
        db_column="doctor_id",
        related_name="prescriptions"
    )
    medicine_name = models.CharField(max_length=150)
    dosage = models.CharField(max_length=100)
    frequency = models.CharField(max_length=100)
    duration_days = models.IntegerField(default=5)
    meal_instruction = models.CharField(max_length=20, choices=MEAL_CHOICES, default="After Food")
    special_instructions = models.TextField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "prescriptions"

    def __str__(self):
        return f"{self.medicine_name} ({self.dosage})"


# TABLE 13: patient_vitals
class PatientVital(models.Model):
    vital_id = models.AutoField(primary_key=True)
    visit = models.ForeignKey(
        PatientVisit,
        on_delete=models.CASCADE,
        db_column="visit_id",
        related_name="vitals"
    )
    patient = models.ForeignKey(
        "accounts.PatientProfile",
        on_delete=models.PROTECT,
        db_column="patient_id",
        related_name="vitals"
    )
    doctor = models.ForeignKey(
        "accounts.DoctorProfile",
        on_delete=models.PROTECT,
        db_column="doctor_id",
        related_name="vitals"
    )
    blood_pressure = models.CharField(max_length=20, null=True, blank=True)
    temperature_f = models.DecimalField(max_digits=5, decimal_places=1, null=True, blank=True)
    pulse_bpm = models.IntegerField(null=True, blank=True)
    spo2_percent = models.IntegerField(null=True, blank=True)
    weight_kg = models.DecimalField(max_digits=5, decimal_places=1, null=True, blank=True)
    recorded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "patient_vitals"

    def __str__(self):
        return f"Vitals {self.vital_id} - {self.patient.patient_code}"


# TABLE 14: follow_ups
class FollowUp(models.Model):
    STATUS_CHOICES = [
        ("Upcoming", "Upcoming"),
        ("Due", "Due"),
        ("Completed", "Completed"),
        ("Missed", "Missed"),
        ("Cancelled", "Cancelled"),
    ]

    followup_id = models.AutoField(primary_key=True)

    patient = models.ForeignKey(
        "accounts.PatientProfile",
        on_delete=models.PROTECT,
        db_column="patient_id",
        related_name="follow_ups"
    )

    doctor = models.ForeignKey(
        "accounts.DoctorProfile",
        on_delete=models.PROTECT,
        db_column="doctor_id",
        related_name="follow_ups"
    )

    visit = models.ForeignKey(
        PatientVisit,
        on_delete=models.PROTECT,
        db_column="visit_id",
        related_name="follow_ups"
    )

    followup_date = models.DateField()
    followup_time = models.TimeField(null=True, blank=True)
    instructions = models.TextField(null=True, blank=True)
    status = models.CharField(
        max_length=9,
        choices=STATUS_CHOICES,
        default="Upcoming"
    )
    completed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "follow_ups"

    def __str__(self):
        return f"FollowUp {self.followup_id} - {self.patient.patient_code}"
