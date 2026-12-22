from __future__ import annotations

import uuid
from datetime import date, datetime, time, timedelta, timezone as dt_timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from analytics.flags import is_feature_enabled
from graph.models import Workspace
from jobs.models import OutboxEvent
from jobs.services import database_context

from .google import CalendarProviderError, GoogleCalendarClient
from .models import (
    CalendarConnection,
    CalendarSyncCursor,
    ExternalCalendar,
    ExternalEventShadow,
)

SYNC_PAGE_LIMIT = 100
EVENT_BATCH_SIZE = 500
CALENDAR_EVENT_FIELDS = (
    "items(id,etag,status,start,end,transparency),nextPageToken,nextSyncToken"
)


def _workspace_for_user(user):
    return Workspace.objects.filter(owner=user).first()


def _timezone_for_workspace(workspace) -> ZoneInfo:
    value = getattr(getattr(workspace.owner, "profile", None), "timezone", settings.TIME_ZONE)
    try:
        return ZoneInfo(value)
    except (ZoneInfoNotFoundError, TypeError):
        return ZoneInfo(settings.TIME_ZONE)


def _timezone_for_calendar(calendar: ExternalCalendar) -> ZoneInfo:
    if calendar.time_zone:
        try:
            return ZoneInfo(calendar.time_zone)
        except (ZoneInfoNotFoundError, TypeError):
            pass
    return _timezone_for_workspace(calendar.workspace)


def calendar_sync_enabled(workspace) -> bool:
    return bool(workspace and is_feature_enabled(workspace, "calendar_sync"))


def _provider_calendar_items(connection: CalendarConnection) -> list[dict]:
    return GoogleCalendarClient(connection).list_calendars()


def refresh_calendar_list(*, connection_id, workspace_id, user_id) -> int:
    """Fetch the complete calendar list first; only then mark missing calendars inactive."""
    with database_context(user_id=int(user_id)):
        connection = CalendarConnection.objects.filter(
            pk=connection_id, workspace_id=workspace_id,
            status=CalendarConnection.STATUS_CONNECTED,
        ).select_related("workspace__owner").first()
        if connection is None or not calendar_sync_enabled(connection.workspace):
            return 0
        items = _provider_calendar_items(connection)
        seen: set[str] = set()
        now = timezone.now()
        with transaction.atomic():
            connection = CalendarConnection.objects.select_for_update().get(
                pk=connection.pk, workspace_id=workspace_id
            )
            for item in items:
                calendar_id = str(item.get("id", ""))
                if not calendar_id or item.get("deleted") or item.get("hidden"):
                    continue
                seen.add(calendar_id)
                row, created = ExternalCalendar.objects.update_or_create(
                    workspace_id=workspace_id,
                    connection=connection,
                    provider_calendar_id=calendar_id,
                    defaults={
                        "summary": str(item.get("summaryOverride") or item.get("summary") or "")[:255],
                        "time_zone": str(item.get("timeZone") or "")[:64],
                        "access_role": str(item.get("accessRole") or "")[:24],
                        "active": True,
                        "last_seen_at": now,
                    },
                )
                if created:
                    CalendarSyncCursor.objects.get_or_create(external_calendar=row)
            existing = ExternalCalendar.objects.filter(
                workspace_id=workspace_id, connection=connection, active=True
            )
            if seen:
                existing.exclude(provider_calendar_id__in=seen).update(
                    active=False, selected=False, updated_at=now
                )
            else:
                existing.update(active=False, selected=False, updated_at=now)
            connection.last_error_code = ""
            connection.save(update_fields=["last_error_code", "updated_at"])
        return len(seen)


def queue_calendar_sync(calendar: ExternalCalendar, *, user_id: int) -> OutboxEvent | None:
    with transaction.atomic():
        current = ExternalCalendar.objects.select_for_update().select_related("workspace").filter(
            pk=calendar.pk, workspace_id=calendar.workspace_id
        ).first()
        if current is None or not calendar_sync_enabled(current.workspace):
            return None
        if not current.active or not current.selected:
            return None
        now = timezone.now()
        event = OutboxEvent.objects.select_for_update().filter(
            workspace_id=current.workspace_id,
            event_type="calendar_sync_requested",
            aggregate_id=current.pk,
        ).first()
        if event is None:
            event = OutboxEvent.objects.create(
                workspace=current.workspace,
                event_type="calendar_sync_requested",
                aggregate_id=current.pk,
                payload={
                    "workspace_id": str(current.workspace_id),
                    "calendar_id": str(current.pk),
                    "requested_by_id": int(user_id),
                },
                available_at=now,
            )
        elif event.status != OutboxEvent.STATUS_PENDING:
            event.status = OutboxEvent.STATUS_PENDING
            event.attempt_count = 0
            event.available_at = now
            event.last_published_at = None
            event.consumed_at = None
            event.last_error_code = ""
            event.save(update_fields=[
                "status", "attempt_count", "available_at", "last_published_at",
                "consumed_at", "last_error_code",
            ])
        ExternalCalendar.objects.filter(pk=current.pk).update(
            sync_status=ExternalCalendar.SYNC_QUEUED,
            last_sync_requested_at=now,
            last_error_code="",
            updated_at=now,
        )
        return event


def _sync_bounds(workspace) -> tuple[datetime, datetime]:
    zone = _timezone_for_workspace(workspace)
    with timezone.override(zone):
        today = timezone.localdate()
    first = datetime.combine(
        today - timedelta(days=settings.CALENDAR_SYNC_PAST_DAYS), time.min, tzinfo=zone
    )
    last = datetime.combine(
        today + timedelta(days=settings.CALENDAR_SYNC_FUTURE_DAYS + 1), time.min, tzinfo=zone
    )
    return first.astimezone(dt_timezone.utc), last.astimezone(dt_timezone.utc)


def _event_datetime(value: dict | None, *, zone: ZoneInfo) -> tuple[datetime | None, bool]:
    if not isinstance(value, dict):
        return None, False
    raw_datetime = value.get("dateTime")
    if raw_datetime:
        parsed = datetime.fromisoformat(str(raw_datetime).replace("Z", "+00:00"))
        if timezone.is_naive(parsed):
            try:
                event_zone = ZoneInfo(str(value.get("timeZone") or zone.key))
            except (ZoneInfoNotFoundError, TypeError):
                event_zone = zone
            parsed = parsed.replace(tzinfo=event_zone)
        return parsed.astimezone(dt_timezone.utc), False
    raw_date = value.get("date")
    if raw_date:
        parsed_date = date.fromisoformat(str(raw_date))
        try:
            event_zone = ZoneInfo(str(value.get("timeZone") or zone.key))
        except (ZoneInfoNotFoundError, TypeError):
            event_zone = zone
        parsed = datetime.combine(parsed_date, time.min, tzinfo=event_zone)
        return parsed.astimezone(dt_timezone.utc), True
    return None, False


def _event_shadow(calendar: ExternalCalendar, payload: dict, *, run_id, seen_at, zone, lower, upper):
    event_id = str(payload.get("id", ""))
    if not event_id:
        raise CalendarProviderError("invalid_event_identity")
    status = payload.get("status", "confirmed")
    if status == "cancelled":
        return ExternalEventShadow(
            workspace_id=calendar.workspace_id,
            calendar=calendar,
            provider_event_id=event_id,
            provider_etag=str(payload.get("etag", ""))[:255],
            start_at=None,
            end_at=None,
            all_day=False,
            busy=False,
            status=ExternalEventShadow.STATUS_CANCELLED,
            sync_run_id=run_id,
            last_seen_at=seen_at,
        )
    start_at, start_all_day = _event_datetime(payload.get("start"), zone=zone)
    end_at, end_all_day = _event_datetime(payload.get("end"), zone=zone)
    if start_at is None or end_at is None or end_at <= start_at:
        raise CalendarProviderError("invalid_event_time")
    in_horizon = start_at < upper and end_at > lower
    active = ExternalEventShadow.STATUS_ACTIVE if in_horizon else ExternalEventShadow.STATUS_OUT_OF_HORIZON
    is_busy = status != "cancelled" and payload.get("transparency", "opaque") != "transparent" and in_horizon
    return ExternalEventShadow(
        workspace_id=calendar.workspace_id,
        calendar=calendar,
        provider_event_id=event_id,
        provider_etag=str(payload.get("etag", ""))[:255],
        start_at=start_at,
        end_at=end_at,
        all_day=start_all_day or end_all_day,
        busy=is_busy,
        status=active,
        sync_run_id=run_id,
        last_seen_at=seen_at,
    )


def _save_page(calendar_id, workspace_id, user_id, payload, *, run_id, full_sync, next_page, next_sync):
    now = timezone.now()
    with transaction.atomic():
        calendar = ExternalCalendar.objects.select_for_update().select_related(
            "workspace__owner", "connection"
        ).get(pk=calendar_id, workspace_id=workspace_id)
        cursor = CalendarSyncCursor.objects.select_for_update().get(external_calendar=calendar)
        lower, upper = _sync_bounds(calendar.workspace)
        zone = _timezone_for_calendar(calendar)
        rows = [
            _event_shadow(calendar, item, run_id=run_id, seen_at=now, zone=zone, lower=lower, upper=upper)
            for item in payload.get("items", [])
        ]
        if rows:
            ExternalEventShadow.objects.bulk_create(
                rows,
                batch_size=EVENT_BATCH_SIZE,
                update_conflicts=True,
                unique_fields=["calendar", "provider_event_id"],
                update_fields=[
                    "workspace", "provider_etag", "start_at", "end_at", "all_day", "busy",
                    "status", "sync_run_id", "last_seen_at", "updated_at",
                ],
            )
        cursor.page_token = next_page or ""
        cursor.full_sync = full_sync
        if next_page:
            cursor.lease_until = now + timedelta(minutes=10)
        if next_page:
            cursor.full_sync_run_id = run_id if full_sync else cursor.full_sync_run_id
        else:
            if not next_sync:
                raise CalendarProviderError("missing_sync_token", retryable=True)
            cursor.sync_token = next_sync
            cursor.page_token = ""
            cursor.full_sync = False
            cursor.full_sync_run_id = None
            cursor.last_synced_at = now
            cursor.last_error_code = ""
            cursor.lease_until = None
            if full_sync and run_id:
                ExternalEventShadow.objects.filter(
                    calendar=calendar,
                    status=ExternalEventShadow.STATUS_ACTIVE,
                ).exclude(sync_run_id=run_id).update(
                    status=ExternalEventShadow.STATUS_OUT_OF_HORIZON,
                    busy=False,
                    updated_at=now,
                )
            ExternalCalendar.objects.filter(pk=calendar.pk).update(
                sync_status=ExternalCalendar.SYNC_READY,
                last_error_code="",
                last_seen_at=now,
                updated_at=now,
            )
            CalendarConnection.objects.filter(pk=calendar.connection_id).update(
                last_successful_sync_at=now,
                last_error_code="",
                updated_at=now,
            )
        cursor.save(update_fields=[
            "sync_token", "page_token", "full_sync", "full_sync_run_id", "last_synced_at",
            "last_error_code", "lease_until", "updated_at",
        ])


def sync_one_calendar(*, calendar_id, workspace_id, user_id) -> int:
    """Sync a selected calendar with durable page progress and a lease."""
    with database_context(user_id=int(user_id)):
        calendar = ExternalCalendar.objects.filter(
            pk=calendar_id,
            workspace_id=workspace_id,
            active=True,
            selected=True,
            connection__status=CalendarConnection.STATUS_CONNECTED,
        ).select_related("workspace__owner", "connection").first()
        if calendar is None or not calendar_sync_enabled(calendar.workspace):
            return 0
        now = timezone.now()
        with transaction.atomic():
            cursor = CalendarSyncCursor.objects.select_for_update().get(external_calendar=calendar)
            if cursor.lease_until and cursor.lease_until > now:
                raise CalendarProviderError("calendar_sync_busy", retryable=True)
            if not cursor.sync_token:
                cursor.full_sync = True
            if cursor.full_sync and cursor.full_sync_run_id is None:
                cursor.full_sync_run_id = uuid.uuid4()
            cursor.lease_until = now + timedelta(minutes=10)
            cursor.last_error_code = ""
            cursor.save(update_fields=["full_sync", "full_sync_run_id", "lease_until", "last_error_code", "updated_at"])
            run_id = cursor.full_sync_run_id
            ExternalCalendar.objects.filter(pk=calendar.pk).update(
                sync_status=ExternalCalendar.SYNCING, updated_at=now
            )

        client = GoogleCalendarClient(calendar.connection)
        processed = 0
        lower, upper = _sync_bounds(calendar.workspace)
        for _ in range(SYNC_PAGE_LIMIT):
            cursor = CalendarSyncCursor.objects.get(external_calendar=calendar)
            params = {
                "singleEvents": "true",
                "showDeleted": "true",
                "maxResults": 2500,
                "fields": CALENDAR_EVENT_FIELDS,
            }
            if cursor.sync_token:
                params["syncToken"] = cursor.sync_token
            else:
                params["timeMin"] = lower.isoformat().replace("+00:00", "Z")
                params["timeMax"] = upper.isoformat().replace("+00:00", "Z")
            if cursor.page_token:
                params["pageToken"] = cursor.page_token
            try:
                payload = client.list_events(calendar.provider_calendar_id, params=params)
            except CalendarProviderError as exc:
                if exc.status == 410 and cursor.sync_token:
                    with transaction.atomic():
                        current = CalendarSyncCursor.objects.select_for_update().get(external_calendar=calendar)
                        current.sync_token = ""
                        current.page_token = ""
                        current.full_sync = True
                        current.full_sync_run_id = uuid.uuid4()
                        current.last_error_code = ""
                        current.save(update_fields=[
                            "sync_token", "page_token", "full_sync", "full_sync_run_id", "last_error_code", "updated_at",
                        ])
                        run_id = current.full_sync_run_id
                    continue
                raise
            page_items = payload.get("items", [])
            if not isinstance(page_items, list):
                raise CalendarProviderError("invalid_provider_response", retryable=True)
            full_sync = not bool(cursor.sync_token)
            next_page = payload.get("nextPageToken", "") or ""
            next_sync = payload.get("nextSyncToken", "") or ""
            _save_page(
                calendar.pk, workspace_id, user_id, payload,
                run_id=run_id if full_sync else None,
                full_sync=full_sync,
                next_page=next_page,
                next_sync=next_sync,
            )
            processed += len(page_items)
            if not next_page:
                return processed
        raise CalendarProviderError("provider_page_limit", retryable=True)


def mark_sync_error(*, calendar_id, workspace_id, code: str) -> None:
    safe_code = code[:48]
    now = timezone.now()
    ExternalCalendar.objects.filter(pk=calendar_id, workspace_id=workspace_id).update(
        sync_status=ExternalCalendar.SYNC_ERROR,
        last_error_code=safe_code,
        updated_at=now,
    )
    CalendarSyncCursor.objects.filter(external_calendar_id=calendar_id).update(
        last_error_code=safe_code,
        lease_until=None,
        updated_at=now,
    )
    CalendarConnection.objects.filter(workspace_id=workspace_id).update(
        last_error_code=safe_code,
        updated_at=now,
    )


def merged_busy_periods(*, workspace, start_at: datetime, end_at: datetime) -> list[dict[str, str]]:
    rows = ExternalEventShadow.objects.filter(
        workspace=workspace,
        calendar__selected=True,
        calendar__active=True,
        status=ExternalEventShadow.STATUS_ACTIVE,
        busy=True,
        start_at__lt=end_at,
        end_at__gt=start_at,
    ).order_by("start_at", "end_at").values_list("start_at", "end_at")
    merged: list[list[datetime]] = []
    for start, end in rows:
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return [{"start": start.isoformat(), "end": end.isoformat()} for start, end in merged]


def selected_calendar_ids(workspace) -> list[str]:
    return list(ExternalCalendar.objects.filter(
        workspace=workspace, active=True, selected=True
    ).order_by("provider_calendar_id").values_list("provider_calendar_id", flat=True))
