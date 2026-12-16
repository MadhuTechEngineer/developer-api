from cryptography.fernet import Fernet
from django.conf import settings
from django.db import migrations


def encrypt_existing_secrets(apps, schema_editor):
    endpoint_model = apps.get_model("parser_api", "WebhookEndpoint")
    cipher = Fernet(settings.WEBHOOK_ENCRYPTION_KEY.encode())
    endpoint_model.objects.filter(encrypted_signing_secret="").update(is_active=False)
    for endpoint in endpoint_model.objects.exclude(encrypted_signing_secret="").iterator():
        endpoint_model.objects.filter(pk=endpoint.pk).update(
            encrypted_signing_secret=cipher.encrypt(
                endpoint.encrypted_signing_secret.encode()
            ).decode()
        )


def decrypt_existing_secrets(apps, schema_editor):
    endpoint_model = apps.get_model("parser_api", "WebhookEndpoint")
    cipher = Fernet(settings.WEBHOOK_ENCRYPTION_KEY.encode())
    for endpoint in endpoint_model.objects.exclude(encrypted_signing_secret="").iterator():
        endpoint_model.objects.filter(pk=endpoint.pk).update(
            encrypted_signing_secret=cipher.decrypt(
                endpoint.encrypted_signing_secret.encode()
            ).decode()
        )


class Migration(migrations.Migration):
    dependencies = [
        ("parser_api", "0008_rename_signing_secret_webhookendpoint_encrypted_signing_secret"),
    ]

    operations = [
        migrations.RunPython(encrypt_existing_secrets, decrypt_existing_secrets),
    ]
