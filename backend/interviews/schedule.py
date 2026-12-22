"""Calendar arithmetic for the delegate. A calculation cannot itself change a task."""
from datetime import UTC, date, datetime, time, timedelta
import re
import uuid

import jdatetime

from graph import dates


def _error(code, message):
    return {"ok": False, "error": code, "message": message}


def _day(anchor, value, now, item, schedule):
    if anchor == "today":
        return now.date()
    if anchor == "deadline":
        return item.due_on if item else None
    if anchor == "planned":
        return schedule.planned_on if schedule else None
    if anchor in ("gregorian", "jalali") and re.fullmatch(r"\d{4}[-/]\d{1,2}[-/]\d{1,2}", str(value)):
        parts = map(int, re.split("[-/]", value))
        return jdatetime.date(*parts).togregorian() if anchor == "jalali" else date(*parts)
    raise ValueError


def _validate_time(now, day, at):
    # WorkItem has no fold flag. Neither nonexistent nor repeated local hours
    # can reliably describe a unique notification instant.
    wall = datetime.combine(day, at)
    instants = {wall.replace(tzinfo=now.tzinfo, fold=f).astimezone(UTC) for f in (0, 1)}
    valid = [t for t in instants if t.astimezone(now.tzinfo).replace(tzinfo=None) == wall]
    if len(valid) != 1:
        return _error("ambiguous_local_time" if valid else "missing_local_time",
                      "That time repeats or is skipped when clocks change. Ask for another local time.")
    if valid[0] <= now.astimezone(UTC):
        return _error("past_reminder", "That local time has passed. Ask which future day or time to use.")


def resolve(session, args, item=None):
    with dates.workspace_timezone(session.workspace):
        now = dates.local_now()
        clock = dates.local_clock_context(now)
    schedule = getattr(item, "task_schedule", None)
    anchor = args.get("anchor")
    days = args.get("days") or 0
    minutes = args.get("minutes")
    at = args.get("at")
    basis = args.get("basis") or "auto"
    if basis == "auto":
        basis = schedule.remind_basis if schedule else "deadline"
    if basis not in ("planned", "deadline") or type(days) is not int or abs(days) > 3650:
        return _error("invalid_offset", "Check the number of calendar days and reminder basis.")
    try:
        if minutes is not None:
            if type(minutes) is not int or not 1 <= minutes <= 525600 or anchor != "today" or days or at:
                raise ValueError
            instant = (now.astimezone(UTC) + timedelta(minutes=minutes)).astimezone(now.tzinfo)
            day, alarm = instant.date(), instant.time().replace(second=0, microsecond=0)
        else:
            day = _day(anchor, args.get("date"), now, item, schedule)
            if day is None:
                return _error("missing_anchor", "That item has no such date. Ask which date to count from.")
            day += timedelta(days=days)
            if at is not None and not re.fullmatch(r"\d{2}:\d{2}", str(at)):
                raise ValueError
            alarm = time(*map(int, at.split(":"))) if at else getattr(item, "remind_time", None)
        if not 1900 <= day.year <= 2200:
            raise ValueError
    except (ValueError, TypeError, OverflowError):
        return _error("invalid_schedule", "Check the calendar, date and 24-hour HH:MM. Never guess.")
    if alarm and (err := _validate_time(now, day, alarm)):
        return {**err, "clock": clock}
    if item and alarm and item.defer_on and item.defer_on > day:
        return _error("deferred", "The item is deferred past that reminder. Discuss the deferral first.")
    field = "planned_on" if basis == "planned" else "due_on"
    fields = {field: day.isoformat()}
    if basis == "planned" or (schedule and basis != schedule.remind_basis):
        fields["remind_basis"] = basis
    if alarm:
        fields["remind_time"] = alarm.strftime("%H:%M")
    return {"ok": True, "schedule_ref": uuid.uuid4().hex, "clock": clock, "created": now.timestamp(),
            "item_id": str(item.pk) if item else None, "revision": item.revision if item else None,
            "gregorian": day.isoformat(), "jalali": dates.jalali_iso(day), "display": dates.jalali_pretty(day),
            "weekday": day.strftime("%A"), "fields": fields}


def from_reference(session, ref, item):
    result = next((r for r in session.checkpoint["calls"].values() if r.get("schedule_ref") == ref), None)
    with dates.workspace_timezone(session.workspace):
        now = dates.local_now()
    if (not result or result["item_id"] != (str(item.pk) if item else None)
            or (item and item.revision != result["revision"])
            or now.timestamp() - result["created"] > 600
            or str(now.tzinfo) != result["clock"]["timezone"]
            or now.date().isoformat() != result["clock"]["today"]):
        return _error("stale_schedule", "Call resolve_datetime again for this item and the current local time.")
    fields = result["fields"]
    if fields.get("remind_time"):
        err = _validate_time(now, date.fromisoformat(result["gregorian"]), time.fromisoformat(fields["remind_time"]))
        if err:
            return err
    return result
