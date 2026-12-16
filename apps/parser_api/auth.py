import hashlib
import time

from django.conf import settings
from django.utils import timezone
from ninja.security import HttpBearer
from redis import Redis

from apps.accounts.models import APIKey


_redis_client = None


class APIKeyAuth(HttpBearer):
    def authenticate(self, request, token):
        if not token.startswith("sk_live_"):
            return None

        key_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        key = (
            APIKey.objects.select_related("user")
            .filter(prefix=token[:16], key_hash=key_hash, is_active=True)
            .first()
        )
        if key is None:
            return None
        if key.expires_at is not None and key.expires_at <= timezone.now():
            return None
        if not key.user.is_active:
            return None

        APIKey.objects.filter(pk=key.pk).update(last_used_at=timezone.now())
        return key


def rate_limit_exceeded(api_key):
    global _redis_client
    if _redis_client is None:
        _redis_client = Redis.from_url(settings.REDIS_URL, decode_responses=True)

    now = int(time.time())
    window = now // 60
    redis_key = f"api-rate:{api_key.pk}:{window}"
    count = _redis_client.eval(
        "local count = redis.call('INCR', KEYS[1]); "
        "if count == 1 then redis.call('EXPIRE', KEYS[1], 120); end; "
        "return count",
        1,
        redis_key,
    )
    retry_after = 60 - (now % 60)
    return count > api_key.rate_limit_per_minute, retry_after
