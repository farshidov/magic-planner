from __future__ import annotations

from decimal import Decimal

from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone

from .ai_pricing import calculate_cost_microusd, pricing_catalog
from .models import AiUsageDay, AiUsageEvent


def _get(usage, key, default=0):
    if isinstance(usage, dict):
        return usage.get(key, default)
    return getattr(usage, key, default)


def _check_owner(user, workspace):
    if workspace.owner_id != user.pk:
        raise ValueError("Usage user must own the workspace")


def _aggregate(event, *, count=0, values=None):
    key = dict(user=event.user, workspace=event.workspace, day=timezone.localdate(event.created_at),
               provider=event.provider, service=event.service, model=event.model)
    AiUsageDay.objects.get_or_create(**key)
    changes = {"request_count": F("request_count") + count, "updated_at": timezone.now()}
    for field, value in (values or {}).items():
        changes[field] = F(field) + value
    AiUsageDay.objects.filter(**key).update(**changes)


def _same_owner(event, user, workspace):
    if event.user_id != user.pk or event.workspace_id != workspace.pk:
        raise ValueError("Usage request ID belongs to another workspace")
    return event


@transaction.atomic
def record_usage_event(*, user, workspace, provider, service, model, usage=None, requested_model="", request_id="", decision_key="", correlation_id="", status="complete", error_code="", usage_source="provider", metadata=None, call_duration_ms=None):
    _check_owner(user, workspace)
    if request_id:
        existing = AiUsageEvent.objects.filter(provider=provider, request_id=request_id).first()
        if existing:
            return _same_owner(existing, user, workspace)
    fields = {name: int(_get(usage, name)) if _get(usage, name, None) is not None else None for name in (
        "input_tokens", "output_tokens", "reasoning_tokens", "cached_input_tokens", "cache_write_tokens")}
    fields["total_tokens"] = int(_get(usage, "total_tokens")) if _get(usage, "total_tokens", None) is not None else (fields["input_tokens"] + fields["output_tokens"] if fields["input_tokens"] is not None and fields["output_tokens"] is not None else None)
    duration = _get(usage, "duration_seconds", None)
    fields["duration_seconds"] = Decimal(str(duration)) if duration is not None else None
    if any(value is not None and value < 0 for value in fields.values()):
        raise ValueError("Usage measurements cannot be negative")
    unknown = fields["duration_seconds"] is None if service in {"realtime", "transcription"} else fields["input_tokens"] is None or fields["output_tokens"] is None
    rates = pricing_catalog().get("models", {}).get(model, {})
    if service not in {"realtime", "transcription"} and fields["input_tokens"]:
        unknown = unknown or ("cached_input" in rates and fields["cached_input_tokens"] is None) or ("cache_write" in rates and fields["cache_write_tokens"] is None)
    cost = calculate_cost_microusd(model, usage)
    if unknown and status == "complete":
        status = "usage_unconfirmed"
    try:
        with transaction.atomic():
            event = AiUsageEvent.objects.create(
                user=user, workspace=workspace, provider=provider, service=service, model=model,
                requested_model=requested_model, request_id=request_id, decision_key=decision_key,
                correlation_id=correlation_id, status=status, error_code=error_code[:64], usage_source=usage_source,
                cost_microusd=cost, pricing_version=pricing_catalog().get("config_version", ""),
                metadata=metadata or {}, call_duration_ms=call_duration_ms, **fields)
    except IntegrityError:
        if not request_id:
            raise
        return _same_owner(AiUsageEvent.objects.get(provider=provider, request_id=request_id), user, workspace)
    _aggregate(event, count=1, values={**{key: value for key, value in fields.items() if key != "total_tokens" and value is not None},
        "cost_microusd": cost or 0, "call_duration_ms": call_duration_ms or 0,
        "unknown_usage_count": int(unknown), "unpriced_count": int(cost is None), "unconfirmed_count": int(status != "complete")})
    return event


@transaction.atomic
def start_realtime_usage(*, user, workspace, model, session_id, requested_model="", call_duration_ms=None):
    return record_usage_event(user=user, workspace=workspace, provider="openai", service="realtime",
                              model=model, requested_model=requested_model or model, request_id=session_id,
                              decision_key="live.session", call_duration_ms=call_duration_ms,
                              status="usage_unconfirmed", usage_source="server_timed")


@transaction.atomic
def finish_realtime_usage(session_id, *, ended_at=None, terminal_usage=None, trusted_provider=False):
    event = AiUsageEvent.objects.select_for_update().get(provider="openai", request_id=session_id, service="realtime")
    if event.status == "complete" or (event.metadata.get("server_ended") and not trusted_provider):
        return event
    end = ended_at or timezone.now()
    seconds = Decimal(str(round(max(0, min(7200, (end - event.created_at).total_seconds())), 3)))
    old_unknown = event.duration_seconds is None
    old_unpriced = event.cost_microusd is None
    old_unconfirmed = event.status != "complete"
    old = {name: getattr(event, name) for name in (
        "input_tokens", "output_tokens", "reasoning_tokens", "cached_input_tokens", "cache_write_tokens", "duration_seconds")}
    old_cost = event.cost_microusd or 0
    event.duration_seconds = seconds
    billable = max(seconds, Decimal("15")) if str(event.model).startswith("gpt-live-") else seconds
    # Standby (paused) seconds come from the session.usage.updated the browser relays; capped by the server clock.
    standby = Decimal("0")
    if isinstance(terminal_usage, dict):
        try:
            standby = min(billable, max(Decimal("0"), Decimal(str(terminal_usage.get("paused_seconds") or terminal_usage.get("standby_seconds") or 0))))
        except (ArithmeticError, ValueError):
            standby = Decimal("0")
    if trusted_provider and terminal_usage is not None:
        for name in ("input_tokens", "output_tokens", "reasoning_tokens", "cached_input_tokens", "cache_write_tokens"):
            measurement = _get(terminal_usage, name, None)
            if measurement is not None and int(measurement) < 0:
                raise ValueError("Usage measurements cannot be negative")
            setattr(event, name, int(measurement) if measurement is not None else None)
        total = _get(terminal_usage, "total_tokens", None)
        event.total_tokens = int(total) if total is not None else (event.input_tokens + event.output_tokens if event.input_tokens is not None and event.output_tokens is not None else None)
        event.status = "complete"
        event.usage_source = "provider"
        event.cost_microusd = calculate_cost_microusd(event.model, {**terminal_usage, "duration_seconds": billable, "standby_seconds": standby})
    else:
        event.status = "usage_unconfirmed"
        event.usage_source = "server_timed"
        event.cost_microusd = calculate_cost_microusd(event.model, {"duration_seconds": billable, "standby_seconds": standby})
    event.metadata = {**event.metadata, "server_ended": True, "billable_duration_seconds": str(billable), "standby_seconds": str(standby)}
    event.save(update_fields=[*old, "total_tokens", "cost_microusd", "status", "usage_source", "metadata"])
    changes = {name: (getattr(event, name) or 0) - (previous or 0) for name, previous in old.items()}
    changes["cost_microusd"] = (event.cost_microusd or 0) - old_cost
    changes["unknown_usage_count"] = -int(old_unknown)
    changes["unpriced_count"] = int(event.cost_microusd is None) - int(old_unpriced)
    changes["unconfirmed_count"] = int(event.status != "complete") - int(old_unconfirmed)
    _aggregate(event, values=changes)
    return event
