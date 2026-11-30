from django.db import models


# TABLE 21: notifications
class Notification(models.Model):
    CHANNEL_CHOICES = [
        ("Email", "Email"),
        ("InApp", "InApp"),
        ("SMS", "SMS"),
    ]

    DELIVERY_STATUS_CHOICES = [
        ("Pending", "Pending"),
        ("Sent", "Sent"),
        ("Failed", "Failed"),
    ]

    notification_id = models.AutoField(primary_key=True)

    user = models.ForeignKey(
        "accounts.User",
        on_delete=models.CASCADE,
        db_column="user_id",
        related_name="notifications"
    )

    appointment = models.ForeignKey(
        "appointments.Appointment",
        on_delete=models.SET_NULL,
        db_column="appointment_id",
        null=True,
        blank=True,
        related_name="notifications"
    )

    notification_type = models.CharField(max_length=50)
    title = models.CharField(max_length=150)
    message = models.TextField()
    channel = models.CharField(max_length=6, choices=CHANNEL_CHOICES)
    is_read = models.BooleanField(default=False)
    scheduled_at = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)

    delivery_status = models.CharField(
        max_length=8,
        choices=DELIVERY_STATUS_CHOICES,
        default="Pending"
    )

    error_message = models.CharField(max_length=255, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "notifications"

    def __str__(self):
        return self.title


# TABLE 22: feedback
class Feedback(models.Model):
    feedback_id = models.AutoField(primary_key=True)

    patient = models.ForeignKey(
        "accounts.PatientProfile",
        on_delete=models.CASCADE,
        db_column="patient_id",
        related_name="feedbacks"
    )

    appointment = models.ForeignKey(
        "appointments.Appointment",
        on_delete=models.SET_NULL,
        db_column="appointment_id",
        null=True,
        blank=True,
        related_name="feedbacks"
    )

    rating = models.SmallIntegerField()
    feedback_message = models.TextField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "feedback"

    def __str__(self):
        return f"Feedback {self.feedback_id} - Rating {self.rating}"
