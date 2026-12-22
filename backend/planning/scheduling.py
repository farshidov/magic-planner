"""Deterministic, user-confirmed weekly scheduling over fresh calendar shadows."""

from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, time, timedelta, timezone as dt_timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from accounts.models import Profile
from analytics.flags import is_feature_enabled
from calendar_sync.models import (
    CalendarConnection,
    ExternalCalendar,
    PlannerCalendar,
)
from calendar_sync.services import merged_busy_periods
from execution.models import FocusBlock
from graph.models import WorkItem, Workspace
from jobs.models import OutboxEvent

from .models import (
    PrimaryFocusAssignment,
    ScheduleProposal,
    SchedulingPreference,
    StrategicCommitment,
)
from .recommendations import _inside_focus, choose_must_win, eligible_strategic_tasks, rank_must_win_candidates


class SchedulingError(Exception):
    def __init__(self, code: str, detail: str, status_code: int = 409):
        self.code = code
        self.detail = detail
        self.status_code = status_code
        super().__init__(detail)


def scheduling_enabled(workspace) -> bool:
    return all(
        is_feature_enabled(workspace, key)
        for key in ("weekly_planning", "calendar_sync", "calendar_mirroring", "confirmed_scheduling")
    )


def _zone(workspace) -> ZoneInfo:
    value = Profile.objects.filter(user_id=workspace.owner_id).values_list("timezone", flat=True).first()
    try:
        return ZoneInfo(value or settings.TIME_ZONE)
    except (ZoneInfoNotFoundError, TypeError):
        return ZoneInfo(settings.TIME_ZONE)


def preference_data(preference: SchedulingPreference | None) -> dict:
    if preference is None:
        return {
            "working_windows": [],
            "protected_windows": [],
            "minimum_focus_minutes": 30,
            "weekly_focus_days": 4,
        }
    return {
        "working_windows": preference.working_windows,
        "protected_windows": preference.protected_windows,
        "minimum_focus_minutes": preference.minimum_focus_minutes,
        "weekly_focus_days": preference.weekly_focus_days,
    }


def set_scheduling_preferences(workspace: Workspace, values: dict) -> SchedulingPreference:
    with transaction.atomic():
        Workspace.objects.select_for_update().get(pk=workspace.pk)
        row, _ = SchedulingPreference.objects.update_or_create(
            workspace=workspace,
            defaults={
                "working_windows": [
                    {**window, "start": window["start"].strftime("%H:%M"), "end": window["end"].strftime("%H:%M")}
                    for window in values["working_windows"]
                ],
                "protected_windows": [
                    {**window, "start": window["start"].strftime("%H:%M"), "end": window["end"].strftime("%H:%M")}
                    for window in values["protected_windows"]
                ],
                "minimum_focus_minutes": values["minimum_focus_minutes"],
                "weekly_focus_days": values["weekly_focus_days"],
            },
        )
        ScheduleProposal.objects.filter(
            workspace=workspace, status=ScheduleProposal.STATUS_PENDING
        ).update(status=ScheduleProposal.STATUS_EXPIRED, updated_at=timezone.now())
        return row


def _week_bounds(week_start: date, zone: ZoneInfo) -> tuple[datetime, datetime]:
    start = datetime.combine(week_start, time.min, tzinfo=zone)
    end = datetime.combine(week_start + timedelta(days=7), time.min, tzinfo=zone)
    return start.astimezone(dt_timezone.utc), end.astimezone(dt_timezone.utc)


def _window_interval(day: date, window: dict, zone: ZoneInfo) -> tuple[datetime, datetime]:
    start_wall = datetime.combine(day, time.fromisoformat(window["start"]))
    end_wall = datetime.combine(day, time.fromisoformat(window["end"]))
    start = start_wall.replace(tzinfo=zone, fold=0)
    end = end_wall.replace(tzinfo=zone, fold=0)
    # Refuse DST gaps rather than letting Python silently normalize nonexistent times.
    if start.astimezone(dt_timezone.utc).astimezone(zone).replace(tzinfo=None) != start_wall:
        raise SchedulingError("schedule_timezone_gap", "این بازه با تغییر ساعت رسمی تداخل دارد؛ ساعت دیگری انتخاب کنید.")
    if end.astimezone(dt_timezone.utc).astimezone(zone).replace(tzinfo=None) != end_wall:
        raise SchedulingError("schedule_timezone_gap", "این بازه با تغییر ساعت رسمی تداخل دارد؛ ساعت دیگری انتخاب کنید.")
    return start.astimezone(dt_timezone.utc), end.astimezone(dt_timezone.utc)


def _ready_calendar_state(workspace, start_at: datetime, end_at: datetime) -> dict:
    calendars = list(
        ExternalCalendar.objects.filter(
            workspace=workspace,
            active=True,
            selected=True,
            connection__status=CalendarConnection.STATUS_CONNECTED,
        ).select_related("connection", "sync_cursor")
    )
    now = timezone.now()
    cutoff = now - timedelta(seconds=settings.CALENDAR_SYNC_MAX_STALENESS_SECONDS)
    if not calendars:
        raise SchedulingError("calendar_availability_missing", "برای زمان‌بندی، یک تقویم کاری را وصل و انتخاب کنید.")
    for calendar in calendars:
        cursor = getattr(calendar, "sync_cursor", None)
        if (
            calendar.sync_status != ExternalCalendar.SYNC_READY
            or cursor is None
            or cursor.last_synced_at is None
            or cursor.last_synced_at < cutoff
            or not cursor.sync_token
        ):
            raise SchedulingError("calendar_availability_stale", "دادهٔ تقویم تازه نیست؛ همگام‌سازی را کامل کنید و دوباره تلاش کنید.")
    busy = merged_busy_periods(workspace=workspace, start_at=start_at, end_at=end_at)
    cursors = []
    for calendar in calendars:
        cursor = calendar.sync_cursor
        cursors.append({
            "calendar": str(calendar.pk),
            "sync_at": cursor.last_synced_at.isoformat(),
            "token_hash": hashlib.sha256(cursor.sync_token.encode()).hexdigest(),
        })
    return {"busy_periods": busy, "calendar_count": len(calendars), "cursors": cursors}


def _periods_as_datetime(rows: list[dict]) -> list[tuple[datetime, datetime]]:
    return [
        (datetime.fromisoformat(row["start"].replace("Z", "+00:00")), datetime.fromisoformat(row["end"].replace("Z", "+00:00")))
        for row in rows
    ]


def _merge_periods(rows: list[tuple[datetime, datetime]]) -> list[tuple[datetime, datetime]]:
    result: list[list[datetime]] = []
    for start, end in sorted(rows):
        if result and start <= result[-1][1]:
            result[-1][1] = max(result[-1][1], end)
        else:
            result.append([start, end])
    return [(start, end) for start, end in result]


def _ceil_minute(moment: datetime) -> datetime:
    minute = moment.replace(second=0, microsecond=0)
    return minute + timedelta(minutes=1) if minute < moment else minute


def _free_slot(windows, busy, duration_minutes: int):
    duration = timedelta(minutes=duration_minutes)
    free_segments = []
    for window_start, window_end in windows:
        candidate = window_start
        for busy_start, busy_end in _merge_periods(busy):
            if busy_end <= candidate or busy_start >= window_end:
                continue
            if busy_start > candidate:
                free_segments.append((candidate, min(busy_start, window_end)))
            candidate = max(candidate, _ceil_minute(busy_end))
            if candidate >= window_end:
                break
        if candidate < window_end:
            free_segments.append((candidate, window_end))
    # Prefer the largest uninterrupted slot, then schedule earlier when equal.
    eligible = [pair for pair in free_segments if pair[1] - pair[0] >= duration]
    if not eligible:
        return None
    start, _ = min(eligible, key=lambda pair: (-(pair[1] - pair[0]).total_seconds(), pair[0]))
    return start, start + duration


def _current_commitment(workspace, day):
    return (
        StrategicCommitment.objects.filter(
            workspace=workspace,
            date=day,
            status__in=[StrategicCommitment.STATUS_PLANNED, StrategicCommitment.STATUS_ACTIVE],
        ).select_related("task").first()
    )


def _eligible_task(workspace, task_id, day):
    task = WorkItem.objects.filter(
        workspace=workspace,
        pk=task_id,
        okr_level=WorkItem.OKR_TASK,
        status__in=WorkItem.STATUS_ACTIVE,
    ).select_related("parent__parent__parent").first()
    if task is None or task.due_on and task.due_on < day or task.defer_on and task.defer_on > day:
        return None
    return task if task in eligible_strategic_tasks(workspace, day) else None


def _task_snapshot(task):
    return {
        "id": str(task.pk),
        "title": task.title,
        "updated_at": task.updated_at.isoformat(),
        "due_on": task.due_on.isoformat() if task.due_on else None,
        "estimated_minutes": task.estimated_minutes,
    }


def _commitment_snapshot(workspace, week_start, week_end):
    return list(
        StrategicCommitment.objects.filter(
            workspace=workspace,
            date__gte=week_start,
            date__lt=week_end,
            status__in=[StrategicCommitment.STATUS_PLANNED, StrategicCommitment.STATUS_ACTIVE],
        ).order_by("date", "id").values("id", "date", "task_id", "status", "updated_at")
    )


def _fingerprint_with_commitments(*, availability, preferences, focus_blocks, task_snapshots, commitments):
    rows = [{
        "id": str(row["id"]),
        "date": row["date"].isoformat(),
        "task": str(row["task_id"]),
        "status": row["status"],
        "updated_at": row["updated_at"].isoformat(),
    } for row in commitments]
    body = {
        "calendar": availability["cursors"],
        "busy": availability["busy_periods"],
        "preferences": preferences,
        "focus_blocks": focus_blocks,
        "tasks": task_snapshots,
        "commitments": rows,
    }
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def create_schedule_proposal(workspace: Workspace, week_start: date) -> ScheduleProposal:
    zone = _zone(workspace)
    now = timezone.now()
    today = timezone.localdate(now, zone)
    earliest_start = _ceil_minute(now)
    current_week_start = today - timedelta(days=(today.isoweekday() - 6) % 7)
    if week_start.isoweekday() != 6 or week_start < current_week_start or week_start > current_week_start + timedelta(days=28):
        raise SchedulingError("schedule_week_invalid", "هفته باید از شنبهٔ جاری تا چهار هفتهٔ آینده انتخاب شود.", 400)
    if not scheduling_enabled(workspace):
        raise SchedulingError("feature_not_enabled", "زمان‌بندی تأییدی هنوز فعال نیست.", 404)
    prefs = SchedulingPreference.objects.filter(workspace=workspace).first()
    if prefs is None or not prefs.working_windows:
        raise SchedulingError("schedule_windows_missing", "ابتدا ساعت‌های کاری خود را در همین صفحه تنظیم کنید.", 409)
    planner_calendar = PlannerCalendar.objects.filter(
        workspace=workspace,
        status=PlannerCalendar.STATUS_READY,
        mirror_enabled=True,
        connection__status=CalendarConnection.STATUS_CONNECTED,
    ).first()
    if planner_calendar is None:
        raise SchedulingError("calendar_mirroring_unavailable", "برای ثبت برنامه، تقویم شخصی Planner را در تنظیمات تقویم آماده کنید.", 409)

    week_start_utc, week_end_utc = _week_bounds(week_start, zone)
    availability = _ready_calendar_state(workspace, week_start_utc, week_end_utc)
    preference = preference_data(prefs)
    external_busy = _periods_as_datetime(availability["busy_periods"])
    internal_blocks = list(
        FocusBlock.objects.filter(
            workspace=workspace,
            status=FocusBlock.STATUS_PLANNED,
            scheduled_start__lt=week_end_utc,
            scheduled_end__gt=week_start_utc,
        ).order_by("scheduled_start").values("id", "task_id", "task__title", "scheduled_start", "scheduled_end", "sync_version")
    )
    internal_periods = [(row["scheduled_start"], row["scheduled_end"]) for row in internal_blocks]
    focus_snapshot = [{
        "id": str(row["id"]),
        "task": str(row["task_id"]),
        "start": row["scheduled_start"].isoformat(),
        "end": row["scheduled_end"].isoformat(),
        "version": row["sync_version"],
    } for row in internal_blocks]
    commitment_snapshot = _commitment_snapshot(workspace, week_start, week_start + timedelta(days=7))
    all_busy = [*external_busy, *internal_periods]

    weekdays = {int(row["weekday"]) for row in preference["working_windows"]}
    proposed_items = []
    no_capacity_days = []
    chosen_tasks: set[str] = set()
    reserved_tasks = {str(row["task_id"]) for row in commitment_snapshot}
    scheduled_days = 0
    candidate_map = {}
    task_revisions = {}

    for offset in range(7):
        day = week_start + timedelta(days=offset)
        if day < today or day.isoweekday() not in weekdays:
            continue
        current = _current_commitment(workspace, day)
        if current is None and scheduled_days >= preference["weekly_focus_days"]:
            continue
        if current is not None:
            scheduled_days += 1
        windows = [
            _window_interval(day, row, zone)
            for row in preference["working_windows"]
            if row["weekday"] == day.isoweekday()
        ]
        windows = [(max(start, earliest_start), end) for start, end in windows if end > earliest_start]
        protected = [
            _window_interval(day, row, zone)
            for row in preference["protected_windows"]
            if row["weekday"] == day.isoweekday()
        ]
        if current is not None:
            existing_block = FocusBlock.objects.filter(
                workspace=workspace,
                strategic_commitment=current,
                status=FocusBlock.STATUS_PLANNED,
            ).first()
            if existing_block:
                continue
            ranked = [current.task]
        else:
            ranked, _ = rank_must_win_candidates(workspace, day)
        selected = None
        slot = None
        for task in ranked:
            task_key = str(task.pk)
            if task_key in chosen_tasks or (current is None and task_key in reserved_tasks) or task.due_on and task.due_on < day or task.defer_on and task.defer_on > day:
                continue
            if task.estimated_minutes is not None and task.estimated_minutes < preference["minimum_focus_minutes"]:
                continue
            duration = min(task.estimated_minutes or preference["minimum_focus_minutes"], 180)
            slot = _free_slot(windows, [*all_busy, *protected], duration)
            if slot:
                selected = task
                break
        if selected is None or slot is None:
            no_capacity_days.append(day.isoformat())
            continue
        if current is None:
            scheduled_days += 1
        chosen_tasks.add(str(selected.pk))
        snapshot = _task_snapshot(selected)
        candidate_map[str(selected.pk)] = snapshot
        task_revisions[str(selected.pk)] = snapshot["updated_at"]
        for ranked_task in ranked:
            candidate_map.setdefault(str(ranked_task.pk), _task_snapshot(ranked_task))
            task_revisions.setdefault(str(ranked_task.pk), ranked_task.updated_at.isoformat())
        start_at, end_at = slot
        all_busy.append(slot)
        current = current if current and current.task_id == selected.pk else None
        proposed_items.append({
            "task_id": str(selected.pk),
            "date": day.isoformat(),
            "start": timezone.localtime(start_at, zone).strftime("%H:%M"),
            "duration_minutes": int((end_at - start_at).total_seconds() // 60),
            "task_revision": selected.updated_at.isoformat(),
            "estimated_minutes": selected.estimated_minutes,
            "commitment_id": str(current.pk) if current else None,
            "reason_codes": ["existing_commitment"] if current else [],
        })

    # Include valid alternatives even when a day already has an existing plan.
    for offset in range(7):
        day = week_start + timedelta(days=offset)
        if day < today or day.isoweekday() not in weekdays:
            continue
        ranked, _ = rank_must_win_candidates(workspace, day)
        for task in ranked:
            task_id = str(task.pk)
            candidate_map.setdefault(task_id, _task_snapshot(task))
            task_revisions.setdefault(task_id, task.updated_at.isoformat())

    task_snapshots = [candidate_map[key] for key in sorted(candidate_map)]
    fingerprint = _fingerprint_with_commitments(
        availability=availability,
        preferences=preference,
        focus_blocks=focus_snapshot,
        task_snapshots=task_snapshots,
        commitments=commitment_snapshot,
    )
    payload = {
        "week_start": week_start.isoformat(),
        "week_end": (week_start + timedelta(days=6)).isoformat(),
        "timezone": zone.key,
        "availability": {
            "calendar_count": availability["calendar_count"],
            "last_synced_at": min(row["sync_at"] for row in availability["cursors"]),
        },
        "preferences": {
            "minimum_focus_minutes": preference["minimum_focus_minutes"],
            "weekly_focus_days": preference["weekly_focus_days"],
            "working_windows": preference["working_windows"],
        },
        "items": proposed_items,
        "existing_blocks": [
            {
                "id": str(row["id"]),
                "task_id": str(row["task_id"]),
                "title": row["task__title"],
                "start": timezone.localtime(row["scheduled_start"], zone).isoformat(),
                "end": timezone.localtime(row["scheduled_end"], zone).isoformat(),
            }
            for row in internal_blocks
        ],
        "candidate_tasks": task_snapshots,
        "no_capacity_days": no_capacity_days,
        "status": "ready" if proposed_items else "no_capacity",
    }
    proposal = ScheduleProposal.objects.create(
        workspace=workspace,
        week_start=week_start,
        timezone_name=zone.key,
        proposal_data=payload,
        availability_fingerprint=fingerprint,
        expires_at=timezone.now() + timedelta(minutes=30),
    )
    from analytics.events import record_product_event

    record_product_event(
        workspace,
        "schedule_proposed",
        event_key=f"schedule_proposed:{proposal.pk}",
        entity_type="schedule_proposal",
        entity_id=proposal.pk,
        properties={"count": len(proposed_items), "feature_key": "confirmed_scheduling"},
    )
    return proposal


def _all_current_snapshot(workspace, proposal: ScheduleProposal):
    zone = ZoneInfo(proposal.timezone_name)
    if _zone(workspace).key != zone.key:
        raise SchedulingError("schedule_timezone_changed", "منطقهٔ زمانی تغییر کرده است؛ برنامه را دوباره بسازید.")
    week_start_utc, week_end_utc = _week_bounds(proposal.week_start, zone)
    availability = _ready_calendar_state(workspace, week_start_utc, week_end_utc)
    prefs = SchedulingPreference.objects.filter(workspace=workspace).first()
    if prefs is None:
        raise SchedulingError("schedule_preferences_changed", "تنظیمات ساعت کاری تغییر کرده است؛ برنامه را دوباره بسازید.")
    focus_blocks = list(
        FocusBlock.objects.filter(
            workspace=workspace,
            status=FocusBlock.STATUS_PLANNED,
            scheduled_start__lt=week_end_utc,
            scheduled_end__gt=week_start_utc,
        ).order_by("scheduled_start").values("id", "task_id", "scheduled_start", "scheduled_end", "sync_version")
    )
    focus_snapshot = [{
        "id": str(row["id"]), "task": str(row["task_id"]), "start": row["scheduled_start"].isoformat(),
        "end": row["scheduled_end"].isoformat(), "version": row["sync_version"],
    } for row in focus_blocks]
    commitments = _commitment_snapshot(workspace, proposal.week_start, proposal.week_start + timedelta(days=7))
    candidate_ids = [str(row["id"]) for row in proposal.proposal_data.get("candidate_tasks", [])]
    tasks = WorkItem.objects.filter(workspace=workspace, pk__in=candidate_ids).order_by("id")
    snapshots = [_task_snapshot(row) for row in tasks]
    return _fingerprint_with_commitments(
        availability=availability,
        preferences=preference_data(prefs),
        focus_blocks=focus_snapshot,
        task_snapshots=snapshots,
        commitments=commitments,
    ), availability, prefs, focus_blocks


def _assert_mirror_ready(workspace):
    row = PlannerCalendar.objects.filter(
        workspace=workspace,
        status=PlannerCalendar.STATUS_READY,
        mirror_enabled=True,
        connection__status=CalendarConnection.STATUS_CONNECTED,
    ).first()
    if row is None:
        raise SchedulingError("calendar_mirroring_unavailable", "تقویم Planner برای ثبت همگام‌سازی آماده نیست.")


@transaction.atomic
def confirm_schedule_proposal(workspace: Workspace, proposal_id, items: list[dict], request=None):
    workspace = Workspace.objects.select_for_update().get(pk=workspace.pk)
    proposal = ScheduleProposal.objects.select_for_update().filter(
        workspace=workspace, pk=proposal_id
    ).first()
    if proposal is None:
        raise SchedulingError("schedule_proposal_unavailable", "این پیش‌نویس برنامه در دسترس نیست.", 404)
    if proposal.status != ScheduleProposal.STATUS_PENDING:
        raise SchedulingError("schedule_proposal_resolved", "این پیش‌نویس قبلاً تعیین تکلیف شده است.")
    if proposal.expires_at <= timezone.now():
        proposal.status = ScheduleProposal.STATUS_EXPIRED
        proposal.save(update_fields=["status", "updated_at"])
        raise SchedulingError("schedule_proposal_expired", "پیش‌نویس منقضی شده است؛ برنامه را دوباره بسازید.")
    if not scheduling_enabled(workspace):
        raise SchedulingError("feature_not_enabled", "زمان‌بندی تأییدی دیگر فعال نیست.", 404)
    if proposal.proposal_data.get("status") != "ready":
        raise SchedulingError("schedule_no_capacity", "در این هفته بازهٔ مناسبی برای تمرکز پیدا نشد.")
    _assert_mirror_ready(workspace)
    current_fingerprint, availability, prefs, current_blocks = _all_current_snapshot(workspace, proposal)
    if current_fingerprint != proposal.availability_fingerprint:
        raise SchedulingError("schedule_inputs_changed", "تقویم، ساعت کاری یا کارها از زمان تهیهٔ این برنامه تغییر کرده‌اند؛ دوباره برنامه‌ریزی کنید.")

    zone = ZoneInfo(proposal.timezone_name)
    now = timezone.now()
    today = timezone.localdate(now, zone)
    minimum = prefs.minimum_focus_minutes
    end_day = proposal.week_start + timedelta(days=7)
    candidate_snapshots = {
        str(row["id"]): row for row in proposal.proposal_data.get("candidate_tasks", [])
    }
    external_busy = _periods_as_datetime(availability["busy_periods"])
    planned_busy = [(row["scheduled_start"], row["scheduled_end"]) for row in current_blocks]
    accepted_periods: list[tuple[datetime, datetime]] = []
    used_tasks = set()
    used_days = set()
    prepared = []

    for entry in items:
        task_id = str(entry["task_id"])
        snapshot = candidate_snapshots.get(task_id)
        day = entry["date"]
        if snapshot is None or not proposal.week_start <= day < end_day or day < today:
            raise SchedulingError("schedule_item_invalid", "یکی از کارها یا روزهای انتخاب‌شده دیگر معتبر نیست.", 400)
        if task_id in used_tasks:
            raise SchedulingError("schedule_task_repeated", "هر کار فقط یک بار در این برنامه انتخاب می‌شود.", 400)
        if day in used_days:
            raise SchedulingError("schedule_day_repeated", "برای هر روز فقط یک تعهد انتخاب کنید.", 400)
        used_tasks.add(task_id)
        used_days.add(day)
        task = _eligible_task(workspace, task_id, day)
        if task is None or task.updated_at.isoformat() != snapshot["updated_at"]:
            raise SchedulingError("schedule_task_changed", "یکی از کارها تغییر کرده یا دیگر فعال نیست؛ برنامه را دوباره بسازید.")
        if task.estimated_minutes is not None and entry["duration_minutes"] > task.estimated_minutes:
            raise SchedulingError("schedule_estimate_exceeded", "زمان برنامه از برآورد این کار بیشتر است.", 400)
        if entry["duration_minutes"] < minimum:
            raise SchedulingError("schedule_duration_too_short", "زمان برنامه از حداقل بازهٔ تمرکز کمتر است.", 400)
        if task.due_on and task.due_on < day or task.defer_on and task.defer_on > day:
            raise SchedulingError("schedule_deadline_conflict", "روز انتخاب‌شده با موعد یا تعویق این کار سازگار نیست.", 409)

        working_windows = [row for row in prefs.working_windows if row["weekday"] == day.isoweekday()]
        start_wall = datetime.combine(day, entry["start"])
        end_wall = start_wall + timedelta(minutes=entry["duration_minutes"])
        if end_wall.date() != day:
            raise SchedulingError("schedule_window_crosses_midnight", "یک بازه نباید از نیمه‌شب عبور کند.", 400)
        start, _ = _window_interval(day, {"start": entry["start"].strftime("%H:%M"), "end": end_wall.strftime("%H:%M")}, zone)
        _, end = _window_interval(day, {"start": entry["start"].strftime("%H:%M"), "end": end_wall.strftime("%H:%M")}, zone)
        if start < now:
            raise SchedulingError("schedule_start_in_past", "زمان انتخاب‌شده گذشته است؛ ساعت دیگری انتخاب کنید.", 400)
        in_work_window = False
        for row in working_windows:
            window_start, window_end = _window_interval(day, row, zone)
            if window_start <= start and end <= window_end:
                in_work_window = True
                break
        if not in_work_window:
            raise SchedulingError("schedule_outside_working_window", "زمان انتخاب‌شده بیرون از ساعت کاری شماست.", 400)
        protected = [
            _window_interval(day, row, zone)
            for row in prefs.protected_windows if row["weekday"] == day.isoweekday()
        ]
        if any(start < busy_end and end > busy_start for busy_start, busy_end in [*external_busy, *planned_busy, *protected, *accepted_periods]):
            raise SchedulingError("schedule_overlap", "یکی از بازه‌ها با تقویم، زمان محافظت‌شده یا برنامهٔ دیگری هم‌پوشانی دارد.")
        commitment = None
        commitment_id = entry.get("commitment_id")
        if commitment_id:
            commitment = StrategicCommitment.objects.filter(
                workspace=workspace,
                pk=commitment_id,
                task=task,
                date=day,
                status__in=[StrategicCommitment.STATUS_PLANNED, StrategicCommitment.STATUS_ACTIVE],
            ).first()
            original = next((
                row for row in proposal.proposal_data.get("items", [])
                if row.get("commitment_id") == str(commitment_id)
            ), None)
            if commitment is None or original is None or original["date"] != day.isoformat() or original["task_id"] != task_id:
                raise SchedulingError("schedule_commitment_changed", "تعهد موجود تغییر کرده است؛ برنامه را دوباره بسازید.")
        elif StrategicCommitment.objects.filter(
            workspace=workspace,
            date=day,
            status__in=[StrategicCommitment.STATUS_PLANNED, StrategicCommitment.STATUS_ACTIVE],
        ).exists():
            raise SchedulingError("schedule_commitment_conflict", "برای یکی از روزها قبلاً تعهد اصلی ثبت شده است.")
        if StrategicCommitment.objects.filter(
            workspace=workspace,
            task=task,
            date__gte=proposal.week_start,
            date__lt=end_day,
            status__in=[StrategicCommitment.STATUS_PLANNED, StrategicCommitment.STATUS_ACTIVE],
        ).exclude(pk=commitment_id).exists():
            raise SchedulingError("schedule_task_already_committed", "این کار برای روز دیگری در همین هفته تعهد شده است.")
        accepted_periods.append((start, end))
        prepared.append({"task": task, "day": day, "start": start, "end": end, "commitment": commitment})

    if not prepared:
        raise SchedulingError("schedule_no_items", "برای ثبت، دست‌کم یک کار را در برنامه نگه دارید.", 400)

    # Check mirror state inside the same write transaction as commitments and blocks.
    _assert_mirror_ready(workspace)
    active_focus = PrimaryFocusAssignment.objects.filter(
        workspace=workspace, ended_at__isnull=True
    ).first()
    created = []
    from calendar_sync.mirror import queue_focus_block_mirror

    for row in prepared:
        commitment = row["commitment"] or StrategicCommitment.objects.create(
            workspace=workspace,
            date=row["day"],
            task=row["task"],
            primary_focus_assignment=active_focus if _inside_focus(row["task"], active_focus) else None,
            status=StrategicCommitment.STATUS_PLANNED,
            source=StrategicCommitment.SOURCE_WEEKLY_PLAN,
            planned_at=timezone.now(),
        )
        block = FocusBlock.objects.create(
            workspace=workspace,
            task=row["task"],
            strategic_commitment=commitment,
            scheduled_start=row["start"],
            scheduled_end=row["end"],
            timezone_name=proposal.timezone_name,
            status=FocusBlock.STATUS_PLANNED,
            source=FocusBlock.SOURCE_AUTO_SCHEDULE,
        )
        mirror_event = queue_focus_block_mirror(block)
        created.append({
            "commitment_id": str(commitment.pk),
            "focus_block_id": str(block.pk),
            "task_id": str(row["task"].pk),
            "date": row["day"].isoformat(),
            "start": row["start"].isoformat(),
            "end": row["end"].isoformat(),
            "calendar_sync": (
                "pending" if mirror_event and mirror_event.status == OutboxEvent.STATUS_PENDING
                else "synced" if mirror_event
                else "not_queued"
            ),
        })

    proposal.status = ScheduleProposal.STATUS_ACCEPTED
    proposal.accepted_at = timezone.now()
    proposal.proposal_data = {**proposal.proposal_data, "confirmed_items": created}
    proposal.save(update_fields=["status", "accepted_at", "proposal_data", "updated_at"])
    from analytics.events import record_product_event

    record_product_event(
        workspace,
        "schedule_confirmed",
        event_key=f"schedule_confirmed:{proposal.pk}",
        entity_type="schedule_proposal",
        entity_id=proposal.pk,
        properties={"count": len(created), "feature_key": "confirmed_scheduling"},
        request=request,
    )
    return {"proposal_id": str(proposal.pk), "items": created, "created_count": len(created)}
