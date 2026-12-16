import secrets

from django.contrib import admin
from django.contrib import messages

from .models import ParseJob, WebhookEndpoint, WebhookDelivery

admin.site.register(ParseJob)


@admin.register(WebhookEndpoint)
class WebhookEndpointAdmin(admin.ModelAdmin):
    list_display = ("user", "url", "is_active", "created_at")
    list_filter = ("is_active",)
    search_fields = ("url", "user__username", "user__email")
    readonly_fields = ("id", "encrypted_signing_secret", "created_at")

    def save_model(self, request, obj, form, change):
        raw_secret = None
        if not change:
            raw_secret = f"whsec_{secrets.token_hex(24)}"
            obj.set_signing_secret(raw_secret)
        super().save_model(request, obj, form, change)
        if raw_secret:
            self.message_user(
                request,
                f"Copy this webhook signing secret now; it will not be shown again: {raw_secret}",
                level=messages.WARNING,
            )


admin.site.register(WebhookDelivery)
