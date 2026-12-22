"""OpenAI account out of credit: one clear message for users, one notice for staff.

OpenAI answers 429 with `insufficient_quota` / `credit_balance_exhausted` when the account has
no credit left. Every AI path reports it here. Users get `AI_UNAVAILABLE_FA` with code
`ai_unavailable` (HTTP 503) instead of a generic "connection failed"; staff get one web push per
`NOTICE_EVERY` and a banner on the admin usage page while it lasts. A successful AI call clears it.
"""

from __future__ import annotations

import json
import logging

from django.core.cache import cache
from django.utils import timezone

logger = logging.getLogger(__name__)

AI_UNAVAILABLE_CODE = "ai_unavailable"
AI_UNAVAILABLE_FA = "دستیار هوشمند فعلاً در دسترس نیست و مدیر برنامه باخبر شد. بقیهٔ برنامه کار می‌کند؛ کمی بعد دوباره امتحان کنید."

QUOTA_CODES = {"insufficient_quota", "credit_balance_exhausted", "billing_hard_limit_reached"}
STATE_KEY = "ai:quota_exhausted"
NOTICE_KEY = "ai:quota_notice_sent"
STATE_TTL = 15 * 60  # refreshed by every refusal; the admin banner means "seen in the last 15 min"
NOTICE_EVERY = 6 * 3600


def is_quota_error(status: int | None, body) -> bool:
    """True for OpenAI's "no credit" refusal. `body` may be bytes, text or the parsed JSON."""
    if status != 429:
        return False
    data = body
    if isinstance(data, bytes):
        data = data.decode("utf-8", errors="replace")
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except ValueError:
            return any(code in data for code in QUOTA_CODES)
    error = data.get("error") if isinstance(data, dict) else None
    if not isinstance(error, dict):
        return False
    return str(error.get("code") or "") in QUOTA_CODES or str(error.get("type") or "") in QUOTA_CODES


def report_quota_exhausted(source: str) -> None:
    """Remember the outage and tell staff once per NOTICE_EVERY. Never raises."""
    try:
        cache.set(STATE_KEY, {"at": timezone.now().isoformat(), "source": source[:64]}, STATE_TTL)
        logger.error("openai_quota_exhausted source=%s", source)
        if cache.add(NOTICE_KEY, "1", NOTICE_EVERY):
            from push_notifications.tasks import notify_staff_ai_quota_task

            notify_staff_ai_quota_task.apply_async(args=[source[:64]], retry=False)  # never stall the request on the broker
    except Exception:  # the user still gets the clear message even if cache/broker is down
        logger.warning("openai_quota_report_failed", exc_info=True)


def clear_quota_exhausted() -> None:
    """An AI call worked again (credit added): drop the banner and allow the next notice."""
    try:
        if cache.get(STATE_KEY) is not None:
            cache.delete_many([STATE_KEY, NOTICE_KEY])
    except Exception:
        logger.warning("openai_quota_clear_failed", exc_info=True)


def quota_state() -> dict | None:
    try:
        state = cache.get(STATE_KEY)
    except Exception:
        return None
    return state if isinstance(state, dict) else None


def hit_since(started) -> bool:
    """True when an AI call made after `started` (aware datetime) was refused for lack of credit."""
    state = quota_state()
    return bool(state) and str(state.get("at") or "") >= started.isoformat()


def ai_unavailable_payload() -> dict:
    return {"detail": AI_UNAVAILABLE_FA, "code": AI_UNAVAILABLE_CODE}
