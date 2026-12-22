"""What happens to routines when something above them closes or reopens.

One rule for every surface (Today, reminders, push, calendar, digests, assistant,
recurrence): work is *live* only while every ancestor is active. Two outcomes when
an ancestor closes, decided with the user on 15 Dec 2026:

* An initiative that becomes **done** ends its direct routines for good: each open
  daily/weekly child becomes ``dropped`` with ``recurrence=none`` and the stop
  reason ``initiative_completed``. Reopening the initiative later keeps them ended;
  only an explicit restart (``restart_routine``) or the immediate undo brings one back.
* Any other close (an initiative **dropped**, a goal or key result closed) only
  **pauses** what is below it: rows are not rewritten, the live rule silences them,
  and the ancestor records the pause interval in ``pause_log`` so paused days never
  count as missed. Reopening resumes each routine from its next occurrence, with no
  backlog of past copies or reminders.

History (completed copies, their ``completed_at``, execution evidence, sent
deliveries) is never rewritten on either path.
"""

from __future__ import annotations

from datetime import date, timedelta

from django.core import signing
from django.db.models import Q
from django.utils import timezone
from rest_framework import status as http
from rest_framework.exceptions import APIException

from .dates import local_today
from .models import WorkItem

ACTIVE = WorkItem.STATUS_ACTIVE
RECURRING = (WorkItem.RECUR_DAILY, WorkItem.RECUR_WEEKLY)
STOP_INITIATIVE_COMPLETED = "initiative_completed"
STATE_ACTIVE, STATE_PAUSED, STATE_ENDED = "active", "paused", "ended"
# The hierarchy is objective → key result → initiative → task, so three ancestors at most.
MAX_DEPTH = 3

MESSAGES = {
    "initiative_completed": "این ابتکار عمل انجام شده است؛ تکرار کارهای زیر آن پایان یافته.",
    "routine_paused": "تکرار این کار موقتاً متوقف است، چون کارِ بالای آن بسته شده است. با بازکردن آن، تکرار از نوبت بعدی ادامه پیدا می‌کند.",
    "routine_ended": "تکرار این وظیفه با پایان ابتکار عمل پایان یافته است. برای ادامه، «شروع دوبارهٔ تکرار» را بزنید.",
    "closure_undo_conflict": "از زمان پایان ابتکار عمل چیزی تغییر کرده است؛ لغو ممکن نیست.",
    "restart_blocked": "تا وقتی کارِ بالای این وظیفه بسته است، تکرار آن دوباره شروع نمی‌شود.",
}


class LifecycleConflict(APIException):
    status_code = http.HTTP_409_CONFLICT
    default_code = "lifecycle_conflict"

    def __init__(self, code: str, detail: str | None = None):
        self.code = code
        super().__init__({"detail": detail or MESSAGES.get(code, code), "code": code})


# --- the live rule ----------------------------------------------------------------

def live_chain_q(prefix: str = "") -> Q:
    """Queryset form of :func:`closed_ancestor` (no ancestor closed, up to the max depth)."""
    q = Q()
    path = prefix
    levels = []
    for _ in range(MAX_DEPTH):
        path = f"{path}parent__"
        levels.append(path)
    # Build from the top: ancestor k is null, or active and (ancestor k+1 is null, or ...).
    inner = Q(**{f"{levels[-1]}isnull": True}) | Q(**{f"{levels[-1]}status__in": ACTIVE})
    for path in reversed(levels[:-1]):
        inner = Q(**{f"{path}isnull": True}) | (Q(**{f"{path}status__in": ACTIVE}) & inner)
    return q & inner


def closed_ancestor(item: WorkItem) -> WorkItem | None:
    """The nearest ancestor that is not active (or part of a cycle), else None."""
    seen = {item.pk}
    node = item.parent if item.parent_id else None
    while node is not None:
        if node.pk in seen or node.status not in ACTIVE or node.deleted_at is not None:
            return node
        seen.add(node.pk)
        node = node.parent if node.parent_id else None
    return None


def chain_closed_from(parent: WorkItem | None) -> WorkItem | None:
    """Like :func:`closed_ancestor`, for a would-be parent (the parent itself counts)."""
    seen = set()
    node = parent
    while node is not None:
        if node.pk in seen or node.status not in ACTIVE or node.deleted_at is not None:
            return node
        seen.add(node.pk)
        node = node.parent if node.parent_id else None
    return None


def closure_code(closed: WorkItem | None) -> str | None:
    if closed is None:
        return None
    if closed.okr_level == WorkItem.OKR_INITIATIVE and closed.status == WorkItem.STATUS_DONE:
        return "initiative_completed"
    return "routine_paused"


class ChainIndex:
    """One query per workspace instead of a walk per row: pk -> (parent_id, status)."""

    def __init__(self, workspace_ids):
        rows = WorkItem.objects.filter(workspace_id__in=list(workspace_ids)).values_list(
            "pk", "parent_id", "status", "okr_level")
        self.rows = {pk: (parent, status, level) for pk, parent, status, level in rows}

    def closed(self, parent_id):
        seen = set()
        node = parent_id
        while node is not None:
            row = self.rows.get(node)
            if row is None or node in seen or row[1] not in ACTIVE:
                return node, (row[1] if row else None), (row[2] if row else None)
            seen.add(node)
            node = row[0]
        return None

    def state(self, item) -> str | None:
        if item.recurrence_stop_reason:
            return STATE_ENDED
        if item.recurrence not in RECURRING:
            return None
        if item.status in ACTIVE and self.closed(item.parent_id):
            return STATE_PAUSED
        return STATE_ACTIVE


def routine_state(item: WorkItem) -> str | None:
    if item.recurrence_stop_reason:
        return STATE_ENDED
    if item.recurrence not in RECURRING:
        return None
    if item.status in ACTIVE and closed_ancestor(item) is not None:
        return STATE_PAUSED
    return STATE_ACTIVE


# --- write guards -------------------------------------------------------------------

def guard_write(instance: WorkItem | None, attrs: dict, *, allow_stopped=False) -> None:
    """Refuse writes that would make routine work live under a closed ancestor."""
    status = attrs.get("status", instance.status if instance else WorkItem.STATUS_NOT_STARTED)
    recurrence = attrs.get("recurrence", instance.recurrence if instance else WorkItem.RECUR_NONE)
    if instance is not None and instance.recurrence_stop_reason and not allow_stopped:
        if "status" in attrs and attrs["status"] != instance.status:
            raise LifecycleConflict("routine_ended")
        if attrs.get("recurrence") in RECURRING:
            raise LifecycleConflict("routine_ended")
    if recurrence not in RECURRING:
        return
    parent = attrs["parent"] if "parent" in attrs else (instance.parent if instance and instance.parent_id else None)
    becoming_live = (
        instance is None
        or ("parent" in attrs and attrs["parent"] != (instance.parent if instance.parent_id else None))
        or (instance.recurrence not in RECURRING)
        or (instance.status not in ACTIVE and status in ACTIVE)
    )
    completing = instance is not None and instance.status != WorkItem.STATUS_DONE and status == WorkItem.STATUS_DONE
    if (becoming_live and status in ACTIVE) or completing:
        closed = chain_closed_from(parent)
        if closed is not None:
            raise LifecycleConflict(closure_code(closed))


# --- transitions --------------------------------------------------------------------

def _occurrence_on_or_after(day: date, recurrence: str, today: date) -> date:
    step = 1 if recurrence == WorkItem.RECUR_DAILY else 7
    if day >= today:
        return day
    return day + timedelta(days=step * -(-(today - day).days // step))


def stop_routines(initiative: WorkItem, now=None) -> list[dict]:
    """End the direct routines of a completed initiative. Returns what changed (for undo)."""
    from push_notifications.models import ItemPushDelivery

    now = now or timezone.now()
    children = list(
        WorkItem.objects.select_for_update().filter(
            workspace_id=initiative.workspace_id, parent_id=initiative.pk, status__in=ACTIVE,
            recurrence__in=RECURRING,
        ).filter(Q(okr_level=WorkItem.OKR_TASK) | Q(okr_level__isnull=True)).order_by("pk")
    )
    changed = []
    for child in children:
        before = (child.status, child.recurrence)
        child.status = WorkItem.STATUS_DROPPED
        child.recurrence_stopped_from = child.recurrence
        child.recurrence = WorkItem.RECUR_NONE
        child.recurrence_stop_reason = STOP_INITIATIVE_COMPLETED
        child.recurrence_stopped_at = now
        child.save(update_fields=[
            "status", "recurrence", "recurrence_stopped_from", "recurrence_stop_reason", "recurrence_stopped_at",
        ])
        changed.append({"id": str(child.pk), "status": before[0], "recurrence": before[1], "revision": child.revision})
    ids = [child.pk for child in children]
    if ids:
        ItemPushDelivery.objects.filter(work_item_id__in=ids, status=ItemPushDelivery.STATUS_SCHEDULED).update(
            status=ItemPushDelivery.STATUS_SKIPPED, error_code=STOP_INITIATIVE_COMPLETED)
        _cancel_future_plans(initiative.workspace, ids, now)
    return changed


def _cancel_future_plans(workspace, task_ids, now):
    from execution.models import FocusBlock
    from planning.models import StrategicCommitment

    today = local_today()
    for block in FocusBlock.objects.select_for_update().filter(
        workspace=workspace, task_id__in=task_ids, status=FocusBlock.STATUS_PLANNED, scheduled_start__gt=now,
    ):
        block.status = FocusBlock.STATUS_CANCELLED
        block.sync_version += 1
        block.save(update_fields=["status", "sync_version", "updated_at"])
        from calendar_sync.mirror import queue_focus_block_mirror

        queue_focus_block_mirror(block)
    StrategicCommitment.objects.filter(
        workspace=workspace, task_id__in=task_ids, date__gte=today,
        status__in=[StrategicCommitment.STATUS_PLANNED, StrategicCommitment.STATUS_ACTIVE],
    ).update(status=StrategicCommitment.STATUS_CANCELLED, updated_at=now)


def _open_pause(item: WorkItem, now) -> None:
    log = list(item.pause_log or [])
    if log and log[-1].get("end") is None:
        return
    log.append({"start": now.isoformat(), "end": None, "status": item.status})
    WorkItem.objects.filter(pk=item.pk).update(pause_log=log)
    item.pause_log = log


def _close_pause(item: WorkItem, now) -> None:
    log = list(item.pause_log or [])
    if not log or log[-1].get("end") is not None:
        return
    log[-1] = {**log[-1], "end": now.isoformat()}
    WorkItem.objects.filter(pk=item.pk).update(pause_log=log)
    item.pause_log = log


def resume_descendants(item: WorkItem, today: date | None = None) -> int:
    """After a reopen: move each paused routine below to its next occurrence (no backlog)."""
    from planning.models import TaskSchedule

    today = today or local_today()
    ids = item.descendant_ids()
    moved = 0
    # The workspace lock serializes changes. Ancestors are nullable outer joins,
    # so PostgreSQL must lock only the routines we are moving.
    rows = WorkItem.objects.select_for_update(of=("self",)).select_related("parent__parent__parent").filter(
        pk__in=ids, status__in=ACTIVE, recurrence__in=RECURRING,
    ).order_by("pk")
    for row in rows:
        if closed_ancestor(row) is not None:
            continue  # still paused by another closed ancestor
        fields = []
        if row.due_on and row.due_on < today:
            row.due_on = _occurrence_on_or_after(row.due_on, row.recurrence, today)
            fields.append("due_on")
        schedule = TaskSchedule.objects.select_for_update().filter(work_item=row, workspace_id=row.workspace_id).first()
        schedule_moved = False
        if schedule and schedule.planned_on and schedule.planned_on < today:
            schedule.planned_on = _occurrence_on_or_after(schedule.planned_on, row.recurrence, today)
            schedule.save(update_fields=["planned_on"])
            schedule_moved = True
        if fields:
            row.save(update_fields=fields)
        elif schedule_moved:
            row.save(update_fields=["updated_at"])  # new revision, so reminders re-plan
        if fields or schedule_moved:
            moved += 1
    return moved


def after_status_change(item: WorkItem, previous_status: str, *, undoing=False, now=None) -> dict:
    """Run the closure side effects of ``item`` moving from ``previous_status``. Returns a receipt."""
    now = now or timezone.now()
    receipt = {}
    if previous_status == item.status:
        return receipt
    was_active, is_active = previous_status in ACTIVE, item.status in ACTIVE
    has_children = item.okr_level in {WorkItem.OKR_OBJECTIVE, WorkItem.OKR_KEY_RESULT, WorkItem.OKR_INITIATIVE}
    if not has_children:
        return receipt
    if item.okr_level == WorkItem.OKR_INITIATIVE and item.status == WorkItem.STATUS_DONE:
        stopped = stop_routines(item, now)
        if stopped:
            receipt["stopped"] = stopped
    if was_active and not is_active:
        _open_pause(item, now)
    elif is_active and not was_active:
        _close_pause(item, now)
        if not undoing:
            receipt["resumed"] = resume_descendants(item)
    return receipt


def restart_routine(item: WorkItem, today: date | None = None) -> WorkItem:
    """The explicit «شروع دوبارهٔ تکرار» for a routine ended with its initiative."""
    if not item.recurrence_stop_reason or item.recurrence_stopped_from not in RECURRING:
        raise LifecycleConflict("restart_blocked", "این وظیفه تکرار متوقف‌شده‌ای ندارد.")
    if closed_ancestor(item) is not None:
        raise LifecycleConflict("restart_blocked")
    today = today or local_today()
    item.recurrence = item.recurrence_stopped_from
    item.status = WorkItem.STATUS_NOT_STARTED
    if item.due_on:
        item.due_on = _occurrence_on_or_after(item.due_on, item.recurrence, today)
    item.recurrence_stop_reason = ""
    item.recurrence_stopped_from = ""
    item.recurrence_stopped_at = None
    item.save(update_fields=[
        "recurrence", "status", "due_on", "recurrence_stop_reason", "recurrence_stopped_from", "recurrence_stopped_at",
    ])
    return item


# --- undo of a completion that ended routines ---------------------------------------

CLOSURE_SALT = "closure-undo"


def make_closure_token(initiative: WorkItem, previous_status: str, stopped: list[dict]) -> str:
    return signing.dumps({
        "item": str(initiative.pk), "workspace": str(initiative.workspace_id), "revision": initiative.revision,
        "previous_status": previous_status, "stopped": stopped,
    }, salt=CLOSURE_SALT)


def undo_closure(initiative: WorkItem, token: str, status: str) -> list[str]:
    """Restore the routines this completion ended, all or nothing. Raises LifecycleConflict."""
    try:
        payload = signing.loads(token, salt=CLOSURE_SALT, max_age=120)
    except (signing.BadSignature, TypeError, AttributeError):
        raise LifecycleConflict("closure_undo_conflict", "نشانهٔ لغو نامعتبر است یا منقضی شده است.")
    if (
        payload.get("item") != str(initiative.pk) or payload.get("workspace") != str(initiative.workspace_id)
        or payload.get("revision") != initiative.revision or initiative.status != WorkItem.STATUS_DONE
        or payload.get("previous_status") != status
    ):
        raise LifecycleConflict("closure_undo_conflict")
    entries = sorted(payload.get("stopped") or [], key=lambda row: row["id"])
    rows = {str(row.pk): row for row in WorkItem.objects.select_for_update().filter(
        workspace_id=initiative.workspace_id, pk__in=[entry["id"] for entry in entries]).order_by("pk")}
    for entry in entries:
        row = rows.get(entry["id"])
        if row is None or row.revision != entry["revision"] or row.recurrence_stop_reason != STOP_INITIATIVE_COMPLETED:
            raise LifecycleConflict("closure_undo_conflict")
    for entry in entries:
        row = rows[entry["id"]]
        row.status = entry["status"]
        row.recurrence = entry["recurrence"]
        row.recurrence_stop_reason = ""
        row.recurrence_stopped_from = ""
        row.recurrence_stopped_at = None
        row.save(update_fields=[
            "status", "recurrence", "recurrence_stop_reason", "recurrence_stopped_from", "recurrence_stopped_at",
        ])
    return [entry["id"] for entry in entries]
