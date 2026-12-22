from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone as dt_timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.conf import settings


def is_quiet_wall_time(profile, value: time) -> bool:
    """Return whether a wall-clock time falls inside the saved quiet period."""
    value = value.replace(tzinfo=None)
    start = profile.quiet_start
    end = profile.quiet_end
    if start == end:
        return False
    if start < end:
        return start <= value < end
    return value >= start or value < end


def validate_digest_time(profile, value: time) -> bool:
    """Digest time must be inside the same-day morning planning window."""
    value = value.replace(tzinfo=None)
    return profile.morning_start <= value < profile.morning_end


def validate_night_summary_time(profile, value: time) -> bool:
    """Night summaries use the local evening and never cross quiet hours."""
    value = value.replace(tzinfo=None)
    return time(18, 0) <= value < time(23, 59, 59, 999999) and not is_quiet_wall_time(profile, value)


def _resolve_local_boundary(day: date, wall_time: time, zone: ZoneInfo, *, end: bool) -> datetime:
    """Resolve folds consistently and move nonexistent wall times to the first valid minute."""
    naive = datetime.combine(day, wall_time.replace(tzinfo=None))
    for minute in range(181):
        candidate = naive + timedelta(minutes=minute)
        valid = []
        for fold in (0, 1):
            local = candidate.replace(tzinfo=zone, fold=fold)
            instant = local.astimezone(dt_timezone.utc)
            if instant.astimezone(zone).replace(tzinfo=None) == candidate:
                valid.append(instant)
        if valid:
            # Include both occurrences for an ambiguous end; begin at the first occurrence.
            return max(valid) if end else min(valid)
    raise ValueError("local_time_unresolvable")


def _subtract(intervals, removed):
    result = list(intervals)
    for remove_start, remove_end in removed:
        next_result = []
        for start, end in result:
            if remove_end <= start or remove_start >= end:
                next_result.append((start, end))
                continue
            if remove_start > start:
                next_result.append((start, min(remove_start, end)))
            if remove_end < end:
                next_result.append((max(remove_end, start), end))
        result = next_result
    return [(start, end) for start, end in result if end > start]


def allowed_intervals(profile, day: date) -> list[tuple[datetime, datetime]]:
    """Return UTC morning intervals after applying account quiet hours."""
    try:
        zone = ZoneInfo(profile.timezone)
    except (ValueError, ZoneInfoNotFoundError):
        zone = ZoneInfo(settings.TIME_ZONE)

    window_start = _resolve_local_boundary(day, profile.morning_start, zone, end=False)
    window_end = _resolve_local_boundary(day, profile.morning_end, zone, end=True)
    if window_end <= window_start:
        return []
    intervals = [(window_start, window_end)]
    if profile.quiet_start == profile.quiet_end:
        return intervals

    quiet_intervals = []
    for quiet_day in (day - timedelta(days=1), day):
        if profile.quiet_start < profile.quiet_end:
            start_day, end_day = quiet_day, quiet_day
        else:
            start_day, end_day = quiet_day, quiet_day + timedelta(days=1)
        quiet_start = _resolve_local_boundary(start_day, profile.quiet_start, zone, end=False)
        quiet_end = _resolve_local_boundary(end_day, profile.quiet_end, zone, end=True)
        if quiet_end > window_start and quiet_start < window_end:
            quiet_intervals.append((quiet_start, quiet_end))
    return _subtract(intervals, quiet_intervals)


def plan_push_at(profile, day: date, now: datetime) -> tuple[datetime | None, str]:
    """Choose the midpoint of the longest remaining legal interval, with no boundary creep."""
    try:
        zone = ZoneInfo(profile.timezone)
    except (ValueError, ZoneInfoNotFoundError):
        zone = ZoneInfo(settings.TIME_ZONE)
    local_now = now.astimezone(zone)
    if local_now.date() != day or local_now.time().replace(tzinfo=None) < profile.morning_start:
        return None, "before_window"

    remaining = []
    for start, end in allowed_intervals(profile, day):
        clipped_start = max(start, now.astimezone(dt_timezone.utc))
        if end > clipped_start:
            remaining.append((clipped_start, end))
    if not remaining:
        return None, "window_closed"

    interval = max(remaining, key=lambda row: (row[1] - row[0], -row[0].timestamp()))
    duration = interval[1] - interval[0]
    gap = timedelta(minutes=settings.WEB_PUSH_MINIMUM_ATTENTION_GAP_MINUTES)
    if duration < gap:
        return None, "no_valid_gap"
    return interval[0] + duration / 2, ""


def is_within_allowed_window(profile, instant: datetime) -> bool:
    try:
        zone = ZoneInfo(profile.timezone)
    except (ValueError, ZoneInfoNotFoundError):
        zone = ZoneInfo(settings.TIME_ZONE)
    local_day = instant.astimezone(zone).date()
    utc_instant = instant.astimezone(dt_timezone.utc)
    return any(start <= utc_instant < end for start, end in allowed_intervals(profile, local_day))


def next_allowed_instant(profile, requested: datetime, *, horizon_days: int = 2) -> datetime | None:
    """Return the first instant at/after ``requested`` outside quiet hours.

    Quiet endpoints are end-exclusive. A zero-length quiet interval means no
    quiet period, matching the existing morning-window policy.
    """
    requested = requested.astimezone(dt_timezone.utc)
    if profile.quiet_start == profile.quiet_end:
        return requested
    try:
        zone = ZoneInfo(profile.timezone)
    except (ValueError, ZoneInfoNotFoundError):
        zone = ZoneInfo(settings.TIME_ZONE)
    for offset in range(horizon_days + 1):
        day = requested.astimezone(zone).date() + timedelta(days=offset)
        quiet = []
        for quiet_day in (day - timedelta(days=1), day):
            if profile.quiet_start < profile.quiet_end:
                end_day = quiet_day
            else:
                end_day = quiet_day + timedelta(days=1)
            start = _resolve_local_boundary(quiet_day, profile.quiet_start, zone, end=False)
            end = _resolve_local_boundary(end_day, profile.quiet_end, zone, end=True)
            if end > start:
                quiet.append((start, end))
        current = requested
        for start, end in sorted(quiet):
            if current < start:
                return current
            if start <= current < end:
                current = end
        return current
    return None


def plan_item_push_at(profile, due_on: date, remind_time, *, now: datetime | None = None) -> tuple[datetime, str]:
    """Plan a reminder's instant on its day.

    A time the user picked for this item is kept exactly, even inside quiet hours: they chose
    it knowingly, and moving a 00:11 reminder to 08:00 without a word read as "reminders are
    broken". Quiet hours still hold the reminders the app plans on its own (no time picked),
    the daily summaries.
    """
    try:
        zone = ZoneInfo(profile.timezone)
    except (ValueError, ZoneInfoNotFoundError):
        zone = ZoneInfo(settings.TIME_ZONE)
    if remind_time:
        return _resolve_local_boundary(due_on, remind_time, zone, end=False), "explicit_time"
    requested = _resolve_local_boundary(due_on, profile.morning_start, zone, end=False)
    planned = next_allowed_instant(profile, requested)
    if planned is None:
        raise ValueError("quiet_window_unresolvable")
    return planned, ("explicit_time" if remind_time else "due_fallback")


def plan_daily_delivery_at(profile, day: date, kind: str) -> datetime:
    """Resolve the daily-channel wall time the user picked.

    A picked time is honoured even inside quiet hours (as with picked reminder times): a
    morning summary set for 07:00 with quiet hours until 08:00 used to arrive at 08:00 silently.
    """
    try:
        zone = ZoneInfo(profile.timezone)
    except (ValueError, ZoneInfoNotFoundError):
        zone = ZoneInfo(settings.TIME_ZONE)
    wall_time = profile.morning_digest_time if kind == "morning_digest" else profile.night_summary_time
    return _resolve_local_boundary(day, wall_time, zone, end=False)

