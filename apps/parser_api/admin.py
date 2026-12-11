from django.contrib import admin
from .models import ParseJob, WebhookEndpoint, WebhookDelivery

admin.site.register(ParseJob)
admin.site.register(WebhookEndpoint)
admin.site.register(WebhookDelivery)
