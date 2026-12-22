"""Deterministic, bounded notification summaries.

The summary policy deliberately has no model/provider dependency.  It reads the
same ranked work graph that powers Today and returns a small, inspectable
payload which the scheduler can attach to one device/day delivery.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone as dt_timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.conf import settings
from django.utils import timezone

from graph.models import WorkItem
from graph.stats import COUNTED_LEVELS

_FA = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")


def _fa(number: int) -> str:
    """Notification copy uses Persian digits, like the app."""
    return str(number).translate(_FA)
from graph.ranker import is_kr_stale, rank_today
from planning.models import PrimaryFocusAssignment

from .models import ItemPushDelivery
from .policy import allowed_intervals


SUMMARY_POLICY_VERSION = "summary-v1"


def _zone(profile) -> ZoneInfo:
    try:
        return ZoneInfo(profile.timezone)
    except (ValueError, ZoneInfoNotFoundError):
        return ZoneInfo(settings.TIME_ZONE)


def _bounded(value: str, limit: int = 280) -> str:
    value = " ".join((value or "").split())
    return value if len(value) <= limit else value[: limit - 1].rstrip() + "…"


def _active_items(workspace):
    from graph.lifecycle import live_chain_q

    # Counts and titles follow the Today rule: nothing under a closed ancestor.
    return list(
        workspace.items.select_related("parent__parent__parent")
        .filter(status__in=WorkItem.STATUS_ACTIVE).filter(live_chain_q())
    )


def _explicit_item_ids_in_morning(workspace, profile, local_day, subscription=None) -> set:
    if subscription is None:
        return set()
    intervals = allowed_intervals(profile, local_day)
    if not intervals:
        return set()
    morning_start = min(start for start, _ in intervals)
    morning_end = max(end for _, end in intervals)
    rows = ItemPushDelivery.objects.filter(
        workspace=workspace,
        subscription=subscription,
        source_local_date=local_day,
        event_kind=ItemPushDelivery.EVENT_EXPLICIT_TIME,
        status__in=[
            ItemPushDelivery.STATUS_SCHEDULED,
            ItemPushDelivery.STATUS_SENDING,
            ItemPushDelivery.STATUS_SENT,
            ItemPushDelivery.STATUS_UNKNOWN,
        ],
        planned_for__gte=morning_start,
        planned_for__lt=morning_end,
    )
    return set(rows.values_list("work_item_id", flat=True))


def _summary_message(title: str, prefix: str, titles: list[str], focus_title: str = "") -> str:
    names = " · ".join(f"«{name}»" for name in titles)
    if focus_title:
        prefix = f"برای تمرکز اصلی «{focus_title}»، {prefix[0].lower() + prefix[1:] if prefix else ''}"
    return _bounded(f"{prefix}{(' ' + names) if names else ''}")


def build_morning_summary(workspace, profile, local_day: date, subscription=None) -> dict | None:
    items = _active_items(workspace)
    ranked = rank_today(items, local_day)
    explicit_ids = _explicit_item_ids_in_morning(workspace, profile, local_day, subscription)
    ranked = [item for item in ranked if item.pk not in explicit_ids]
    overdue_count = sum(1 for item in items if item.due_on and item.due_on < local_day and item.status in WorkItem.STATUS_ACTIVE)
    stale_count = sum(1 for item in items if is_kr_stale(item, local_day))
    high_risk_count = sum(
        1
        for item in items
        if item.status in WorkItem.STATUS_ACTIVE
        and (
            (item.urgency or 0) >= 3
            or (item.priority or "") in {WorkItem.PRIORITY_CRITICAL, WorkItem.PRIORITY_HIGH}
        )
    )
    titles = [item.title for item in ranked[:3]]
    if not titles and not (overdue_count or stale_count or high_risk_count):
        return None
    counts = []
    if overdue_count:
        counts.append(f"{_fa(overdue_count)} عقب‌افتاده")
    if stale_count:
        counts.append(f"{_fa(stale_count)} نتیجهٔ نیازمند به‌روزرسانی")
    if high_risk_count:
        counts.append(f"{_fa(high_risk_count)} پرریسک")
    prefix = "مرور صبح آماده است."
    if counts:
        prefix += " " + "، ".join(counts) + "."
    focus = (
        PrimaryFocusAssignment.objects.filter(workspace=workspace, ended_at__isnull=True)
        .select_related("objective")
        .first()
    )
    focus_title = focus.objective.title if focus and focus.objective.status in WorkItem.STATUS_ACTIVE else ""
    return {
        "delivery_kind": "morning_digest",
        "local_date": local_day.isoformat(),
        "title": "مرور صبح",
        "body": _summary_message("مرور صبح", prefix, titles, focus_title),
        "titles": titles,
        "overdue_count": overdue_count,
        "stale_kr_count": stale_count,
        "high_risk_count": high_risk_count,
        "tag": f"must-win:{local_day.isoformat()}",
        "url": f"/?tab=today&day={local_day.isoformat()}&summary=morning",
        "policy_version": SUMMARY_POLICY_VERSION,
    }


def build_night_summary(workspace, profile, local_day: date) -> dict | None:
    zone = _zone(profile)
    day_start = datetime.combine(local_day, datetime.min.time(), tzinfo=zone)
    day_end = datetime.combine(local_day + timedelta(days=1), datetime.min.time(), tzinfo=zone)
    items = _active_items(workspace)
    # Completions, not edits: the same count as Today's ring and the calendar.
    completed_count = workspace.items.filter(
        status=WorkItem.STATUS_DONE,
        completed_at__gte=day_start.astimezone(dt_timezone.utc),
        completed_at__lt=day_end.astimezone(dt_timezone.utc),
    ).filter(COUNTED_LEVELS).count()
    overdue_count = sum(1 for item in items if item.due_on and item.due_on < local_day)
    tomorrow = local_day + timedelta(days=1)
    tomorrow_items = [item for item in items if item.due_on == tomorrow or (item.defer_on and item.defer_on <= tomorrow)]
    tomorrow_priorities = [item.title for item in rank_today(tomorrow_items, tomorrow)[:3]]
    if not (completed_count or overdue_count or tomorrow_priorities):
        return None
    risk_count = overdue_count + sum(1 for item in tomorrow_items if item.due_on == tomorrow)
    parts = []
    if completed_count:
        parts.append(f"امروز {_fa(completed_count)} کار انجام شد")
    if risk_count:
        parts.append(f"{_fa(risk_count)} مورد برای پیگیری مانده")
    prefix = "جمع‌بندی شب: " + "؛ ".join(parts) + "."
    return {
        "delivery_kind": "night_summary",
        "local_date": local_day.isoformat(),
        "title": "جمع‌بندی شب",
        "body": _summary_message("جمع‌بندی شب", prefix, tomorrow_priorities),
        "titles": tomorrow_priorities,
        "completed_count": completed_count,
        "overdue_count": overdue_count,
        "due_tomorrow_count": sum(1 for item in tomorrow_items if item.due_on == tomorrow),
        "tag": f"night-summary:{local_day.isoformat()}",
        "url": f"/?tab=today&day={tomorrow.isoformat()}&summary=night",
        "policy_version": SUMMARY_POLICY_VERSION,
    }


def build_summary(workspace, profile, kind: str, local_day: date, subscription=None) -> dict | None:
    if kind == "morning_digest":
        return build_morning_summary(workspace, profile, local_day, subscription)
    if kind == "night_summary":
        return build_night_summary(workspace, profile, local_day)
    raise ValueError("unknown_summary_kind")
