import uuid
from django.db import models

class ParseJob(models.Model):
    MODE_CHOICES = [
        ('auto', 'Auto'),
        ('rules', 'Rules'),
        ('zones', 'Zones'),
    ]
    OUTPUT_FORMAT_CHOICES = [
        ('JSON', 'JSON'),
        ('MARKDOWN', 'Markdown'),
    ]
    STATUS_CHOICES = [
        ('PENDING', 'Pending'),
        ('PROCESSING', 'Processing'),
        ('COMPLETED', 'Completed'),
        ('FAILED', 'Failed'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey('auth.User', on_delete=models.CASCADE)
    api_key = models.ForeignKey('accounts.ApiKey', on_delete=models.SET_NULL, null=True, blank=True)
    idempotency_key = models.UUIDField()
    file_name = models.CharField(max_length=255)
    file_path = models.CharField(max_length=255)
    page_count = models.PositiveIntegerField(null=True, blank=True)
    mode = models.CharField(choices=MODE_CHOICES, default='auto', max_length=10)
    output_format = models.CharField(choices=OUTPUT_FORMAT_CHOICES, default='JSON', max_length=10)
    parse_config = models.JSONField(default=dict)
    credits_reserved = models.PositiveIntegerField(default=0)
    credits_charged = models.PositiveIntegerField(default=0)
    status = models.CharField(choices=STATUS_CHOICES, default='PENDING', max_length=20)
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

class WebhookEndpoint(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey('auth.User', on_delete=models.CASCADE)
    url = models.URLField()
    signing_secret = models.CharField(max_length=255)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

class WebhookDelivery(models.Model):
    end_point = models.ForeignKey(WebhookEndpoint, on_delete=models.CASCADE)
    job = models.ForeignKey(ParseJob, on_delete=models.CASCADE)
    attempt_count = models.SmallIntegerField(default=0)
    response_status_code = models.SmallIntegerField(null=True, blank=True)
    success = models.BooleanField(default=False)
    error_details = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
