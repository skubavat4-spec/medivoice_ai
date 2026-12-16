from django.db import models


# TABLE 6: departments
class Department(models.Model):
    STATUS_CHOICES = [
        ("Active", "Active"),
        ("Inactive", "Inactive"),
    ]

    department_id = models.AutoField(primary_key=True)
    department_name = models.CharField(max_length=100, unique=True)
    description = models.TextField(null=True, blank=True)
    location = models.CharField(max_length=100, null=True, blank=True)
    contact_number = models.CharField(max_length=15, null=True, blank=True)
    status = models.CharField(
        max_length=8,
        choices=STATUS_CHOICES,
        default="Active"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "departments"

    def __str__(self):
        return self.department_name


# TABLE 7: doctor_availability
class DoctorAvailability(models.Model):
    DAY_OF_WEEK_CHOICES = [
        ("Monday", "Monday"),
        ("Tuesday", "Tuesday"),
        ("Wednesday", "Wednesday"),
        ("Thursday", "Thursday"),
        ("Friday", "Friday"),
        ("Saturday", "Saturday"),
        ("Sunday", "Sunday"),
    ]

    STATUS_CHOICES = [
        ("Available", "Available"),
        ("Unavailable", "Unavailable"),
    ]

    availability_id = models.AutoField(primary_key=True)

    doctor = models.ForeignKey(
        "accounts.DoctorProfile",
        on_delete=models.CASCADE,
        db_column="doctor_id",
        related_name="availabilities"
    )

    day_of_week = models.CharField(
        max_length=10,
        choices=DAY_OF_WEEK_CHOICES
    )

    start_time = models.TimeField()
    end_time = models.TimeField()
    slot_duration_minutes = models.SmallIntegerField()
    break_start_time = models.TimeField(null=True, blank=True)
    break_end_time = models.TimeField(null=True, blank=True)

    status = models.CharField(
        max_length=12,
        choices=STATUS_CHOICES,
        default="Available"
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "doctor_availability"

    def __str__(self):
        return f"{self.doctor.doctor_code} - {self.day_of_week} ({self.start_time}-{self.end_time})"


# TABLE 8: doctor_leaves
class DoctorLeave(models.Model):
    STATUS_CHOICES = [
        ("Pending", "Pending"),
        ("Approved", "Approved"),
        ("Rejected", "Rejected"),
    ]

    leave_id = models.AutoField(primary_key=True)

    doctor = models.ForeignKey(
        "accounts.DoctorProfile",
        on_delete=models.CASCADE,
        db_column="doctor_id",
        related_name="leaves"
    )

    start_date = models.DateField()
    end_date = models.DateField()
    leave_reason = models.CharField(max_length=255, null=True, blank=True)

    status = models.CharField(
        max_length=10,
        choices=STATUS_CHOICES,
        default="Pending"
    )

    created_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.PROTECT,
        db_column="created_by",
        related_name="created_doctor_leaves"
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "doctor_leaves"

    def __str__(self):
        return f"Leave {self.leave_id} - Doctor {self.doctor_id} ({self.status})"


# TABLE 15: hospital_faqs
class HospitalFAQ(models.Model):
    STATUS_CHOICES = [
        ("Active", "Active"),
        ("Inactive", "Inactive"),
    ]

    faq_id = models.AutoField(primary_key=True)
    question = models.CharField(max_length=500)
    answer = models.TextField()
    category = models.CharField(max_length=100, null=True, blank=True)
    keywords = models.CharField(max_length=500, null=True, blank=True)

    status = models.CharField(
        max_length=8,
        choices=STATUS_CHOICES,
        default="Active"
    )

    created_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.SET_NULL,
        db_column="created_by",
        null=True,
        blank=True,
        related_name="created_faqs"
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "hospital_faqs"

    def __str__(self):
        return self.question


# TABLE 16: hospital_settings
class HospitalSetting(models.Model):
    setting_id = models.AutoField(primary_key=True)
    hospital_name = models.CharField(max_length=150)
    hospital_address = models.TextField(null=True, blank=True)
    contact_number = models.CharField(max_length=15, null=True, blank=True)
    contact_email = models.CharField(max_length=150, null=True, blank=True)
    opening_time = models.TimeField(null=True, blank=True)
    closing_time = models.TimeField(null=True, blank=True)
    working_days = models.CharField(max_length=150, null=True, blank=True)
    emergency_contact = models.CharField(max_length=15, null=True, blank=True)
    website_url = models.CharField(max_length=255, null=True, blank=True)
    logo_path = models.CharField(max_length=255, null=True, blank=True)
    staff_access_code = models.CharField(max_length=50, default="MEDIVOICE-STAFF-2026")

    updated_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.SET_NULL,
        db_column="updated_by",
        null=True,
        blank=True,
        related_name="updated_hospital_settings"
    )

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "hospital_settings"

    def __str__(self):
        return self.hospital_name
