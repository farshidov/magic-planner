"""Sheet-aligned defaults. Urgency and importance live on tasks only."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

from .catalog import (
    DEFAULT_INITIATIVE_PRIORITY,
    DEFAULT_KR_STATUS,
    DEFAULT_TASK_IMPORTANCE,
    DEFAULT_TASK_URGENCY,
)
from .dates import local_today
from .models import WorkItem


def coerce_date(value) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def coerce_time(value) -> time | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.time().replace(tzinfo=None)
    if isinstance(value, time):
        return value.replace(tzinfo=None) if value.tzinfo else value
    parts = str(value).strip().split(":")
    h = int(parts[0])
    m = int(parts[1]) if len(parts) > 1 else 0
    sec = int(float(parts[2])) if len(parts) > 2 else 0
    return time(h, m, sec)


def apply_level_defaults(attrs: dict, *, instance: WorkItem | None = None) -> dict:
    """Fill sheet defaults and strip fields that do not belong on that level."""
    creating = instance is None

    def pick(key, default=None):
        if key in attrs:
            return attrs[key]
        if instance is not None:
            return getattr(instance, key)
        return default

    level = pick("okr_level", WorkItem.OKR_TASK) or WorkItem.OKR_TASK
    today = local_today()
    out = dict(attrs)

    if "due_on" in out:
        out["due_on"] = coerce_date(out["due_on"])
    if "start_on" in out:
        out["start_on"] = coerce_date(out["start_on"])
    if "end_on" in out:
        out["end_on"] = coerce_date(out["end_on"])
    if "remind_time" in out:
        out["remind_time"] = coerce_time(out["remind_time"])

    if level in {WorkItem.OKR_OBJECTIVE, WorkItem.OKR_KEY_RESULT}:
        out["importance"] = None
        out["urgency"] = None
        out["priority"] = ""
        out["remind_time"] = None

    if level == WorkItem.OKR_OBJECTIVE:
        start = out["start_on"] if "start_on" in out else pick("start_on")
        if creating and start is None:
            start = today
            out["start_on"] = start
        end = out["end_on"] if "end_on" in out else pick("end_on")
        if creating and end is None:
            end = (start or today) + timedelta(days=90)
            out["end_on"] = end
        if creating and (out.get("due_on") if "due_on" in out else pick("due_on")) is None:
            out["due_on"] = end
        out["theme"] = pick("theme") or ""
        out["okr_status"] = ""

    if level == WorkItem.OKR_KEY_RESULT:
        out["theme"] = pick("theme") or ""
        kr_st = pick("okr_status") or DEFAULT_KR_STATUS
        out["okr_status"] = kr_st
        if creating and pick("metric_current") is None:
            out["metric_current"] = 0
        if "okr_status" in attrs or (creating and "status" not in attrs):
            if kr_st == "active":
                out.setdefault("status", WorkItem.STATUS_IN_PROGRESS)
                if "status" not in attrs:
                    out["status"] = WorkItem.STATUS_IN_PROGRESS
            elif kr_st == "achieved_early":
                if "status" not in attrs:
                    out["status"] = WorkItem.STATUS_DONE
            else:
                if "status" not in attrs:
                    out["status"] = WorkItem.STATUS_DROPPED

    if level == WorkItem.OKR_INITIATIVE:
        out["importance"] = None
        out["urgency"] = None
        out["theme"] = ""
        out["okr_status"] = ""
        pri = pick("priority") or DEFAULT_INITIATIVE_PRIORITY
        out["priority"] = pri

    if level == WorkItem.OKR_TASK:
        out["priority"] = ""
        out["theme"] = ""
        out["okr_status"] = ""
        imp = pick("importance")
        urg = pick("urgency")
        if imp is None:
            imp = DEFAULT_TASK_IMPORTANCE
        if urg is None:
            urg = DEFAULT_TASK_URGENCY
        out["importance"] = imp
        out["urgency"] = urg
        due = out["due_on"] if "due_on" in out else pick("due_on")
        if creating and due is None:
            out["due_on"] = today
        if creating and not pick("status"):
            # A new task is something you are about to do: it starts «در حال انجام».
            out["status"] = WorkItem.STATUS_IN_PROGRESS

    return out


def proposal_defaults_for_task(*, chore: bool = False) -> dict:
    today = local_today()
    imp = DEFAULT_TASK_IMPORTANCE
    urg = DEFAULT_TASK_URGENCY
    status = WorkItem.STATUS_IN_PROGRESS
    return {
        "okr_level": WorkItem.OKR_TASK,
        "importance": imp,
        "urgency": urg,
        "status": status,
        "due_on": today.isoformat(),
        "priority": "",
        "theme": "",
        "is_project": False,
        "needs_confirm": True,
    }
