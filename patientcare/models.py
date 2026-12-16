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


# TABLE 12: health_report_types
class HealthReportType(models.Model):
    STATUS_CHOICES = [
        ("Active", "Active"),
        ("Inactive", "Inactive"),
    ]

    report_type_id = models.AutoField(primary_key=True)
    type_name = models.CharField(max_length=100, unique=True)
    description = models.CharField(max_length=255, null=True, blank=True)
    status = models.CharField(
        max_length=8,
        choices=STATUS_CHOICES,
        default="Active"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "health_report_types"

    def __str__(self):
        return self.type_name


# TABLE 13: health_reports
class HealthReport(models.Model):
    VISIBILITY_CHOICES = [
        ("Active", "Active"),
        ("Archived", "Archived"),
    ]

    report_id = models.AutoField(primary_key=True)

    patient = models.ForeignKey(
        "accounts.PatientProfile",
        on_delete=models.PROTECT,
        db_column="patient_id",
        related_name="health_reports"
    )

    visit = models.ForeignKey(
        PatientVisit,
        on_delete=models.SET_NULL,
        db_column="visit_id",
        null=True,
        blank=True,
        related_name="health_reports"
    )

    report_type = models.ForeignKey(
        HealthReportType,
        on_delete=models.PROTECT,
        db_column="report_type_id",
        related_name="reports"
    )

    uploaded_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.PROTECT,
        db_column="uploaded_by",
        related_name="uploaded_reports"
    )

    report_title = models.CharField(max_length=150)
    file_name = models.CharField(max_length=255)
    file_path = models.CharField(max_length=500)
    file_type = models.CharField(max_length=50)
    file_size_bytes = models.BigIntegerField()
    report_date = models.DateField(null=True, blank=True)
    description = models.TextField(null=True, blank=True)
    visibility_status = models.CharField(
        max_length=8,
        choices=VISIBILITY_CHOICES,
        default="Active"
    )
    uploaded_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "health_reports"

    _FILE_MARKER = "\n__MV_FILE__:"

    @property
    def clean_description(self):
        raw = self.description or ""
        if self._FILE_MARKER in raw:
            return raw.split(self._FILE_MARKER, 1)[0].strip()
        return raw

    def embedded_file_tuple(self):
        import base64
        raw = self.description or ""
        if self._FILE_MARKER not in raw:
            return None, None
        payload = raw.split(self._FILE_MARKER, 1)[1].strip()
        if ":" not in payload:
            return None, None
        mime, b64_data = payload.split(":", 1)
        try:
            return mime.strip() or "application/octet-stream", base64.b64decode(b64_data.encode("ascii"))
        except Exception:
            return None, None

    def __str__(self):
        return self.report_title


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
