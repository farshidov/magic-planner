from __future__ import annotations

import logging
import time
from contextlib import contextmanager
from datetime import timedelta

from celery import shared_task
from django.db import connection, transaction
from django.db.models import Q
from django.utils import timezone

from analytics.flags import is_feature_enabled
from jobs.services import database_context

from .google import CalendarProviderError
from .models import CalendarConnection, ExternalCalendar
from .services import mark_sync_error, sync_one_calendar

logger = logging.getLogger(__name__)


@shared_task(
    name="calendar_sync.tasks.sync_selected_calendar",
    acks_late=True,
    reject_on_worker_lost=True,
    ignore_result=True,
)
def sync_selected_calendar(calendar_id: str, workspace_id: str, user_id: int, outbox_event_id: str) -> int:
    with database_context(user_id=int(user_id)):
        started = time.monotonic()
        try:
            processed = sync_one_calendar(
                calendar_id=calendar_id,
                workspace_id=workspace_id,
                user_id=int(user_id),
            )
        except CalendarProviderError as exc:
            if exc.code != "calendar_sync_busy":
                mark_sync_error(calendar_id=calendar_id, workspace_id=workspace_id, code=exc.code)
            now = timezone.now()
            with transaction.atomic():
                from jobs.models import OutboxEvent

                event = OutboxEvent.objects.select_for_update().filter(
                    pk=outbox_event_id, workspace_id=workspace_id,
                    status=OutboxEvent.STATUS_PENDING,
                ).first()
                if event:
                    event.attempt_count += 1
                    event.last_error_code = exc.code[:48]
                    event.last_published_at = None
                    if not exc.retryable or event.attempt_count >= 12:
                        event.status = OutboxEvent.STATUS_DEAD
                        event.available_at = now
                    else:
                        event.available_at = now + timedelta(
                            seconds=min(1800, 20 * (2 ** min(event.attempt_count, 6)))
                        )
                    event.save(update_fields=[
                        "attempt_count", "last_error_code", "last_published_at", "status",
                        "available_at",
                    ])
            logger.warning(
                "calendar_sync_failed",
                extra={
                    "workspace_id": str(workspace_id),
                    "calendar_id": str(calendar_id),
                    "outbox_event_id": str(outbox_event_id),
                    "error_code": exc.code[:48],
                    "retryable": bool(exc.retryable),
                    "duration_ms": round((time.monotonic() - started) * 1000, 2),
                },
            )
            return 0
        from jobs.models import OutboxEvent

        OutboxEvent.objects.filter(
            pk=outbox_event_id,
            workspace_id=workspace_id,
            status=OutboxEvent.STATUS_PENDING,
        ).update(status=OutboxEvent.STATUS_CONSUMED, consumed_at=timezone.now(), last_error_code="")
        logger.info(
            "calendar_sync_completed",
            extra={
                "workspace_id": str(workspace_id),
                "calendar_id": str(calendar_id),
                "outbox_event_id": str(outbox_event_id),
                "event_count": int(processed),
                "duration_ms": round((time.monotonic() - started) * 1000, 2),
            },
        )
        return processed


@shared_task(name="calendar_sync.tasks.schedule_selected_calendar_syncs", ignore_result=True)
def schedule_selected_calendar_syncs() -> int:
    """Queue selected calendars whose durable cursor is stale; no provider call here."""
    from .services import queue_calendar_sync

    now = timezone.now()
    with database_context(staff=True):
        candidates = list(
            ExternalCalendar.objects.filter(
                selected=True,
                active=True,
                connection__status=CalendarConnection.STATUS_CONNECTED,
                workspace__feature_flags__key="calendar_sync",
                workspace__feature_flags__enabled=True,
            ).exclude(
                sync_cursor__lease_until__gt=now,
            ).filter(
                Q(sync_cursor__last_synced_at__isnull=True)
                | Q(sync_cursor__last_synced_at__lte=now - timedelta(minutes=5))
            ).values_list("pk", "workspace_id", "workspace__owner_id")[:500]
        )
        queued = 0
        for calendar_id, workspace_id, user_id in candidates:
            if not user_id:
                continue
            with database_context(user_id=user_id):
                calendar = ExternalCalendar.objects.filter(
                    pk=calendar_id, workspace_id=workspace_id,
                    connection__status=CalendarConnection.STATUS_CONNECTED,
                ).select_related("workspace").first()
                if calendar and is_feature_enabled(calendar.workspace, "calendar_sync"):
                    with transaction.atomic():
                        queue_calendar_sync(calendar, user_id=user_id)
                    queued += 1
        return queued


@shared_task(name="calendar_sync.tasks.schedule_calendar_mirror_work", ignore_result=True)
def schedule_calendar_mirror_work() -> int:
    from .mirror import schedule_calendar_mirror_work as schedule

    return schedule()


@contextmanager
def _mirror_worker_lock(event_id: str):
    """Serialize provider writes while keeping mutating requests free of worker locks."""
    if connection.vendor != "postgresql":
        yield True
        return
    key = f"workgraph:calendar-mirror:{event_id}"
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(hashtextextended(%s, 0))", [key])
        acquired = cursor.fetchone()[0]
    try:
        yield acquired
    finally:
        if acquired:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_unlock(hashtextextended(%s, 0))", [key])


@shared_task(
    name="calendar_sync.tasks.process_calendar_mirror_outbox",
    acks_late=True,
    reject_on_worker_lost=True,
    ignore_result=True,
)
def process_calendar_mirror_outbox(event_id: str, workspace_id: str, user_id: int) -> str:
    from jobs.models import OutboxEvent
    from .mirror import mark_mirror_error, process_mirror_outbox

    with database_context(user_id=int(user_id)), _mirror_worker_lock(event_id) as acquired:
        if not acquired:
            return "busy"
        pending = OutboxEvent.objects.filter(
            pk=event_id, workspace_id=workspace_id, status=OutboxEvent.STATUS_PENDING,
        )
        event = pending.first()
        if event is None:
            return "missing"
        payload = event.payload if isinstance(event.payload, dict) else {}
        pending = pending.filter(payload=event.payload)
        target = str(payload.get("planner_calendar_id", ""))
        if event.event_type == "calendar_mirror_requested":
            from .models import FocusBlockCalendarLink, PlannerCalendar
            from execution.models import FocusBlock

            block = FocusBlock.objects.filter(
                pk=payload.get("focus_block_id"), workspace_id=workspace_id
            ).first()
            if block:
                existing = FocusBlockCalendarLink.objects.filter(focus_block=block).values_list(
                    "planner_calendar_id", flat=True
                ).first()
                target = str(existing or PlannerCalendar.objects.filter(
                    workspace_id=workspace_id, status=PlannerCalendar.STATUS_READY,
                    mirror_enabled=True,
                ).values_list("pk", flat=True).first() or "")
        started = time.monotonic()
        try:
            result = process_mirror_outbox(event_id, workspace_id)
        except CalendarProviderError as exc:
            if target:
                mark_mirror_error(target, workspace_id, exc.code)
            now = timezone.now()
            with transaction.atomic():
                event = pending.select_for_update().first()
                if event:
                    event.attempt_count += 1
                    event.last_error_code = exc.code[:48]
                    event.last_published_at = None
                    if not exc.retryable or event.attempt_count >= 12:
                        event.status = OutboxEvent.STATUS_DEAD
                        event.available_at = now
                    else:
                        event.available_at = now + timedelta(
                            seconds=min(1800, 20 * (2 ** min(event.attempt_count, 6)))
                        )
                    event.save(update_fields=[
                        "attempt_count", "last_error_code", "last_published_at", "status", "available_at",
                    ])
            logger.warning(
                "calendar_mirror_work_failed",
                extra={
                    "workspace_id": str(workspace_id),
                    "target_id": target,
                    "outbox_event_id": str(event_id),
                    "error_code": exc.code[:48],
                    "retryable": bool(exc.retryable),
                    "duration_ms": round((time.monotonic() - started) * 1000, 2),
                },
            )
            return "failed"
        pending.update(status=OutboxEvent.STATUS_CONSUMED, consumed_at=timezone.now(), last_error_code="")
        logger.info(
            "calendar_mirror_work_completed",
            extra={
                "workspace_id": str(workspace_id),
                "target_id": target,
                "outbox_event_id": str(event_id),
                "result": result,
                "duration_ms": round((time.monotonic() - started) * 1000, 2),
            },
        )
        return result
