"""Local-calendar helpers and light Persian date NLP."""

from __future__ import annotations

import re
from contextlib import contextmanager
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from datetime import date, datetime, time, timedelta
import jdatetime
from django.utils import timezone

_TODAY = re.compile(r"(امروز)")
_TOMORROW = re.compile(r"(فردا)")
_DAY_AFTER = re.compile(r"(پس[\s‌]?فردا)")
_NEXT_WEEK = re.compile(r"(هفته[\s‌]?بعد)")
_THIS_WEEK = re.compile(r"(این[\s‌]?هفته)")


def local_now() -> datetime:
    """Now in the active timezone: the user's ``Profile.timezone`` inside a request
    (``TenantRlsMiddleware``) or inside ``user_timezone`` / ``workspace_timezone``; else settings.TIME_ZONE."""
    return timezone.localtime()


def local_today() -> date:
    return timezone.localdate()


def zone_name_for_user(user) -> str:
    """The user's IANA zone (default Asia/Tehran); falls back when missing or invalid."""
    from django.conf import settings

    name = ""
    try:
        name = user.profile.timezone or ""
    except Exception:  # no profile yet
        name = ""
    try:
        ZoneInfo(name)
        return name
    except (ValueError, ZoneInfoNotFoundError):
        return settings.TIME_ZONE


@contextmanager
def user_timezone(user):
    """Run background work (Celery, management commands) in the user's local time."""
    with timezone.override(ZoneInfo(zone_name_for_user(user))):
        yield


@contextmanager
def workspace_timezone(workspace):
    """Background work for a workspace runs in its owner's local time."""
    with user_timezone(workspace.owner):
        yield


def local_clock_context(now: datetime | None = None) -> dict:
    """Zone name, offset and wall clock for AI prompts, so the model never assumes Tehran."""
    now = now or local_now()
    offset = now.strftime("%z")
    return {
        "timezone": str(timezone.get_current_timezone()),
        "utc_offset": f"{offset[:3]}:{offset[3:]}" if offset else "+00:00",
        "local_time": now.strftime("%H:%M"),
        "today": now.date().isoformat(),
        "weekday": now.strftime("%A"),
        "calendar": "jalali",
        "jalali_today": jalali_iso(now.date()),
        "jalali_display": jalali_pretty(now.date()),
    }


def parse_personal_dates(text: str, today: date):
    """Resolve bounded Persian day expressions; retain each expression's meaning."""
    days = {'شنبه': 5, 'یکشنبه': 6, 'دوشنبه': 0, 'سهشنبه': 1, 'چهارشنبه': 2, 'پنجشنبه': 3, 'جمعه': 4}
    token = r'پس[\s‌]?فردا|فردا|امروز|هفته[\s‌]?بعد|این[\s‌]?هفته|سه[\s‌]?شنبه|پنج[\s‌]?شنبه|چهارشنبه|دوشنبه|یک[\s‌]?شنبه|شنبه|جمعه'
    matches = list(re.finditer(token, text))
    planned = deadline = None
    for index, match in enumerate(matches):
        normalized = re.sub(r'[\s‌]', '', match.group())
        if normalized == 'امروز':
            day = today
        elif normalized == 'فردا':
            day = today + timedelta(days=1)
        elif normalized == 'پسفردا':
            day = today + timedelta(days=2)
        elif normalized == 'هفتهبعد':
            day = today + timedelta(days=7)
        elif normalized == 'اینهفته':
            day = today + timedelta(days=(4-today.weekday()) % 7)
        else:
            day = today + timedelta(days=(days[normalized]-today.weekday()) % 7)
        before = text[matches[index-1].end() if index else 0:match.start()]
        after = text[match.end():matches[index+1].start() if index+1 < len(matches) else len(text)]
        is_deadline = bool(re.search(r'(?:تا|مهلت|سررسید|تحویل|حداکثر)\s*$', before) or re.search(r'^\s*(?:باید\s*)?(?:تحویل|مهلت|سررسید)', after))
        if is_deadline:
            deadline = day
        else:
            planned = day
    cleaned = re.sub(token, '', text)
    cleaned = re.sub(r'\s+', ' ', cleaned).strip(' ،,')
    return cleaned or text, planned, deadline


def local_time() -> time:
    return local_now().timetz().replace(tzinfo=None)


def jalali_tuple(d: date) -> tuple[int, int, int]:
    j = jdatetime.date.fromgregorian(date=d)
    return j.year, j.month, j.day


def jalali_iso(d: date | None) -> str | None:
    if d is None:
        return None
    y, m, day = jalali_tuple(d)
    return f"{y:04d}-{m:02d}-{day:02d}"


def jalali_pretty(d: date | None) -> str | None:
    if d is None:
        return None
    j = jdatetime.date.fromgregorian(date=d)
    months = [
        "فروردین",
        "اردیبهشت",
        "خرداد",
        "تیر",
        "مرداد",
        "شهریور",
        "مهر",
        "آبان",
        "آذر",
        "دی",
        "بهمن",
        "اسفند",
    ]
    return f"{j.day} {months[j.month - 1]} {j.year}"


def month_grid(year: int, month: int) -> dict:
    """Jalali year/month → gregorian dates for a calendar grid (Sat-first)."""
    first = jdatetime.date(year, month, 1)
    # Python weekday Mon=0; Jalali calendars start Saturday.
    sat_index = (first.togregorian().weekday() + 2) % 7
    if month <= 6:
        days_in_month = 31
    elif month <= 11:
        days_in_month = 30
    else:
        days_in_month = 30 if jdatetime.date(year, 1, 1).isleap() else 29
    cells: list[dict | None] = [None] * sat_index
    for day in range(1, days_in_month + 1):
        g = jdatetime.date(year, month, day).togregorian()
        cells.append(
            {
                "jalali": f"{year:04d}-{month:02d}-{day:02d}",
                "gregorian": g.isoformat(),
                "day": day,
            }
        )
    while len(cells) % 7:
        cells.append(None)
    return {
        "year": year,
        "month": month,
        "today": jalali_iso(local_today()),
        "cells": cells,
    }


def in_quiet_hours(quiet_start: time, quiet_end: time, now: time | None = None) -> bool:
    now = now or local_time()
    if quiet_start <= quiet_end:
        return quiet_start <= now < quiet_end
    # wraps midnight (default 22:00–08:00)
    return now >= quiet_start or now < quiet_end


def parse_persian_dates(title: str, today: date | None = None) -> tuple[str, date | None]:
    """Pull a simple Persian due phrase out of capture text.

    Inspired by Todoist Quick Add: capture stays one line; dates are parsed,
    not interviewed. Only a small v1 lexicon (today/tomorrow/next week).
    """
    today = today or local_today()
    due: date | None = None
    cleaned = title

    def _cut(pattern: re.Pattern, due_date: date) -> None:
        nonlocal cleaned, due
        if pattern.search(cleaned):
            due = due_date
            cleaned = pattern.sub(" ", cleaned)

    _cut(_DAY_AFTER, today + timedelta(days=2))
    _cut(_TOMORROW, today + timedelta(days=1))
    _cut(_TODAY, today)
    _cut(_NEXT_WEEK, today + timedelta(days=7))
    _cut(_THIS_WEEK, today + timedelta(days=3))
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" -–،,")
    return cleaned or title, due
