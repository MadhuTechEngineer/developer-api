import hashlib
import secrets

from django.contrib import admin
from django.contrib import messages

from .models import APIKey


@admin.register(APIKey)
class APIKeyAdmin(admin.ModelAdmin):
    list_display = ("name", "user", "prefix", "is_active", "expires_at", "created_at")
    list_filter = ("is_active",)
    search_fields = ("name", "prefix", "user__username", "user__email")
    readonly_fields = ("id", "prefix", "key_hash", "created_at", "last_used_at")

    def save_model(self, request, obj, form, change):
        raw_key = None
        if not change:
            raw_key = f"sk_live_{secrets.token_urlsafe(32)}"
            obj.prefix = raw_key[:16]
            obj.key_hash = hashlib.sha256(raw_key.encode("utf-8")).hexdigest()
        super().save_model(request, obj, form, change)
        if raw_key:
            self.message_user(
                request,
                f"Copy this API key now; it will not be shown again: {raw_key}",
                level=messages.WARNING,
            )
