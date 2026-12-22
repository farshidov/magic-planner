"""Deterministic Today ranker. مرحله is inferred; membership is due + urgency + KR stale."""

from __future__ import annotations

from datetime import date

from django.conf import settings
from django.utils import timezone

from .catalog import IMP_URG_HIGH, PRIORITY_CRITICAL, PRIORITY_HIGH
from .dates import local_today
from .models import WorkItem
from .recurrence import is_future_occurrence


def _days_since(dt, today: date) -> int | None:
    if dt is None:
        return None
    if hasattr(dt, "date"):
        dt = timezone.localtime(dt).date()
    return (today - dt).days


def is_kr_stale(item: WorkItem, today: date | None = None, n: int | None = None) -> bool:
    today = today or local_today()
    n = n if n is not None else getattr(settings, "KR_STALE_DAYS", 7)
    if item.okr_level != WorkItem.OKR_KEY_RESULT or item.status not in WorkItem.STATUS_ACTIVE:
        return False
    changed = item.metric_current_changed_at or item.created_at
    days = _days_since(changed, today)
    return days is not None and days >= n


def is_actionable(item: WorkItem, today: date | None = None) -> bool:
    today = today or local_today()
    if item.status not in WorkItem.STATUS_ACTIVE:
        return False
    ancestor = item.parent
    seen = {item.pk}
    while ancestor is not None:
        if ancestor.pk in seen or ancestor.status not in WorkItem.STATUS_ACTIVE:
            return False
        seen.add(ancestor.pk)
        ancestor = ancestor.parent
    if item.defer_on and item.defer_on > today:
        return False
    if is_future_occurrence(item, today):
        # A recurring copy whose period has not started cannot be completed yet.
        return False
    level = item.okr_level
    due = item.due_on is not None and item.due_on <= today
    from planning.task_schedules import planned_day
    planned = planned_day(item)
    scheduled = planned is not None and planned <= today
    if level == WorkItem.OKR_OBJECTIVE:
        return False
    if level == WorkItem.OKR_KEY_RESULT:
        return bool(due or is_kr_stale(item, today))
    if level == WorkItem.OKR_INITIATIVE:
        hot = (item.priority or "") in {PRIORITY_CRITICAL, PRIORITY_HIGH}
        return bool(due or hot or scheduled)
    urgent = (item.urgency or 0) >= IMP_URG_HIGH
    return bool(due or urgent or scheduled)


def score_item(item: WorkItem, today: date | None = None) -> int:
    today = today or local_today()
    overdue_days = 0
    due_today = 0
    if item.due_on:
        delta = (today - item.due_on).days
        if delta > 0:
            overdue_days = delta
        elif delta == 0:
            due_today = 1
    urgency = item.urgency or 0
    importance = item.importance or 0
    kr_stale_bonus = 6 if is_kr_stale(item, today) else 0
    hot_priority = 4 if (item.priority or "") in {PRIORITY_CRITICAL, PRIORITY_HIGH} else 0
    from planning.task_schedules import planned_day
    planned_today = int(planned_day(item) == today)
    return (
        overdue_days * 10
        + max(due_today, planned_today) * 8
        + urgency * 3
        + importance * 2
        + kr_stale_bonus
        + hot_priority
    )


def rank_today(items, today: date | None = None) -> list[WorkItem]:
    today = today or local_today()
    actionable = [i for i in items if is_actionable(i, today)]

    def sort_key(item: WorkItem):
        pin = item.user_pin_rank
        pin_bucket = 0 if pin is not None else 1
        pin_val = pin if pin is not None else 0
        return (pin_bucket, pin_val, -score_item(item, today), str(item.id))

    return sorted(actionable, key=sort_key)
