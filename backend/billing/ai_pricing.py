from __future__ import annotations

import json
from decimal import Decimal, ROUND_HALF_UP
from functools import lru_cache
from pathlib import Path

from django.conf import settings

MICRO = Decimal("1000000")


@lru_cache(maxsize=1)
def pricing_catalog() -> dict:
    path = Path(getattr(settings, "AI_PRICING_FILE", Path(settings.BASE_DIR) / "workgraph" / "ai_pricing.json"))
    return json.loads(path.read_text(encoding="utf-8"))


def _number(value) -> Decimal:
    return Decimal(str(value or 0))


def _value(usage, key, default=0):
    if isinstance(usage, dict):
        return usage.get(key, default)
    return getattr(usage, key, default)


def calculate_cost_microusd(model: str, usage) -> int | None:
    spec = pricing_catalog()["models"].get(model)
    if not spec or usage is None:
        return None
    if spec["unit"] in {"per_second", "per_minute"}:
        if _value(usage, "duration_seconds", None) is None:
            return None
        duration = _number(_value(usage, "duration_seconds"))
        # Live is priced per minute: active minutes at the active rate, standby (paused) minutes at the standby rate.
        active_rate = _number(spec["per_minute"]) / Decimal("60") if "per_minute" in spec else _number(spec["per_second"])
        standby = min(duration, max(Decimal("0"), _number(_value(usage, "standby_seconds", 0))))
        standby_rate = _number(spec["standby_per_minute"]) / Decimal("60") if "standby_per_minute" in spec else active_rate
        cost = (duration - standby) * active_rate + standby * standby_rate
    else:
        if _value(usage, "input_tokens", None) is None:
            return None
        if _number(spec.get("output")) and _value(usage, "output_tokens", None) is None:
            return None
        input_tokens = _number(_value(usage, "input_tokens"))
        if input_tokens and (("cached_input" in spec and _value(usage, "cached_input_tokens", None) is None) or ("cache_write" in spec and _value(usage, "cache_write_tokens", None) is None)):
            return None
        cached_tokens = min(input_tokens, _number(_value(usage, "cached_input_tokens")))
        cache_write_tokens = min(input_tokens - cached_tokens, _number(_value(usage, "cache_write_tokens")))
        billable_input = max(Decimal("0"), input_tokens - cached_tokens - cache_write_tokens)
        cache_ttl = str(_value(usage, "cache_write_ttl", "30m"))
        cache_write_rate = (spec.get("cache_write") or {}).get(cache_ttl)
        if (cached_tokens and "cached_input" not in spec) or (cache_write_tokens and cache_write_rate is None):
            return None
        cost = (
            billable_input / MICRO * _number(spec.get("input"))
            + cached_tokens / MICRO * _number(spec.get("cached_input"))
            + cache_write_tokens / MICRO * _number(cache_write_rate)
            + _number(_value(usage, "output_tokens")) / MICRO * _number(spec.get("output"))
        )
    return int((cost * MICRO).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
