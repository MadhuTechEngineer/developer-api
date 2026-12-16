import uuid
import secrets
from cryptography.fernet import Fernet
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from urllib.parse import urlsplit

class ParseJob(models.Model):
    class Mode(models.TextChoices):
        AUTO = "auto", "Auto"
        RULES = "rules", "Rules"
        ZONES = "zones", "Zones"

    class OutputFormat(models.TextChoices):
        JSON = "JSON", "JSON"
        MARKDOWN = "MARKDOWN", "Markdown"

    class Status(models.TextChoices):
        PENDING = "PENDING", "Pending"
        PROCESSING = "PROCESSING", "Processing"
        COMPLETED = "COMPLETED", "Completed"
        FAILED = "FAILED", "Failed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    api_key = models.ForeignKey('accounts.APIKey', on_delete=models.PROTECT, null=True, blank=True)
    idempotency_key = models.UUIDField()
    file_name = models.CharField(max_length=255)
    file_path = models.CharField(max_length=255)
    page_count = models.PositiveIntegerField(null=True, blank=True)
    mode = models.CharField(max_length=10, choices=Mode.choices, default='auto')
    output_format = models.CharField(max_length=10, choices=OutputFormat.choices, default=OutputFormat.JSON)
    parse_config = models.JSONField(default=dict)
    credits_reserved = models.PositiveIntegerField(default=0)
    credits_charged = models.PositiveIntegerField(default=0)
    status = models.CharField( max_length=20, choices=Status.choices, default=Status.PENDING)
    extracted_data = models.JSONField(default=dict, null=True, blank=True)
    error_message = models.TextField(blank=True, default="")
    celery_task_id = models.CharField(max_length=255, blank=True, default="", db_index=True)
    retry_count = models.PositiveSmallIntegerField(default=0)
    locked_until = models.DateTimeField(null=True, blank=True)  # Worker lease expiration to detect stuck jobs
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    failed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "idempotency_key"],
                name="unique_user_idempotency_key",
            ),
        ]

    def __str__(self):
        return f"{self.file_name} - {self.status}"


class WebhookEndpoint(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    url = models.URLField()
    encrypted_signing_secret = models.CharField(max_length=255)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def clean(self):
        parsed_url = urlsplit(self.url)
        if (
            parsed_url.scheme != "https"
            or not parsed_url.hostname
            or parsed_url.username
            or parsed_url.password
        ):
            raise ValidationError({"url": "Webhook URLs must use HTTPS and cannot include credentials."})

    @staticmethod
    def _get_cipher() -> Fernet:
        return Fernet(settings.WEBHOOK_ENCRYPTION_KEY.encode())

    def set_signing_secret(self, raw_secret: str) -> None:
        self.encrypted_signing_secret = self._get_cipher().encrypt(raw_secret.encode()).decode()

    def get_signing_secret(self) -> str:
        return self._get_cipher().decrypt(self.encrypted_signing_secret.encode()).decode()

    @classmethod
    def create_with_secret(cls, user, url: str):
        """Generates a raw whsec_ secret, encrypts it at rest, and returns (instance, raw_secret_once)."""
        raw_secret = f"whsec_{secrets.token_hex(24)}"
        endpoint = cls(user=user, url=url)
        endpoint.set_signing_secret(raw_secret)
        endpoint.full_clean()
        endpoint.save()
        return endpoint, raw_secret

    def __str__(self):
        return f"{self.user.username} - {self.url}"


class WebhookDelivery(models.Model):
    endpoint = models.ForeignKey(WebhookEndpoint, on_delete=models.CASCADE, related_name="deliveries")
    job = models.ForeignKey(ParseJob, on_delete=models.CASCADE, related_name="webhook_deliveries")
    attempt_count = models.PositiveSmallIntegerField(default=1)
    response_status_code = models.SmallIntegerField(null=True, blank=True)
    success = models.BooleanField(default=False)
    error_details = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    next_attempt_at = models.DateTimeField(null=True, blank=True, db_index=True)
    delivered_at = models.DateTimeField(null=True, blank=True)
    locked_until = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["endpoint", "job", "attempt_count"],
                name="unique_webhook_delivery_attempt",
            ),
        ]

    def __str__(self):
        return f"WebhookDelivery for ParseJob {self.job.id} (Attempt {self.attempt_count})"
