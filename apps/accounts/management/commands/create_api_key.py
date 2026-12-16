from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from apps.accounts.models import APIKey


class Command(BaseCommand):
    help = "Create an API key and print its secret once."

    def add_arguments(self, parser):
        parser.add_argument("username")
        parser.add_argument("--name", required=True)
        parser.add_argument("--rate-limit", type=int, default=60)

    def handle(self, *args, **options):
        if options["rate_limit"] < 1:
            raise CommandError("--rate-limit must be at least 1")
        user_model = get_user_model()
        try:
            user = user_model.objects.get(username=options["username"])
        except user_model.DoesNotExist as exc:
            raise CommandError("No user exists with that username") from exc

        key, raw_key = APIKey.create_key(
            user=user,
            name=options["name"],
            rate_limit_per_minute=options["rate_limit"],
        )
        self.stdout.write(self.style.SUCCESS(f"Created API key {key.id}. Copy this secret now:"))
        self.stdout.write(raw_key)
