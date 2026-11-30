from django.db import models


# TABLE 17: assistant_sessions
class AssistantSession(models.Model):
    CHANNEL_CHOICES = [
        ("Text", "Text"),
        ("Voice", "Voice"),
    ]

    STATUS_CHOICES = [
        ("Active", "Active"),
        ("Completed", "Completed"),
        ("Closed", "Closed"),
    ]

    session_id = models.AutoField(primary_key=True)
    session_code = models.CharField(max_length=50, unique=True)

    user = models.ForeignKey(
        "accounts.User",
        on_delete=models.CASCADE,
        db_column="user_id",
        related_name="assistant_sessions"
    )

    channel = models.CharField(max_length=5, choices=CHANNEL_CHOICES)

    session_status = models.CharField(
        max_length=9,
        choices=STATUS_CHOICES,
        default="Active"
    )

    started_at = models.DateTimeField(auto_now_add=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    last_activity_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "assistant_sessions"

    def __str__(self):
        return self.session_code


# TABLE 19: intent_categories
class IntentCategory(models.Model):
    STATUS_CHOICES = [
        ("Active", "Active"),
        ("Inactive", "Inactive"),
    ]

    intent_id = models.AutoField(primary_key=True)
    intent_name = models.CharField(max_length=100, unique=True)
    description = models.CharField(max_length=255, null=True, blank=True)
    status = models.CharField(
        max_length=8,
        choices=STATUS_CHOICES,
        default="Active"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "intent_categories"

    def __str__(self):
        return self.intent_name


# TABLE 18: assistant_messages
class AssistantMessage(models.Model):
    SENDER_TYPE_CHOICES = [
        ("User", "User"),
        ("Assistant", "Assistant"),
        ("System", "System"),
    ]

    message_id = models.AutoField(primary_key=True)

    session = models.ForeignKey(
        AssistantSession,
        on_delete=models.CASCADE,
        db_column="session_id",
        related_name="messages"
    )

    sender_type = models.CharField(max_length=10, choices=SENDER_TYPE_CHOICES)
    message_text = models.TextField()

    intent = models.ForeignKey(
        IntentCategory,
        on_delete=models.SET_NULL,
        db_column="intent_id",
        null=True,
        blank=True,
        related_name="messages"
    )

    confidence_score = models.DecimalField(
        max_digits=5,
        decimal_places=4,
        null=True,
        blank=True
    )

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "assistant_messages"

    def __str__(self):
        return f"Message {self.message_id} ({self.sender_type})"


# TABLE 20: intent_examples
class IntentExample(models.Model):
    example_id = models.AutoField(primary_key=True)

    intent = models.ForeignKey(
        IntentCategory,
        on_delete=models.CASCADE,
        db_column="intent_id",
        related_name="examples"
    )

    example_text = models.TextField()
    language_code = models.CharField(max_length=10)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "intent_examples"

    def __str__(self):
        return self.example_text[:50]
