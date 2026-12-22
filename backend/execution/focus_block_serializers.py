from datetime import UTC, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from rest_framework import serializers

from .models import FocusBlock


def _local_datetime(value, zone_name, field_name):
    try:
        local = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        raise serializers.ValidationError({field_name: "تاریخ و ساعت معتبر نیست."})
    if local.tzinfo is not None:
        raise serializers.ValidationError({field_name: "زمان باید محلی و بدون پسوند منطقهٔ زمانی باشد."})

    try:
        zone = ZoneInfo(zone_name)
    except (ZoneInfoNotFoundError, TypeError, ValueError):
        raise serializers.ValidationError({"timezone": "منطقهٔ زمانی معتبر نیست."})

    candidates = []
    for fold in (0, 1):
        aware = local.replace(tzinfo=zone, fold=fold)
        returned = aware.astimezone(UTC).astimezone(zone).replace(tzinfo=None)
        if returned == local and all(aware.utcoffset() != row.utcoffset() for row in candidates):
            candidates.append(aware)
    if not candidates:
        raise serializers.ValidationError({field_name: "این ساعت به‌دلیل تغییر ساعت تابستانی وجود ندارد."})
    if len(candidates) > 1:
        raise serializers.ValidationError({field_name: "این ساعت در این منطقه دوبار رخ می‌دهد؛ زمان دیگری انتخاب کنید."})
    return candidates[0].astimezone(UTC)


class FocusBlockCreateSerializer(serializers.Serializer):
    task_id = serializers.UUIDField()
    strategic_commitment_id = serializers.UUIDField(required=False, allow_null=True)
    scheduled_start = serializers.RegexField(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$")
    scheduled_end = serializers.RegexField(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$")
    timezone = serializers.CharField(max_length=64)
    idempotency_key = serializers.CharField(max_length=64)

    def validate(self, attrs):
        zone = attrs["timezone"]
        start = _local_datetime(attrs["scheduled_start"], zone, "scheduled_start")
        end = _local_datetime(attrs["scheduled_end"], zone, "scheduled_end")
        if end <= start:
            raise serializers.ValidationError({"scheduled_end": "پایان باید بعد از شروع باشد."})
        attrs["scheduled_start_utc"] = start
        attrs["scheduled_end_utc"] = end
        return attrs


class FocusBlockCancelSerializer(serializers.Serializer):
    idempotency_key = serializers.CharField(max_length=64)


class CheckInFocusBlockSerializer(serializers.Serializer):
    focus_block_id = serializers.UUIDField(required=False, allow_null=True)


def focus_block_data(block):
    return {
        "id": str(block.pk),
        "task_id": str(block.task_id),
        "task_title": block.task.title,
        "strategic_commitment_id": str(block.strategic_commitment_id) if block.strategic_commitment_id else None,
        "scheduled_start": block.scheduled_start.isoformat(),
        "scheduled_end": block.scheduled_end.isoformat(),
        "timezone": block.timezone_name,
        "status": block.status,
        "source": block.source,
        "sync_version": block.sync_version,
        "created_at": block.created_at.isoformat(),
        "updated_at": block.updated_at.isoformat(),
    }


def execution_session_projection(record):
    """Expose confirmed execution without pretending a check-in gives exact times."""
    return {
        "id": str(record.pk),
        "task_id": str(record.task_id),
        "focus_block_id": str(record.focus_block_id) if record.focus_block_id else None,
        "started_at": None,
        "ended_at": None,
        "reported_at": record.reported_at.isoformat(),
        "actual_minutes": record.actual_minutes,
        "duration_source": record.duration_source or "unknown",
        "completion_state": record.result,
        "friction": record.friction,
        "kind": record.kind,
        "superseded": bool(getattr(record, "superseded", False)),
    }
