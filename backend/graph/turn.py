"""Short-lived TURN credentials for the live voice call (coturn ``use-auth-secret``).

Phones in Iran often cannot reach OpenAI's media IPs directly, but they can reach our host, and
our host can reach OpenAI. coturn on that host relays the WebRTC audio. The browser gets a
username/password pair that expires on its own (TURN REST API, draft-uberti-behave-turn-rest):

    username   = "<unix expiry>:<user id>"
    credential = base64(HMAC-SHA1(TURN_SECRET, username))

coturn recomputes the HMAC with the same secret and rejects the pair once the expiry has passed.
The secret never leaves the server.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import time

from django.conf import settings


def turn_configured() -> bool:
    return bool(
        getattr(settings, "TURN_ENABLED", False)
        and getattr(settings, "TURN_SECRET", "")
        and getattr(settings, "TURN_HOST", "")
    )


def turn_credential(secret: str, username: str) -> str:
    digest = hmac.new(secret.encode("utf-8"), username.encode("utf-8"), hashlib.sha1).digest()
    return base64.b64encode(digest).decode("ascii")


def turn_urls() -> list[str]:
    host = settings.TURN_HOST
    port = int(getattr(settings, "TURN_PORT", 3478) or 3478)
    urls = [f"turn:{host}:{port}?transport=udp", f"turn:{host}:{port}?transport=tcp"]
    tls_host = getattr(settings, "TURN_TLS_HOST", "")
    tls_port = int(getattr(settings, "TURN_TLS_PORT", 0) or 0)
    if tls_host and tls_port:
        urls.append(f"turns:{tls_host}:{tls_port}?transport=tcp")
    return urls


def ice_servers_for(user_id, now: float | None = None) -> dict:
    """``{"ice_servers": [...], "ttl": seconds}``; an empty list when the relay is not set up."""
    if not turn_configured():
        return {"ice_servers": [], "ttl": 0}
    ttl = int(getattr(settings, "TURN_TTL_SECONDS", 3 * 3600) or 3 * 3600)
    expires = int(now if now is not None else time.time()) + ttl
    username = f"{expires}:{user_id}"
    return {
        "ice_servers": [
            {
                "urls": turn_urls(),
                "username": username,
                "credential": turn_credential(settings.TURN_SECRET, username),
            }
        ],
        "ttl": ttl,
    }
