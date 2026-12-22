"""One counting path for every number the app shows about the user's own work.

Today's ring, both calendar views, the weekly review and the night push all read
these functions, so the same day never shows two different counts.

Definitions:

* A *completion* is ``completed_at`` (server-owned, set on the transition into done)
  on the account's local day. Unknown completion instants (rows done before 0.12
  without check-in evidence) are counted as ``unknown`` and never as on time or late.
* A *deadline* day is ``due_on``, else the planned day. On that day an item is
  ``on_time`` (completed by the end of it), ``late`` (completed after), ``open``
  (today or later, still open), ``missed`` (past and still open), ``stopped``
  (its routine ended or is paused) or ``unknown``.
* Paused days (an ancestor was closed) never count as missed.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

from django.db.models import OuterRef, Q, Subquery
from django.utils import timezone

from .dates import local_today
from .lifecycle import ACTIVE, ChainIndex, RECURRING
from .models import KeyResultReading, WorkItem

# Task occurrences only: an initiative is a parent milestone, never a "task done today".
COUNTED_LEVELS = Q(okr_level=WorkItem.OKR_TASK) | Q(okr_level__isnull=True)
MAX_RANGE_DAYS = 62
STRIP_DAYS = 14


def local_day(instant: datetime | None) -> date | None:
    return timezone.localtime(instant).date() if instant else None


def _deadline_day(item, schedules) -> date | None:
    if item.due_on:
        return item.due_on
    schedule = schedules.get(item.pk)
    return schedule.planned_on if schedule else None


def _schedules(items):
    from planning.models import TaskSchedule
    ids = [item.pk for item in items]
    if not ids:
        return {}
    return {row.work_item_id: row for row in TaskSchedule.objects.filter(work_item_id__in=ids).only("work_item_id", "planned_on")}


def _deadline_state(item, day: date, today: date, chain: ChainIndex) -> str | None:
    if item.status == WorkItem.STATUS_DONE:
        done_on = local_day(item.completed_at)
        if done_on is None:
            return "unknown"
        return "on_time" if done_on <= day else "late"
    if item.recurrence_stop_reason:
        return "stopped"
    if item.status in ACTIVE:
        if chain.closed(item.parent_id):
            return "stopped"
        return "missed" if day < today else "open"
    return None  # dropped or decomposed: not part of the day's work


def day_stats(workspace, start: date, end: date, today: date | None = None) -> dict:
    """iso day -> counts for both calendar views, plus the item ids behind them."""
    today = today or local_today()
    tz = timezone.get_current_timezone()
    start_at = timezone.make_aware(datetime.combine(start, datetime.min.time()), tz)
    end_at = timezone.make_aware(datetime.combine(end + timedelta(days=1), datetime.min.time()), tz)
    items = list(
        workspace.items.filter(COUNTED_LEVELS).filter(
            Q(due_on__range=(start, end))
            | Q(due_on__isnull=True, task_schedule__planned_on__range=(start, end))
            | Q(completed_at__gte=start_at, completed_at__lt=end_at)
        ).distinct()
    )
    chain = ChainIndex([workspace.pk])
    schedules = _schedules(items)
    days = {}

    def bucket(day):
        return days.setdefault(day.isoformat(), {
            "on_time": 0, "late": 0, "open": 0, "missed": 0, "stopped": 0, "unknown": 0,
            "done": 0, "deadline_ids": [], "done_ids": [],
        })

    for item in items:
        deadline = _deadline_day(item, schedules)
        if deadline and start <= deadline <= end:
            state = _deadline_state(item, deadline, today, chain)
            if state:
                row = bucket(deadline)
                row[state] += 1
                row["deadline_ids"].append(str(item.pk))
        done_on = local_day(item.completed_at) if item.status == WorkItem.STATUS_DONE else None
        if done_on and start <= done_on <= end:
            row = bucket(done_on)
            row["done"] += 1
            row["done_ids"].append(str(item.pk))
    return days


def today_summary(workspace, ranked, today: date | None = None) -> dict:
    """The Today ring: done today / (done today + open rows), overdue split out."""
    today = today or local_today()
    tz = timezone.get_current_timezone()
    start_at = timezone.make_aware(datetime.combine(today, datetime.min.time()), tz)
    done_today = workspace.items.filter(COUNTED_LEVELS).filter(
        status=WorkItem.STATUS_DONE, completed_at__gte=start_at, completed_at__lt=start_at + timedelta(days=1),
    ).count()
    actions = [item for item in ranked if item.okr_level in (WorkItem.OKR_TASK, None)]
    overdue = sum(1 for item in actions if item.due_on and item.due_on < today)
    return {"done": done_today, "open": len(actions), "overdue": overdue, "total": done_today + len(actions)}


# --- routines ------------------------------------------------------------------------

def _pause_days(ancestors, today: date) -> set[date]:
    days = set()
    for ancestor in ancestors:
        for entry in ancestor.pause_log or []:
            try:
                start = local_day(datetime.fromisoformat(entry["start"]))
                end = local_day(datetime.fromisoformat(entry["end"])) if entry.get("end") else today
            except (KeyError, TypeError, ValueError):
                continue
            day = start
            while day and day <= end:
                days.add(day)
                day += timedelta(days=1)
    return days


def _ancestors(item):
    seen, node, chain = {item.pk}, item.parent if item.parent_id else None, []
    while node is not None and node.pk not in seen:
        chain.append(node)
        seen.add(node.pk)
        node = node.parent if node.parent_id else None
    return chain


def routine_strips(workspace, today: date | None = None, days: int = STRIP_DAYS) -> list[dict]:
    """Per routine series, one state per local day (oldest first) and on-time adherence."""
    today = today or local_today()
    first = today - timedelta(days=days - 1)
    rows = list(
        workspace.items.select_related("parent__parent__parent")
        .filter(series_id__isnull=False)
        .filter(Q(recurrence__in=RECURRING) | ~Q(recurrence_stop_reason="")
                | Q(status=WorkItem.STATUS_DONE, recurrence_stopped_from__in=RECURRING))
        .order_by("created_at")
    )
    schedules = _schedules(rows)
    by_series: dict = {}
    for row in rows:
        by_series.setdefault(row.series_id, []).append(row)
    strips = []
    for series_id, copies in by_series.items():
        live = [c for c in copies if c.status in ACTIVE or c.recurrence_stop_reason]
        # The row the strip opens: the current (or stopped) occurrence, else the newest copy.
        newest = lambda c: (c.due_on or date.min, c.created_at)  # noqa: E731
        latest = max(live, key=newest) if live else max(copies, key=newest)
        if not live and all((local_day(c.completed_at) or date.min) < first for c in copies):
            continue  # finished long ago
        cadence = latest.recurrence if latest.recurrence in RECURRING else (latest.recurrence_stopped_from or WorkItem.RECUR_DAILY)
        step = 1 if cadence == WorkItem.RECUR_DAILY else 7
        paused = _pause_days(_ancestors(latest), today)
        ended_on = min((local_day(c.recurrence_stopped_at) for c in copies if c.recurrence_stopped_at), default=None)
        scheduled: dict[date, str] = {}
        completions: set[date] = set()
        for copy in copies:
            occurrence = _deadline_day(copy, schedules)
            done_on = local_day(copy.completed_at) if copy.status == WorkItem.STATUS_DONE else None
            if done_on:
                completions.add(done_on)
            if occurrence is None:
                continue
            if copy.status == WorkItem.STATUS_DONE:
                scheduled[occurrence] = "unknown" if done_on is None else ("done" if done_on <= occurrence else "missed")
            elif copy.status in ACTIVE:
                day = occurrence
                while day < today:  # an open overdue copy: each of its periods was missed
                    scheduled.setdefault(day, "missed")
                    day += timedelta(days=step)
                if occurrence <= today:
                    scheduled.setdefault(today if day == today else occurrence, "pending")
                else:
                    scheduled.setdefault(occurrence, "future")
        states = []
        on_time = eligible = 0
        for offset in range(days):
            day = first + timedelta(days=offset)
            if ended_on and day >= ended_on and day not in completions:
                state = "stopped"
            elif day in paused:
                state = "paused"
            elif day > today:
                state = "future"
            else:
                state = scheduled.get(day) or ("late_done" if day in completions else "none")
            if day < today and state in {"done", "missed"}:
                eligible += 1
                on_time += state == "done"
            states.append({"date": day.isoformat(), "state": state})
        strips.append({
            "series_id": str(series_id),
            "item_id": str(latest.pk),
            "parent_id": str(latest.parent_id) if latest.parent_id else None,
            "title": latest.title,
            "cadence": cadence,
            "ended": not live or bool(latest.recurrence_stop_reason),
            "days": states,
            "on_time": on_time,
            "eligible": eligible,
        })
    return strips


def weekly_kr_growth(workspace, start: date, today: date) -> int | None:
    """Compare the last reading before local Saturday with the latest known value.

    Only increasing, positive-target KRs are supported. Resolve the two reading IDs
    per KR in one query, then fetch those snapshots in bulk, regardless of history size.
    """
    boundary = timezone.make_aware(datetime.combine(start, datetime.min.time()))
    until = timezone.make_aware(datetime.combine(today + timedelta(days=1), datetime.min.time()))
    readings = KeyResultReading.objects.filter(item_id=OuterRef("pk")).order_by("-revision")
    pairs = list(WorkItem.objects.filter(
        workspace=workspace, okr_level=WorkItem.OKR_KEY_RESULT, metric_target__gt=0,
    ).exclude(status=WorkItem.STATUS_DROPPED).annotate(
        baseline=Subquery(readings.filter(recorded_at__lt=boundary).values("pk")[:1]),
        latest=Subquery(readings.filter(recorded_at__lt=until).values("pk")[:1]),
    ).values_list("baseline", "latest"))
    ids = {pk for pair in pairs for pk in pair if pk is not None}
    snapshots = KeyResultReading.objects.filter(item__workspace=workspace).in_bulk(ids)
    improved = None
    for before_id, after_id in pairs:
        before, after = snapshots.get(before_id), snapshots.get(after_id)
        if not before or not after or before.value is None or after.value is None:
            continue
        if not before.target or before.target <= 0 or before.target != after.target or before.unit != after.unit:
            continue
        improved = (improved or 0) + int(after.value > before.value)
    return improved


def week_summary(workspace, today: date | None = None) -> dict:
    """Saturday-first week: completions per day, total, routine adherence through yesterday."""
    today = today or local_today()
    start = today - timedelta(days=(today.weekday() + 2) % 7)
    end = start + timedelta(days=6)
    stats = day_stats(workspace, start, end, today)
    by_day = []
    for offset in range(7):
        day = start + timedelta(days=offset)
        row = stats.get(day.isoformat())
        by_day.append({
            "date": day.isoformat(),
            "done": None if day > today else (row["done"] if row else 0),
            "done_ids": row["done_ids"] if row else [],
        })
    strips = routine_strips(workspace, today, days=STRIP_DAYS)
    on_time = eligible = 0
    for strip in strips:
        for entry in strip["days"]:
            day = date.fromisoformat(entry["date"])
            if start <= day < today and entry["state"] in {"done", "missed"}:
                eligible += 1
                on_time += entry["state"] == "done"
    return {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "days": by_day,
        "total": sum(row["done"] or 0 for row in by_day),
        "routine_on_time": on_time,
        "routine_eligible": eligible,
        "kr_improved": weekly_kr_growth(workspace, start, today),
    }
