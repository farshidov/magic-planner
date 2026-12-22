import base64
import hmac

from django.conf import settings


def vapid_configuration_ready() -> bool:
    """Require matching URL-safe raw P-256 keys and a routable VAPID subject."""
    if not (
        settings.WEB_PUSH_VAPID_PUBLIC_KEY
        and settings.WEB_PUSH_VAPID_PRIVATE_KEY
        and settings.WEB_PUSH_VAPID_SUBJECT.startswith(("mailto:", "https://"))
    ):
        return False
    try:
        from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
        from py_vapid import Vapid02

        private = Vapid02.from_string(settings.WEB_PUSH_VAPID_PRIVATE_KEY)
        derived = private.public_key.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
        encoded = base64.urlsafe_b64encode(derived).decode("ascii").rstrip("=")
        return hmac.compare_digest(encoded, settings.WEB_PUSH_VAPID_PUBLIC_KEY.rstrip("="))
    except Exception:
        return False

