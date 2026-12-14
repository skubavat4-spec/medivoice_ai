from django.db import models


# TABLE 23: password_reset_tokens
class PasswordResetToken(models.Model):
    reset_id = models.AutoField(primary_key=True)

    user = models.ForeignKey(
        "accounts.User",
        on_delete=models.CASCADE,
        db_column="user_id",
        related_name="password_reset_tokens",
        null=True,
        blank=True,
    )

    token_hash = models.CharField(max_length=255)
    purpose = models.CharField(max_length=30, default="forgot_password")
    target_email = models.CharField(max_length=150, null=True, blank=True)
    attempt_count = models.SmallIntegerField(default=0)
    is_blocked = models.BooleanField(default=False)
    last_sent_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField()
    is_used = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "password_reset_tokens"

    def __str__(self):
        return f"OTP/Reset {self.reset_id} ({self.purpose})"


# TABLE 24: user_sessions
class UserSession(models.Model):
    SESSION_STATUS_CHOICES = [
        ("Active", "Active"),
        ("Expired", "Expired"),
        ("Logged Out", "Logged Out"),
    ]

    session_id = models.AutoField(primary_key=True)

    user = models.ForeignKey(
        "accounts.User",
        on_delete=models.CASCADE,
        db_column="user_id",
        related_name="user_sessions"
    )

    session_token_hash = models.CharField(max_length=255)
    ip_address = models.CharField(max_length=45, null=True, blank=True)
    user_agent = models.CharField(max_length=500, null=True, blank=True)
    login_at = models.DateTimeField()
    last_activity_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    logout_at = models.DateTimeField(null=True, blank=True)

    session_status = models.CharField(
        max_length=10,
        choices=SESSION_STATUS_CHOICES,
        default="Active"
    )

    class Meta:
        db_table = "user_sessions"

    def __str__(self):
        return f"Session {self.session_id} - {self.user.email}"


# TABLE 25: audit_logs
class AuditLog(models.Model):
    audit_id = models.BigAutoField(primary_key=True)

    user = models.ForeignKey(
        "accounts.User",
        on_delete=models.SET_NULL,
        db_column="user_id",
        null=True,
        blank=True,
        related_name="audit_logs"
    )

    action_type = models.CharField(max_length=50)
    entity_name = models.CharField(max_length=100)
    entity_id = models.IntegerField(null=True, blank=True)
    description = models.TextField(null=True, blank=True)
    old_values = models.JSONField(null=True, blank=True)
    new_values = models.JSONField(null=True, blank=True)
    ip_address = models.CharField(max_length=45, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "audit_logs"

    def __str__(self):
        return f"{self.action_type} on {self.entity_name} ({self.audit_id})"
