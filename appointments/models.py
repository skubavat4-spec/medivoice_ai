from django.db import models


# TABLE 9: appointments
class Appointment(models.Model):
    APPOINTMENT_TYPE_CHOICES = [
        ("In-Person", "In-Person"),
        ("Online", "Online"),
    ]

    REQUEST_SOURCE_CHOICES = [
        ("Voice", "Voice"),
        ("Text", "Text"),
        ("Receptionist", "Receptionist"),
    ]

    STATUS_CHOICES = [
        ("Pending", "Pending"),
        ("Confirmed", "Confirmed"),
        ("Rejected", "Rejected"),
        ("Cancellation Requested", "Cancellation Requested"),
        ("Cancelled", "Cancelled"),
        ("Reschedule Requested", "Reschedule Requested"),
        ("Completed", "Completed"),
        ("No-show", "No-show"),
    ]

    appointment_id = models.AutoField(primary_key=True)
    appointment_code = models.CharField(max_length=25, unique=True)

    patient = models.ForeignKey(
        "accounts.PatientProfile",
        on_delete=models.PROTECT,
        db_column="patient_id",
        related_name="appointments"
    )

    doctor = models.ForeignKey(
        "accounts.DoctorProfile",
        on_delete=models.PROTECT,
        db_column="doctor_id",
        related_name="appointments"
    )

    department = models.ForeignKey(
        "hospital.Department",
        on_delete=models.PROTECT,
        db_column="department_id",
        related_name="appointments"
    )

    requested_date = models.DateField()
    requested_time = models.TimeField()

    appointment_date = models.DateField(null=True, blank=True)
    appointment_time = models.TimeField(null=True, blank=True)

    appointment_type = models.CharField(
        max_length=10,
        choices=APPOINTMENT_TYPE_CHOICES
    )

    reason_for_visit = models.TextField(null=True, blank=True)

    request_source = models.CharField(
        max_length=15,
        choices=REQUEST_SOURCE_CHOICES
    )

    status = models.CharField(
        max_length=25,
        choices=STATUS_CHOICES,
        default="Pending"
    )

    approved_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.SET_NULL,
        db_column="approved_by",
        null=True,
        blank=True,
        related_name="approved_appointments"
    )

    approved_at = models.DateTimeField(null=True, blank=True)
    rejection_reason = models.TextField(null=True, blank=True)
    cancellation_reason = models.TextField(null=True, blank=True)

    reschedule_requested_date = models.DateField(null=True, blank=True)
    reschedule_requested_time = models.TimeField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "appointments"

    def __str__(self):
        return self.appointment_code


# TABLE 10: appointment_status_history
class AppointmentStatusHistory(models.Model):
    history_id = models.AutoField(primary_key=True)

    appointment = models.ForeignKey(
        Appointment,
        on_delete=models.CASCADE,
        db_column="appointment_id",
        related_name="status_history"
    )

    old_status = models.CharField(max_length=40, null=True, blank=True)
    new_status = models.CharField(max_length=40)

    changed_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.SET_NULL,
        db_column="changed_by",
        null=True,
        blank=True,
        related_name="status_changes"
    )

    change_reason = models.TextField(null=True, blank=True)
    changed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "appointment_status_history"

    def __str__(self):
        return f"{self.appointment.appointment_code} - {self.new_status}"
