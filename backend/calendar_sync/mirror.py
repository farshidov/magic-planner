from __future__ import annotations

import hashlib
import hmac
import secrets
import uuid
from datetime import datetime, timedelta, timezone as dt_timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.db.models import F
from django.utils import timezone

from analytics.flags import is_feature_enabled
from execution.models import FocusBlock
from graph.models import Workspace
from jobs.models import OutboxEvent
from jobs.services import database_context

from .google import CalendarProviderError, GoogleCalendarClient
from .models import (
    CalendarConnection,
    CalendarReconciliationCase,
    CalendarWatchChannel,
    FocusBlockCalendarLink,
    PlannerCalendar,
)

MIRROR_SCOPE = "https://www.googleapis.com/auth/calendar.app.created"
EVENT_MARKER_KEY = "workgraph"
EVENT_BLOCK_KEY = "focusBlockId"
EVENT_VERSION_KEY = "focusBlockVersion"
EVENT_MARKER_VALUE = "magic-planner-v1"
MIRROR_EVENT_FIELDS = "items(id,etag,status,start,end,extendedProperties),nextPageToken,nextSyncToken"
RECONCILE_MAX_PAGES = 20
WATCH_RENEW_BEFORE = timedelta(hours=24)


def mirroring_enabled(workspace: Workspace) -> bool:
    return bool(
        workspace
        and is_feature_enabled(workspace, "calendar_sync")
        and is_feature_enabled(workspace, "calendar_mirroring")
    )


def _queue_event(workspace: Workspace, event_type: str, aggregate_id, payload: dict) -> OutboxEvent:
    with transaction.atomic():
        now = timezone.now()
        new_payload = {**payload, "requested_by_id": workspace.owner_id}
        event, created = OutboxEvent.objects.select_for_update().get_or_create(
            workspace=workspace, event_type=event_type, aggregate_id=aggregate_id,
            defaults={"payload": new_payload, "available_at": now},
        )
        if created:
            return event
        previous_version = (event.payload or {}).get("block_version", 0)
        block_version = payload.get("block_version", 0)
        if block_version < previous_version:
            return event
        if event.status != OutboxEvent.STATUS_PENDING or block_version > previous_version:
            event.status = OutboxEvent.STATUS_PENDING
            event.attempt_count = 0
            event.available_at = now
            event.last_published_at = None
            event.consumed_at = None
            event.last_error_code = ""
            event.payload = new_payload
            event.save(update_fields=[
                "status", "attempt_count", "available_at", "last_published_at",
                "consumed_at", "last_error_code", "payload",
            ])
        return event


def queue_focus_block_mirror(block: FocusBlock) -> OutboxEvent | None:
    """Persist an identifier-only mirror request in the caller's transaction."""
    calendar = PlannerCalendar.objects.filter(
        workspace_id=block.workspace_id,
        status=PlannerCalendar.STATUS_READY,
        mirror_enabled=True,
        connection__status=CalendarConnection.STATUS_CONNECTED,
    ).select_related("workspace").first()
    if calendar is None or not mirroring_enabled(calendar.workspace):
        return None
    return _queue_event(
        calendar.workspace,
        "calendar_mirror_requested",
        block.pk,
        {
            "workspace_id": str(block.workspace_id), "focus_block_id": str(block.pk),
            "block_version": block.sync_version,
        },
    )


def request_planner_calendar(workspace: Workspace, user) -> PlannerCalendar:
    """Start explicit calendar creation after the user granted the app-created scope."""
    if not mirroring_enabled(workspace):
        raise CalendarProviderError("feature_unavailable")
    with transaction.atomic():
        Workspace.objects.select_for_update().get(pk=workspace.pk)
        connection = CalendarConnection.objects.select_for_update().filter(
            workspace=workspace, status=CalendarConnection.STATUS_CONNECTED
        ).first()
        if connection is None:
            raise CalendarProviderError("calendar_not_connected")
        if MIRROR_SCOPE not in set(connection.granted_scopes or []):
            raise CalendarProviderError("mirror_consent_required")
        planner_calendar, _ = PlannerCalendar.objects.get_or_create(
            workspace=workspace,
            connection=connection,
            defaults={"creation_marker": secrets.token_hex(24)},
        )
        if planner_calendar.status == PlannerCalendar.STATUS_READY:
            return planner_calendar
        planner_calendar.status = PlannerCalendar.STATUS_CREATING
        planner_calendar.last_error_code = ""
        planner_calendar.save(update_fields=["status", "last_error_code", "updated_at"])
        _queue_event(
            workspace,
            "planner_calendar_create_requested",
            planner_calendar.pk,
            {"workspace_id": str(workspace.pk), "planner_calendar_id": str(planner_calendar.pk)},
        )
        return planner_calendar


def _case_key(*parts) -> str:
    raw = "|".join(str(part or "") for part in parts)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _open_case(calendar: PlannerCalendar, *, kind: str, link=None, block=None, external_event_id="",
               external_start=None, external_end=None, external_etag="") -> CalendarReconciliationCase:
    block = link.focus_block if link else block
    key = _case_key(
        kind,
        link.pk if link else "unlinked",
        external_event_id or (link.provider_event_id if link else ""),
        block.sync_version if block else 0,
        external_etag,
        external_start.isoformat() if external_start else "",
        external_end.isoformat() if external_end else "",
    )
    row, _ = CalendarReconciliationCase.objects.get_or_create(
        workspace_id=calendar.workspace_id,
        case_key=key,
        defaults={
            "planner_calendar": calendar,
            "link": link,
            "focus_block": block,
            "external_event_id": str(external_event_id)[:128],
            "kind": kind,
            "local_start_at": block.scheduled_start if block else None,
            "local_end_at": block.scheduled_end if block else None,
            "external_start_at": external_start,
            "external_end_at": external_end,
            "local_block_version": block.sync_version if block else 0,
            "external_etag": str(external_etag)[:255],
        },
    )
    return row


def _block_event_id(block_id) -> str:
    # Google accepts only lowercase base32hex characters. UUID hex is a safe subset.
    return f"a{uuid.UUID(str(block_id)).hex}"


def _event_times(event: dict, fallback_timezone: str) -> tuple[datetime, datetime, str] | None:
    start = event.get("start") if isinstance(event.get("start"), dict) else {}
    end = event.get("end") if isinstance(event.get("end"), dict) else {}
    if not start.get("dateTime") or not end.get("dateTime"):
        return None
    try:
        start_dt = datetime.fromisoformat(str(start["dateTime"]).replace("Z", "+00:00"))
        end_dt = datetime.fromisoformat(str(end["dateTime"]).replace("Z", "+00:00"))
        tz_name = str(start.get("timeZone") or end.get("timeZone") or fallback_timezone)
        if timezone.is_naive(start_dt) or timezone.is_naive(end_dt):
            zone = ZoneInfo(tz_name)
            if timezone.is_naive(start_dt):
                start_dt = start_dt.replace(tzinfo=zone)
            if timezone.is_naive(end_dt):
                end_dt = end_dt.replace(tzinfo=zone)
        if end_dt <= start_dt:
            return None
        return start_dt.astimezone(dt_timezone.utc), end_dt.astimezone(dt_timezone.utc), tz_name
    except (ValueError, TypeError, ZoneInfoNotFoundError):
        return None


def _overlapping_block(block: FocusBlock, start_at: datetime, end_at: datetime) -> bool:
    return FocusBlock.objects.filter(
        workspace_id=block.workspace_id,
        status=FocusBlock.STATUS_PLANNED,
        scheduled_start__lt=end_at,
        scheduled_end__gt=start_at,
    ).exclude(pk=block.pk).exists()


def _apply_external_event(calendar: PlannerCalendar, event: dict) -> None:
    event_id = str(event.get("id", ""))
    if not event_id:
        return
    link = FocusBlockCalendarLink.objects.select_related("focus_block").filter(
        planner_calendar=calendar, provider_event_id=event_id
    ).first()
    if link is None:
        private = (event.get("extendedProperties") or {}).get("private") or {}
        if private.get(EVENT_MARKER_KEY) != EVENT_MARKER_VALUE:
            return
        raw_block_id = private.get(EVENT_BLOCK_KEY)
        try:
            block_id = uuid.UUID(str(raw_block_id))
        except (TypeError, ValueError, AttributeError):
            return
        block = FocusBlock.objects.filter(workspace_id=calendar.workspace_id, pk=block_id).first()
        if (
            block is not None and block.status == FocusBlock.STATUS_CANCELLED
            and event_id == _block_event_id(block.pk) and event.get("status") != "cancelled"
        ):
            queue_focus_block_mirror(block)
        elif block is not None:
            parsed = _event_times(event, block.timezone_name)
            _open_case(
                calendar,
                kind=CalendarReconciliationCase.KIND_AMBIGUOUS_LINK,
                block=block,
                external_event_id=event_id,
                external_start=parsed[0] if parsed else None,
                external_end=parsed[1] if parsed else None,
                external_etag=event.get("etag", ""),
            )
        return

    with transaction.atomic():
        link = FocusBlockCalendarLink.objects.select_for_update().select_related("focus_block").filter(
            pk=link.pk, workspace_id=calendar.workspace_id
        ).first()
        block = FocusBlock.objects.select_for_update().filter(
            workspace_id=calendar.workspace_id, pk=link.focus_block_id
        ).first() if link else None
        if link is None or block is None:
            return
        if block.status == FocusBlock.STATUS_CANCELLED and event.get("status") != "cancelled":
            if _event_matches_block(event, block):
                queue_focus_block_mirror(block)
            return
        if link.status != FocusBlockCalendarLink.STATUS_ACTIVE:
            return
        if event.get("status") == "cancelled":
            if block.status in {FocusBlock.STATUS_PLANNED, FocusBlock.STATUS_ELAPSED_UNCONFIRMED}:
                block.status = FocusBlock.STATUS_UNSCHEDULED
                block.sync_version += 1
                block.save(update_fields=["status", "sync_version", "updated_at"])
            link.status = FocusBlockCalendarLink.STATUS_EXTERNAL_DELETED
            link.provider_etag = str(event.get("etag", ""))[:255]
            link.save(update_fields=["status", "provider_etag", "updated_at"])
            return

        parsed = _event_times(event, block.timezone_name)
        if parsed is None:
            _open_case(
                calendar,
                kind=CalendarReconciliationCase.KIND_SIMULTANEOUS_EDIT,
                link=link,
                external_etag=event.get("etag", ""),
            )
            return
        external_start, external_end, event_timezone = parsed
        etag = str(event.get("etag", ""))[:255]
        if block.sync_version != link.synced_block_version and _event_confirms_write(
            event, block, external_start, external_end,
        ):
            _save_link(calendar, block, event)
            return
        if external_start == link.provider_start_at and external_end == link.provider_end_at:
            link.provider_etag = etag
            link.save(update_fields=["provider_etag", "updated_at"])
            return
        if block.sync_version != link.synced_block_version or _overlapping_block(block, external_start, external_end):
            _open_case(
                calendar,
                kind=CalendarReconciliationCase.KIND_SIMULTANEOUS_EDIT,
                link=link,
                external_start=external_start,
                external_end=external_end,
                external_etag=etag,
            )
            return
        block.scheduled_start = external_start
        block.scheduled_end = external_end
        try:
            ZoneInfo(event_timezone)
            block.timezone_name = event_timezone
        except (ZoneInfoNotFoundError, TypeError):
            pass
        block.sync_version += 1
        block.save(update_fields=["scheduled_start", "scheduled_end", "timezone_name", "sync_version", "updated_at"])
        link.provider_start_at = external_start
        link.provider_end_at = external_end
        link.provider_etag = etag
        link.synced_block_version = block.sync_version
        link.save(update_fields=[
            "provider_start_at", "provider_end_at", "provider_etag", "synced_block_version", "updated_at"
        ])


def _mark_calendar_ready(calendar: PlannerCalendar, provider_id: str) -> None:
    with transaction.atomic():
        current = PlannerCalendar.objects.select_for_update().get(pk=calendar.pk)
        current.provider_calendar_id = str(provider_id)[:512]
        current.status = PlannerCalendar.STATUS_READY
        current.mirror_enabled = True
        current.last_error_code = ""
        current.save(update_fields=[
            "provider_calendar_id", "status", "mirror_enabled", "last_error_code", "updated_at"
        ])
        block_ids = list(FocusBlock.objects.filter(
            workspace_id=current.workspace_id,
            status__in=[FocusBlock.STATUS_PLANNED, FocusBlock.STATUS_ELAPSED_UNCONFIRMED],
        ).values_list("pk", flat=True)[:500])
        for block_id in block_ids:
            block = FocusBlock.objects.get(pk=block_id)
            queue_focus_block_mirror(block)
        _queue_event(
            current.workspace,
            "calendar_mirror_reconcile_requested",
            current.pk,
            {"workspace_id": str(current.workspace_id), "planner_calendar_id": str(current.pk)},
        )
        _queue_event(
            current.workspace,
            "calendar_watch_renew_requested",
            current.pk,
            {"workspace_id": str(current.workspace_id), "planner_calendar_id": str(current.pk)},
        )


def create_planner_calendar(planner_calendar_id: str, workspace_id: str) -> str:
    calendar = PlannerCalendar.objects.select_related("workspace", "connection").filter(
        pk=planner_calendar_id, workspace_id=workspace_id
    ).first()
    if calendar is None or not mirroring_enabled(calendar.workspace):
        return "disabled"
    if calendar.status == PlannerCalendar.STATUS_READY:
        return "ready"
    if MIRROR_SCOPE not in set(calendar.connection.granted_scopes or []):
        raise CalendarProviderError("mirror_consent_required")
    client = GoogleCalendarClient(calendar.connection)
    # Recover an uncertain calendar.insert by searching the exact random marker first.
    found = next((
        row for row in client.list_calendars()
        if calendar.creation_marker in str(row.get("description", "")) and row.get("id")
    ), None)
    if found:
        _mark_calendar_ready(calendar, found["id"])
        return "ready"
    if calendar.creation_attempted_at is not None:
        PlannerCalendar.objects.filter(pk=calendar.pk).update(
            status=PlannerCalendar.STATUS_CREATION_UNKNOWN,
            last_error_code="calendar_create_outcome_unknown",
            updated_at=timezone.now(),
        )
        return "unknown"
    now = timezone.now()
    PlannerCalendar.objects.filter(pk=calendar.pk, creation_attempted_at__isnull=True).update(
        creation_attempted_at=now, updated_at=now
    )
    try:
        created = client.create_secondary_calendar(
            summary="Planner",
            description=f"Managed by Planner. Ownership reference: {calendar.creation_marker}",
        )
    except CalendarProviderError:
        PlannerCalendar.objects.filter(pk=calendar.pk).update(
            status=PlannerCalendar.STATUS_CREATION_UNKNOWN,
            last_error_code="calendar_create_outcome_unknown",
            updated_at=timezone.now(),
        )
        raise
    provider_id = str(created.get("id", ""))
    if not provider_id:
        PlannerCalendar.objects.filter(pk=calendar.pk).update(
            status=PlannerCalendar.STATUS_CREATION_UNKNOWN,
            last_error_code="invalid_provider_response",
            updated_at=timezone.now(),
        )
        return "unknown"
    _mark_calendar_ready(calendar, provider_id)
    return "ready"


def _event_body(block: FocusBlock, event_id: str) -> dict:
    return {
        "id": event_id,
        "summary": f"Planner · {block.task.title}"[:1024],
        "start": {"dateTime": block.scheduled_start.isoformat(), "timeZone": block.timezone_name},
        "end": {"dateTime": block.scheduled_end.isoformat(), "timeZone": block.timezone_name},
        "transparency": "opaque",
        "extendedProperties": {"private": {
            EVENT_MARKER_KEY: EVENT_MARKER_VALUE,
            EVENT_BLOCK_KEY: str(block.pk),
            EVENT_VERSION_KEY: str(block.sync_version),
        }},
    }


def _event_matches_block(event: dict, block) -> bool:
    private = (event.get("extendedProperties") or {}).get("private") or {}
    return (
        private.get(EVENT_MARKER_KEY) == EVENT_MARKER_VALUE
        and private.get(EVENT_BLOCK_KEY) == str(block.pk)
    )


def _event_confirms_write(event, block, start, end):
    return (
        _event_matches_block(event, block)
        and event["extendedProperties"]["private"].get(EVENT_VERSION_KEY) == str(block.sync_version)
        and (start, end) == (block.scheduled_start, block.scheduled_end)
    )


def _save_link(calendar: PlannerCalendar, block: FocusBlock, event: dict) -> FocusBlockCalendarLink:
    times = _event_times(event, block.timezone_name)
    start_at, end_at = times[:2] if times else (None, None)
    link, _ = FocusBlockCalendarLink.objects.update_or_create(
        focus_block=block,
        defaults={
            "workspace_id": calendar.workspace_id,
            "planner_calendar": calendar,
            "provider_event_id": str(event.get("id", "")),
            "provider_etag": str(event.get("etag", ""))[:255],
            "provider_start_at": start_at,
            "provider_end_at": end_at,
            "synced_block_version": block.sync_version,
            "status": FocusBlockCalendarLink.STATUS_ACTIVE,
        },
    )
    return link


def mirror_focus_block(focus_block_id: str, workspace_id: str) -> str:
    block = FocusBlock.objects.select_related("task", "workspace").filter(
        pk=focus_block_id, workspace_id=workspace_id
    ).first()
    calendar = PlannerCalendar.objects.select_related("workspace", "connection").filter(
        workspace_id=workspace_id, status=PlannerCalendar.STATUS_READY, mirror_enabled=True
    ).first()
    if block is None or calendar is None or not mirroring_enabled(calendar.workspace):
        return "disabled"
    if not calendar.provider_calendar_id:
        raise CalendarProviderError("planner_calendar_missing")
    link = FocusBlockCalendarLink.objects.filter(focus_block=block).first()
    if link and link.status == FocusBlockCalendarLink.STATUS_EXTERNAL_DELETED and block.status != FocusBlock.STATUS_CANCELLED:
        return "externally_deleted"
    event_id = link.provider_event_id if link else _block_event_id(block.pk)
    client = GoogleCalendarClient(calendar.connection)
    try:
        current = client.get_event(calendar.provider_calendar_id, event_id)
    except CalendarProviderError as exc:
        if exc.status not in {404, 410}:
            raise
        current = None

    if block.status == FocusBlock.STATUS_CANCELLED:
        if current is None or current.get("status") == "cancelled":
            if link:
                link.status = FocusBlockCalendarLink.STATUS_DISABLED
                link.save(update_fields=["status", "updated_at"])
            return "deleted"
        if not _event_matches_block(current, block):
            _open_case(calendar, kind=CalendarReconciliationCase.KIND_AMBIGUOUS_LINK, link=link,
                       block=block, external_event_id=event_id, external_etag=current.get("etag", ""))
            return "ambiguous"
        try:
            client.delete_event(calendar.provider_calendar_id, event_id, etag=str(current.get("etag", "")))
        except CalendarProviderError as exc:
            if exc.status in {404, 410}:
                pass
            elif exc.status == 412:
                raise CalendarProviderError("delete_etag_changed", 412, retryable=True) from exc
            else:
                raise
        if link:
            link.status = FocusBlockCalendarLink.STATUS_DISABLED
            link.provider_etag = str(current.get("etag", ""))[:255]
            link.save(update_fields=["status", "provider_etag", "updated_at"])
        return "deleted"

    if current is None and link:
        # A previously linked event that vanished externally must never be silently
        # recreated. Reconciliation records it as an unscheduled block instead.
        _apply_external_event(calendar, {"id": event_id, "status": "cancelled"})
        return "externally_deleted"

    if current is None:
        # Always GET the deterministic event ID before create/retry. A timeout after insert
        # is therefore reconciled, and a racing insert is followed by a GET on 409.
        try:
            current = client.insert_event(calendar.provider_calendar_id, _event_body(block, event_id))
        except CalendarProviderError as exc:
            if exc.status not in {409, 500, 502, 503, 504} and not exc.retryable:
                raise
            try:
                current = client.get_event(calendar.provider_calendar_id, event_id)
            except CalendarProviderError as get_error:
                if get_error.status == 404:
                    raise exc
                raise
    if not _event_matches_block(current, block):
        _open_case(calendar, kind=CalendarReconciliationCase.KIND_AMBIGUOUS_LINK,
                   link=link, block=block, external_event_id=event_id, external_etag=current.get("etag", ""))
        return "ambiguous"

    if link is None:
        _save_link(calendar, block, current)
        return "created"
    parsed = _event_times(current, block.timezone_name)
    if parsed is None:
        _open_case(calendar, kind=CalendarReconciliationCase.KIND_SIMULTANEOUS_EDIT,
                   link=link, external_etag=current.get("etag", ""))
        return "conflict"
    external_start, external_end, _ = parsed
    if block.sync_version != link.synced_block_version and _event_confirms_write(
        current, block, external_start, external_end,
    ):
        _save_link(calendar, block, current)
        return "updated"
    if external_start != link.provider_start_at or external_end != link.provider_end_at:
        if block.sync_version == link.synced_block_version and not _overlapping_block(block, external_start, external_end):
            _apply_external_event(calendar, current)
            return "external_move_accepted"
        _open_case(
            calendar,
            kind=CalendarReconciliationCase.KIND_SIMULTANEOUS_EDIT,
            link=link,
            external_start=external_start,
            external_end=external_end,
            external_etag=current.get("etag", ""),
        )
        return "conflict"
    if block.sync_version == link.synced_block_version:
        return "current"
    body = _event_body(block, event_id)
    private = (current.get("extendedProperties") or {}).get("private") or {}
    try:
        updated = client.patch_event(
            calendar.provider_calendar_id,
            event_id,
            etag=str(link.provider_etag),
            fields={
                "start": body["start"],
                "end": body["end"],
                "extendedProperties": {"private": {**private, EVENT_VERSION_KEY: str(block.sync_version)}},
            },
        )
    except CalendarProviderError as exc:
        if exc.status != 412:
            raise
        latest = client.get_event(calendar.provider_calendar_id, event_id)
        _apply_external_event(calendar, latest)
        return "conflict"
    _save_link(calendar, block, updated)
    return "updated"


def reconcile_planner_calendar(planner_calendar_id: str, workspace_id: str) -> int:
    calendar = PlannerCalendar.objects.select_related("workspace", "connection").filter(
        pk=planner_calendar_id, workspace_id=workspace_id, status=PlannerCalendar.STATUS_READY,
        mirror_enabled=True,
    ).first()
    if calendar is None or not mirroring_enabled(calendar.workspace):
        return 0
    now = timezone.now()
    with transaction.atomic():
        current = PlannerCalendar.objects.select_for_update().get(pk=calendar.pk)
        if current.lease_until and current.lease_until > now:
            return 0
        current.lease_until = now + timedelta(minutes=2)
        current.save(update_fields=["lease_until", "updated_at"])
        sync_token, page_token, full_sync = current.sync_token, current.page_token, current.full_sync
    client = GoogleCalendarClient(calendar.connection)
    processed = 0
    pages = 0
    try:
        while pages < RECONCILE_MAX_PAGES:
            params = {"maxResults": 250, "showDeleted": "true", "fields": MIRROR_EVENT_FIELDS}
            if page_token:
                params["pageToken"] = page_token
            elif not full_sync and sync_token:
                params["syncToken"] = sync_token
            try:
                response = client.list_events(calendar.provider_calendar_id, params=params)
            except CalendarProviderError as exc:
                if exc.code == "sync_token_expired":
                    sync_token, page_token, full_sync = "", "", True
                    with transaction.atomic():
                        PlannerCalendar.objects.filter(pk=calendar.pk).update(
                            sync_token="", page_token="", full_sync=True, updated_at=timezone.now()
                        )
                    continue
                raise
            items = response.get("items", [])
            if not isinstance(items, list):
                raise CalendarProviderError("invalid_provider_response", retryable=True)
            with transaction.atomic():
                for event in items:
                    if isinstance(event, dict):
                        _apply_external_event(calendar, event)
                        processed += 1
                page_token = str(response.get("nextPageToken", "") or "")
                current = PlannerCalendar.objects.select_for_update().get(pk=calendar.pk)
                if page_token:
                    current.page_token = page_token
                    current.sync_token = sync_token
                    current.full_sync = full_sync
                else:
                    next_sync_token = str(response.get("nextSyncToken", "") or "")
                    if next_sync_token:
                        current.sync_token = next_sync_token
                        current.page_token = ""
                        current.full_sync = False
                    else:
                        current.full_sync = True
                    current.last_reconciled_at = timezone.now()
                    current.last_error_code = ""
                current.lease_until = None if not page_token else current.lease_until
                current.save(update_fields=[
                    "page_token", "sync_token", "full_sync", "last_reconciled_at",
                    "last_error_code", "lease_until", "updated_at",
                ])
            pages += 1
            if not page_token:
                break
    except CalendarProviderError as exc:
        PlannerCalendar.objects.filter(pk=calendar.pk).update(
            lease_until=None,
            last_error_code=exc.code[:48],
            updated_at=timezone.now(),
        )
        raise
    if pages >= RECONCILE_MAX_PAGES and page_token:
        PlannerCalendar.objects.filter(pk=calendar.pk).update(lease_until=None, updated_at=timezone.now())
    return processed


def ensure_calendar_watch(planner_calendar_id: str, workspace_id: str) -> str:
    calendar = PlannerCalendar.objects.select_related("workspace", "connection").filter(
        pk=planner_calendar_id, workspace_id=workspace_id, status=PlannerCalendar.STATUS_READY,
        mirror_enabled=True,
    ).first()
    webhook_base = str(getattr(settings, "CALENDAR_WEBHOOK_BASE_URL", "")).strip()
    if calendar is None or not mirroring_enabled(calendar.workspace) or not webhook_base.startswith("https://"):
        return "watch_unavailable"
    active = list(calendar.watch_channels.filter(active=True).order_by("-created_at"))
    if active and active[0].expires_at and active[0].expires_at > timezone.now() + WATCH_RENEW_BEFORE:
        return "watch_current"
    channel_id = uuid.uuid4()
    raw_token = secrets.token_urlsafe(32)
    channel = CalendarWatchChannel.objects.create(
        workspace_id=calendar.workspace_id,
        planner_calendar=calendar,
        channel_id=channel_id,
        channel_token_digest=hashlib.sha256(raw_token.encode("utf-8")).hexdigest(),
    )
    requested_expiration = timezone.now() + timedelta(days=6)
    try:
        payload = GoogleCalendarClient(calendar.connection).watch_events(
            calendar.provider_calendar_id,
            {
                "id": str(channel_id),
                "type": "web_hook",
                "address": f"{webhook_base}/api/calendar/google/mirror/webhook/",
                "token": raw_token,
                "expiration": int(requested_expiration.timestamp() * 1000),
            },
        )
    except CalendarProviderError:
        channel.active = False
        channel.save(update_fields=["active"])
        raise
    expiry_raw = payload.get("expiration")
    try:
        expiry = datetime.fromtimestamp(int(expiry_raw) / 1000, tz=dt_timezone.utc) if expiry_raw else requested_expiration
    except (ValueError, TypeError, OSError):
        expiry = requested_expiration
    channel.resource_id = str(payload.get("resourceId", ""))[:255]
    channel.expires_at = expiry
    channel.save(update_fields=["resource_id", "expires_at"])
    old = CalendarWatchChannel.objects.filter(planner_calendar=calendar, active=True).exclude(pk=channel.pk)
    for previous in old:
        if previous.resource_id:
            try:
                GoogleCalendarClient(calendar.connection).stop_watch(str(previous.channel_id), previous.resource_id)
            except CalendarProviderError:
                pass
        previous.active = False
        previous.save(update_fields=["active"])
    return "watch_registered"


def accept_calendar_notification(headers) -> bool:
    with database_context(staff=True):
        return _accept_calendar_notification(headers)


def _accept_calendar_notification(headers) -> bool:
    raw_id = headers.get("X-Goog-Channel-ID", "")
    raw_token = headers.get("X-Goog-Channel-Token", "")
    resource_id = headers.get("X-Goog-Resource-ID", "")
    state = headers.get("X-Goog-Resource-State", "")
    try:
        channel_id = uuid.UUID(raw_id)
    except (TypeError, ValueError, AttributeError):
        return False
    if not raw_token or not resource_id or state not in {"sync", "exists", "not_exists"}:
        return False
    digest = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    with transaction.atomic():
        channel = CalendarWatchChannel.objects.select_for_update().select_related(
            "planner_calendar__workspace"
        ).filter(channel_id=channel_id, active=True).first()
        if channel is None or not hmac.compare_digest(channel.channel_token_digest, digest):
            return False
        if channel.resource_id and not hmac.compare_digest(channel.resource_id, str(resource_id)):
            return False
        try:
            message_number = int(headers.get("X-Goog-Message-Number", "0"))
        except (TypeError, ValueError):
            return False
        if message_number <= 0:
            return False
        if not channel.resource_id:
            channel.resource_id = str(resource_id)[:255]
        if message_number <= channel.last_message_number:
            channel.save(update_fields=["resource_id"])
            return True
        channel.last_message_number = message_number
        channel.save(update_fields=["resource_id", "last_message_number"])
        calendar = channel.planner_calendar
        if mirroring_enabled(calendar.workspace) and calendar.mirror_enabled:
            _queue_event(
                calendar.workspace,
                "calendar_mirror_reconcile_requested",
                calendar.pk,
                {"workspace_id": str(calendar.workspace_id), "planner_calendar_id": str(calendar.pk)},
            )
        return True


def schedule_calendar_mirror_work() -> int:
    """Poll as a backstop for dropped/out-of-order Google change notifications."""
    queued = 0
    with database_context(staff=True):
        ids = list(PlannerCalendar.objects.filter(
            status=PlannerCalendar.STATUS_READY, mirror_enabled=True,
            workspace__feature_flags__key="calendar_mirroring",
            workspace__feature_flags__enabled=True,
        ).values_list("pk", "workspace_id", "workspace__owner_id")[:500])
        # Evaluate flags individually because a workspace can have multiple feature rows.
        for calendar_id, workspace_id, owner_id in ids:
            if not owner_id:
                continue
            with database_context(user_id=owner_id):
                calendar = PlannerCalendar.objects.filter(
                    pk=calendar_id, workspace_id=workspace_id
                ).select_related("workspace").first()
                if not calendar or not mirroring_enabled(calendar.workspace):
                    continue
                stale_blocks = FocusBlock.objects.filter(workspace_id=workspace_id).filter(
                    Q(
                        status__in=[FocusBlock.STATUS_PLANNED, FocusBlock.STATUS_ELAPSED_UNCONFIRMED],
                    ) & (
                        Q(calendar_link__isnull=True)
                        | Q(
                            calendar_link__status=FocusBlockCalendarLink.STATUS_ACTIVE,
                            sync_version__gt=F("calendar_link__synced_block_version"),
                        )
                    )
                    | Q(
                        status=FocusBlock.STATUS_CANCELLED,
                        calendar_link__status=FocusBlockCalendarLink.STATUS_ACTIVE,
                    )
                ).exclude(calendar_reconciliation_cases__status=CalendarReconciliationCase.STATUS_OPEN).order_by("pk")[:100]
                for block in stale_blocks:
                    dead = OutboxEvent.objects.filter(
                        workspace_id=workspace_id,
                        event_type="calendar_mirror_requested",
                        aggregate_id=block.pk,
                        status=OutboxEvent.STATUS_DEAD,
                    )
                    if block.status == FocusBlock.STATUS_CANCELLED:
                        dead = dead.filter(available_at__gt=timezone.now() - timedelta(minutes=30))
                    if dead.exists():
                        continue
                    queue_focus_block_mirror(block)
                    queued += 1
                if not calendar.last_reconciled_at or calendar.last_reconciled_at <= timezone.now() - timedelta(minutes=5):
                    _queue_event(
                        calendar.workspace,
                        "calendar_mirror_reconcile_requested",
                        calendar.pk,
                        {"workspace_id": str(workspace_id), "planner_calendar_id": str(calendar.pk)},
                    )
                    queued += 1
                active = calendar.watch_channels.filter(active=True).order_by("-created_at").first()
                if active is None or not active.expires_at or active.expires_at <= timezone.now() + WATCH_RENEW_BEFORE:
                    _queue_event(
                        calendar.workspace,
                        "calendar_watch_renew_requested",
                        calendar.pk,
                        {"workspace_id": str(workspace_id), "planner_calendar_id": str(calendar.pk)},
                    )
    return queued


def resolve_reconciliation_case(workspace: Workspace, user, case_id: str, choice: str) -> CalendarReconciliationCase:
    case = CalendarReconciliationCase.objects.select_related(
        "planner_calendar__connection", "link__focus_block", "focus_block"
    ).filter(workspace=workspace, pk=case_id, status=CalendarReconciliationCase.STATUS_OPEN).first()
    if case is None:
        case = CalendarReconciliationCase.objects.filter(
            workspace=workspace, pk=case_id, status=CalendarReconciliationCase.STATUS_RESOLVED,
            resolution=choice,
        ).first()
        if case:
            return case
        raise CalendarProviderError("reconciliation_case_unavailable")
    block_id = case.focus_block_id or (case.link.focus_block_id if case.link_id else None)
    block = FocusBlock.objects.filter(workspace=workspace, pk=block_id).first() if block_id else None
    if case.kind == CalendarReconciliationCase.KIND_AMBIGUOUS_LINK:
        if choice not in {"link", "ignore"}:
            raise CalendarProviderError("resolution_invalid")
        if choice == "ignore":
            with transaction.atomic():
                locked = CalendarReconciliationCase.objects.select_for_update().filter(
                    pk=case.pk, workspace=workspace, status=CalendarReconciliationCase.STATUS_OPEN
                ).first()
                if locked is None:
                    raise CalendarProviderError("reconciliation_case_unavailable")
                locked.status = CalendarReconciliationCase.STATUS_RESOLVED
                locked.resolution = choice
                locked.resolved_by = user
                locked.resolved_at = timezone.now()
                locked.save(update_fields=["status", "resolution", "resolved_by", "resolved_at"])
                return locked
        if block is None or not case.external_event_id:
            raise CalendarProviderError("reconciliation_case_unavailable")
        remote = GoogleCalendarClient(case.planner_calendar.connection).get_event(
            case.planner_calendar.provider_calendar_id, case.external_event_id
        )
        if not _event_matches_block(remote, block):
            raise CalendarProviderError("reconciliation_case_stale")
        parsed = _event_times(remote, block.timezone_name)
        if parsed is None:
            raise CalendarProviderError("reconciliation_event_invalid")
        with transaction.atomic():
            locked = CalendarReconciliationCase.objects.select_for_update().filter(
                pk=case.pk, workspace=workspace, status=CalendarReconciliationCase.STATUS_OPEN
            ).first()
            current_block = FocusBlock.objects.select_for_update().filter(
                pk=block.pk, workspace=workspace
            ).first()
            if locked is None or current_block is None or current_block.sync_version != case.local_block_version:
                raise CalendarProviderError("reconciliation_case_stale")
            if FocusBlockCalendarLink.objects.filter(focus_block=current_block).exists():
                raise CalendarProviderError("reconciliation_case_stale")
            start_at, end_at, _tz_name = parsed
            if _overlapping_block(current_block, start_at, end_at):
                raise CalendarProviderError("focus_block_overlap")
            link = FocusBlockCalendarLink.objects.create(
                workspace=workspace,
                planner_calendar=case.planner_calendar,
                focus_block=current_block,
                provider_event_id=case.external_event_id,
                provider_etag=str(remote.get("etag", ""))[:255],
                provider_start_at=start_at,
                provider_end_at=end_at,
                synced_block_version=current_block.sync_version,
            )
            locked.link = link
            locked.status = CalendarReconciliationCase.STATUS_RESOLVED
            locked.resolution = choice
            locked.resolved_by = user
            locked.resolved_at = timezone.now()
            locked.save(update_fields=["link", "status", "resolution", "resolved_by", "resolved_at"])
            return locked

    if case.kind != CalendarReconciliationCase.KIND_SIMULTANEOUS_EDIT or choice not in {"keep_local", "accept_external"}:
        raise CalendarProviderError("resolution_invalid")
    if block is None or case.link_id is None:
        raise CalendarProviderError("reconciliation_case_unavailable")
    try:
        remote = GoogleCalendarClient(case.planner_calendar.connection).get_event(
            case.planner_calendar.provider_calendar_id, case.link.provider_event_id
        )
    except CalendarProviderError as exc:
        if exc.status == 404:
            raise CalendarProviderError("reconciliation_case_stale", 409) from exc
        raise
    if str(remote.get("etag", "")) != case.external_etag:
        raise CalendarProviderError("reconciliation_case_stale", 409)
    parsed = _event_times(remote, block.timezone_name)
    if parsed is None:
        raise CalendarProviderError("reconciliation_event_invalid")
    external_start, external_end, external_timezone = parsed
    with transaction.atomic():
        locked = CalendarReconciliationCase.objects.select_for_update().filter(
            pk=case.pk, workspace=workspace, status=CalendarReconciliationCase.STATUS_OPEN
        ).first()
        current_block = FocusBlock.objects.select_for_update().filter(
            pk=block.pk, workspace=workspace
        ).first()
        link = FocusBlockCalendarLink.objects.select_for_update().filter(
            pk=case.link_id, workspace=workspace
        ).first()
        if (
            locked is None or current_block is None or link is None
            or current_block.sync_version != case.local_block_version
            or link.status != FocusBlockCalendarLink.STATUS_ACTIVE
        ):
            raise CalendarProviderError("reconciliation_case_stale", 409)
        if choice == "accept_external":
            if _overlapping_block(current_block, external_start, external_end):
                raise CalendarProviderError("focus_block_overlap", 409)
            current_block.scheduled_start = external_start
            current_block.scheduled_end = external_end
            try:
                ZoneInfo(external_timezone)
                current_block.timezone_name = external_timezone
            except (ZoneInfoNotFoundError, TypeError):
                pass
            current_block.sync_version += 1
            current_block.save(update_fields=[
                "scheduled_start", "scheduled_end", "timezone_name", "sync_version", "updated_at"
            ])
            link.synced_block_version = current_block.sync_version
        link.provider_start_at = external_start
        link.provider_end_at = external_end
        link.provider_etag = str(remote.get("etag", ""))[:255]
        link.save(update_fields=[
            "provider_start_at", "provider_end_at", "provider_etag", "synced_block_version", "updated_at"
        ])
        if choice == "keep_local":
            queue_focus_block_mirror(current_block)
        locked.status = CalendarReconciliationCase.STATUS_RESOLVED
        locked.resolution = choice
        locked.resolved_by = user
        locked.resolved_at = timezone.now()
        locked.save(update_fields=["status", "resolution", "resolved_by", "resolved_at"])
        return locked


def process_mirror_outbox(event_id: str, workspace_id: str) -> str:
    event = OutboxEvent.objects.filter(pk=event_id, workspace_id=workspace_id).first()
    if event is None or event.status != OutboxEvent.STATUS_PENDING:
        return "missing"
    payload = event.payload if isinstance(event.payload, dict) else {}
    if str(payload.get("workspace_id")) != str(workspace_id):
        raise CalendarProviderError("invalid_outbox_payload")
    target = str(payload.get("focus_block_id") or payload.get("planner_calendar_id") or "")
    if not target:
        raise CalendarProviderError("invalid_outbox_payload")
    if event.event_type == "calendar_mirror_requested":
        return mirror_focus_block(target, workspace_id)
    if event.event_type == "planner_calendar_create_requested":
        return create_planner_calendar(target, workspace_id)
    if event.event_type == "calendar_mirror_reconcile_requested":
        reconcile_planner_calendar(target, workspace_id)
        return "reconciled"
    if event.event_type == "calendar_watch_renew_requested":
        return ensure_calendar_watch(target, workspace_id)
    raise CalendarProviderError("invalid_outbox_event")


def mark_mirror_error(planner_calendar_id: str, workspace_id: str, code: str) -> None:
    PlannerCalendar.objects.filter(pk=planner_calendar_id, workspace_id=workspace_id).update(
        last_error_code=code[:48], updated_at=timezone.now()
    )
    if code == "reauthorization_required":
        CalendarConnection.objects.filter(workspace_id=workspace_id).update(
            status=CalendarConnection.STATUS_NEEDS_REAUTH,
            last_error_code=code[:48],
            updated_at=timezone.now(),
        )
