from django.db import models

# TABLE 1: roles
class Role(models.Model):
    role_id = models.AutoField(primary_key=True)
    role_name = models.CharField(max_length=30, unique=True)
    description = models.CharField(
        max_length=255,
        null=True,
        blank=True
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "roles"

    def __str__(self):
        return self.role_name


# TABLE 2: users
class User(models.Model):
    ACCOUNT_STATUS_CHOICES = [
        ("Active", "Active"),
        ("Inactive", "Inactive"),
        ("Blocked", "Blocked"),
    ]

    user_id = models.AutoField(primary_key=True)

    role = models.ForeignKey(
        Role,
        on_delete=models.PROTECT,
        db_column="role_id",
        related_name="users"
    )

    full_name = models.CharField(max_length=100)
    email = models.CharField(max_length=150, db_index=True)
    phone = models.CharField(max_length=15, unique=True)
    password_hash = models.CharField(max_length=255)

    profile_image = models.CharField(
        max_length=255,
        null=True,
        blank=True
    )

    account_status = models.CharField(
        max_length=10,
        choices=ACCOUNT_STATUS_CHOICES,
        default="Active"
    )

    email_verified = models.BooleanField(default=False)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "users"

    def __str__(self):
        return self.full_name


# TABLE 3: patient_profiles
class PatientProfile(models.Model):

    patient_id = models.AutoField(primary_key=True)

    user = models.OneToOneField(
        User,
        on_delete=models.CASCADE,
        db_column="user_id",
        related_name="patient_profile"
    )

    patient_code = models.CharField(
        max_length=20,
        unique=True
    )

    date_of_birth = models.DateField(
        null=True,
        blank=True
    )

    gender = models.CharField(
        max_length=30,
        null=True,
        blank=True
    )

    blood_group = models.CharField(
        max_length=5,
        null=True,
        blank=True
    )

    address = models.TextField(
        null=True,
        blank=True
    )

    emergency_contact_name = models.CharField(
        max_length=100,
        null=True,
        blank=True
    )

    emergency_contact_phone = models.CharField(
        max_length=15,
        null=True,
        blank=True
    )

    created_at = models.DateTimeField(auto_now_add=True)

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "patient_profiles"

    def __str__(self):
        return self.patient_code



# TABLE 4: doctor_profiles
class DoctorProfile(models.Model):

    doctor_id = models.AutoField(primary_key=True)

    user = models.OneToOneField(
        User,
        on_delete=models.CASCADE,
        db_column="user_id",
        related_name="doctor_profile"
    )

    department = models.ForeignKey(
        "hospital.Department",
        on_delete=models.PROTECT,
        db_column="department_id",
        related_name="doctors"
    )

    doctor_code = models.CharField(
        max_length=20,
        unique=True
    )

    qualification = models.CharField(max_length=150)

    specialization = models.CharField(max_length=100)

    experience_years = models.SmallIntegerField()

    consultation_fee = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True
    )

    bio = models.TextField(
        null=True,
        blank=True
    )

    created_at = models.DateTimeField(auto_now_add=True)

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "doctor_profiles"

    def __str__(self):
        return self.doctor_code


# TABLE 5: receptionist_profiles
class ReceptionistProfile(models.Model):

    receptionist_id = models.AutoField(primary_key=True)

    user = models.OneToOneField(
        User,
        on_delete=models.CASCADE,
        db_column="user_id",
        related_name="receptionist_profile"
    )

    employee_code = models.CharField(
        max_length=20,
        unique=True
    )

    joining_date = models.DateField(
        null=True,
        blank=True
    )

    designation = models.CharField(
        max_length=100,
        null=True,
        blank=True
    )

    created_at = models.DateTimeField(auto_now_add=True)

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "receptionist_profiles"

    def __str__(self):
        return self.employee_code

