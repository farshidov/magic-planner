import base64
import binascii
from urllib.parse import urlparse

from rest_framework import serializers


ALLOWED_PUSH_HOSTS = (
    "fcm.googleapis.com",
    "push.services.mozilla.com",
    "updates.push.services.mozilla.com",
    "push.apple.com",
    "notify.windows.com",
)


def _valid_push_endpoint(value: str) -> bool:
    parsed = urlparse(value)
    host = (parsed.hostname or "").rstrip(".").lower()
    allowed = any(host == suffix or host.endswith("." + suffix) for suffix in ALLOWED_PUSH_HOSTS)
    return (
        parsed.scheme == "https"
        and allowed
        and parsed.username is None
        and parsed.password is None
        and parsed.port in (None, 443)
        and bool(parsed.path)
    )


def _valid_key(value: str, *, lengths: set[int]) -> bool:
    try:
        padded = value + "=" * (-len(value) % 4)
        decoded = base64.b64decode(padded.encode(), altchars=b"-_", validate=True)
        return len(decoded) in lengths
    except (ValueError, TypeError, binascii.Error):
        return False


class PushSubscriptionSerializer(serializers.Serializer):
    device_id = serializers.UUIDField()
    endpoint = serializers.URLField(max_length=2048)
    p256dh = serializers.CharField(max_length=256, trim_whitespace=True)
    auth = serializers.CharField(max_length=128, trim_whitespace=True)
    browser = serializers.CharField(max_length=64, required=False, allow_blank=True, default="")
    platform = serializers.CharField(max_length=64, required=False, allow_blank=True, default="")

    def validate_endpoint(self, value):
        if not _valid_push_endpoint(value):
            raise serializers.ValidationError("نشانی سرویس اعلان پشتیبانی نمی‌شود.")
        return value

    def validate_p256dh(self, value):
        if not _valid_key(value, lengths={65}):
            raise serializers.ValidationError("کلید اشتراک اعلان معتبر نیست.")
        return value

    def validate_auth(self, value):
        if not _valid_key(value, lengths=set(range(16, 65))):
            raise serializers.ValidationError("کلید اشتراک اعلان معتبر نیست.")
        return value
