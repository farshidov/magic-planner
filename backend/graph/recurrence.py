"""When a repeating task is completed, leave it done and open the next occurrence.

The rule (chosen so rapid or repeated taps can never run a series ahead):

1. By default, only the occurrence of the *current period* can be completed. An
   occurrence's day is its ``due_on``, or its planned day when it only has a
   ``TaskSchedule``. For a daily series the current period is the account's
   local today (``local_today``, the profile time zone) or earlier; for a
   weekly series it is anything up to six days ahead, so "this week's" copy
   can be finished a few days early. Completing a later copy is refused with
   ``RecurrenceNotDue`` and a Persian message, and nothing changes. Refusing
   (rather than closing it silently) keeps the series alive: there is no
   scheduler, so closing the only open copy without a successor would end it.

2. The next occurrence is one step after the closed one, rolled forward step
   by step until it lands *after* local today. Finishing an overdue daily task
   therefore opens tomorrow's copy, not a chain of past copies.

3. A series never holds more than one open future occurrence: if an active
   copy whose day is after today already exists, nothing is spawned.

The sheet can explicitly finish a later occurrence with routine_action=early.
This consumes exactly that occurrence and preserves the scheduled cadence.
An explicit task finish ends the series in execution.services without spawning.
"""

from __future__ import annotations

from datetime import date, timedelta
from django.core import signing
from django.db import transaction
from django.db.models import Q
from django.db.models.deletion import ProtectedError
from django.utils import timezone

from .dates import jalali_pretty, local_today
from .models import WorkItem


class RecurrenceNotDue(Exception):
    code = "recurrence_not_due"

    def __init__(self, available_on: date):
        label = jalali_pretty(available_on).translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹"))
        self.detail = f"انجام این نوبت را از {label} می‌توانید ثبت کنید."
        super().__init__(self.detail)


def _step(recurrence: str) -> timedelta | None:
    if recurrence == WorkItem.RECUR_DAILY:
        return timedelta(days=1)
    if recurrence == WorkItem.RECUR_WEEKLY:
        return timedelta(days=7)
    return None


def _spawns(recurrence: str, okr_level) -> bool:
    return _step(recurrence) is not None and okr_level in {WorkItem.OKR_TASK, WorkItem.OKR_INITIATIVE, None}


def occurrence_day(item: WorkItem) -> date | None:
    """The day this copy is for: its due date, else its planned day."""
    if item.due_on is not None:
        return item.due_on
    from planning.task_schedules import planned_day

    return planned_day(item)


def completion_available_on(recurrence: str, day: date | None) -> date | None:
    """First eligible local date, shared by the API, Today and the write guard."""
    step = _step(recurrence)
    if step is None or day is None:
        return None
    return day - (step - timedelta(days=1))


def is_future_occurrence(item: WorkItem, today: date | None = None) -> bool:
    """True when this recurring copy belongs to a period that has not started yet."""
    if _step(item.recurrence) is None:
        return False
    start = completion_available_on(item.recurrence, occurrence_day(item))
    return start is not None and start > (today or local_today())


def ensure_completable(item: WorkItem, today: date | None = None, *, recurrence=None, okr_level=None, day=None) -> None:
    """Raise ``RecurrenceNotDue`` if completing ``item`` would run its series ahead.

    The keyword overrides let a serializer check values it is about to save.
    """
    recurrence = item.recurrence if recurrence is None else recurrence
    okr_level = item.okr_level if okr_level is None else okr_level
    if not _spawns(recurrence, okr_level):
        return
    start = completion_available_on(recurrence, occurrence_day(item) if day is None else day)
    if start is not None and start > (today or local_today()):
        raise RecurrenceNotDue(start)


def _after_today(day: date, step: timedelta, today: date) -> date:
    while day <= today:
        day += step
    return day


def next_due(item: WorkItem, today: date | None = None):
    step = _step(item.recurrence)
    if step is None:
        return None
    today = today or local_today()
    return _after_today((item.due_on or today) + step, step, today)


@transaction.atomic
def spawn_next_occurrence(item: WorkItem) -> WorkItem | None:
    if not _spawns(item.recurrence, item.okr_level):
        return None
    from .lifecycle import closed_ancestor
    if item.parent_id:
        # Never under a closed ancestor: re-read the chain inside this transaction.
        fresh = WorkItem.objects.select_related("parent__parent__parent").filter(pk=item.pk).first()
        if fresh is None or closed_ancestor(fresh) is not None:
            return None
    from planning.models import TaskSchedule
    today = local_today()
    step = _step(item.recurrence)
    schedule = TaskSchedule.objects.filter(work_item=item, workspace=item.workspace).first()
    due = next_due(item, today)
    planned = _after_today(schedule.planned_on + step, step, today) if schedule else None
    if item.series_id:
        # A routine is its series, not its title: two routines with one name stay apart.
        series = WorkItem.objects.filter(
            workspace=item.workspace, series_id=item.series_id, status__in=WorkItem.STATUS_ACTIVE,
        ).exclude(pk=item.pk)
    else:
        series = WorkItem.objects.filter(
            workspace=item.workspace,
            parent=item.parent,
            title=item.title,
            recurrence=item.recurrence,
            status__in=WorkItem.STATUS_ACTIVE,
        ).exclude(pk=item.pk)
    # Both candidate days are after today, so this also covers exact duplicates.
    if series.filter(Q(due_on__gt=today) | Q(due_on__isnull=True, task_schedule__planned_on__gt=today)).exists():
        return None
    spawned = WorkItem.objects.create(
        workspace=item.workspace,
        parent=item.parent,
        title=item.title,
        body=item.body,
        okr_level=item.okr_level or WorkItem.OKR_TASK,
        is_project=item.is_project,
        status=WorkItem.STATUS_NOT_STARTED,
        due_on=None if schedule and item.due_on is None else due,
        primary_context_id=item.primary_context_id,
        task_pattern_id=item.task_pattern_id,
        field_provenance=item.field_provenance,
        remind_time=item.remind_time,
        priority=item.priority,
        urgency=item.urgency,
        importance=item.importance,
        metric_target=item.metric_target,
        metric_current=0 if item.metric_target is not None else None,
        metric_unit=item.metric_unit,
        recurrence=item.recurrence,
        recurrence_anchor=item.recurrence_anchor or item.due_on or today,
        series_id=item.series_id,
        estimated_minutes=item.estimated_minutes if (item.okr_level or WorkItem.OKR_TASK) == WorkItem.OKR_TASK else None,
    )
    if schedule:
        TaskSchedule.objects.create(workspace=item.workspace, work_item=spawned, planned_on=planned,
            start_time=schedule.start_time, duration_minutes=schedule.duration_minutes,
            timezone_name=schedule.timezone_name, source=schedule.source, remind_basis=schedule.remind_basis)
    spawned.related_contexts.set(item.related_contexts.all(), through_defaults={'workspace': item.workspace})
    spawned._occurrence_day = spawned.due_on or planned
    return spawned


class RecurrenceConflict(Exception):
    pass


def make_undo_token(item, spawned_id, previous_status):
    return signing.dumps({
        "item": str(item.pk),
        "workspace": str(item.workspace_id),
        "revision": item.revision,
        "successor": str(spawned_id),
        "previous_status": previous_status,
    }, salt="recurrence-undo")


def read_undo_token(item, token, status):
    try:
        payload = signing.loads(token, salt="recurrence-undo", max_age=60)
    except (signing.BadSignature, TypeError, AttributeError):
        raise RecurrenceConflict("نشانهٔ لغو نامعتبر است یا منقضی شده است.")
    if (
        item.status != WorkItem.STATUS_DONE
        or payload["item"] != str(item.pk)
        or payload["workspace"] != str(item.workspace_id)
        or payload["revision"] != item.revision
        or payload["previous_status"] != status
    ):
        raise RecurrenceConflict("کار از زمان انجام تغییر کرده است.")
    return payload["successor"]


def remove_unused_successor(workspace, spawned_id, *, suspend_batch=None):
    """Lock and discard the successor only while it is still untouched."""
    spawned = WorkItem.objects.select_for_update().filter(workspace=workspace, pk=spawned_id).first()
    if spawned is None:
        if suspend_batch:
            raise RecurrenceConflict("کار تکرارشوندهٔ بعدی برای اصلاح پیدا نشد.")
        return
    if (
        spawned.status != WorkItem.STATUS_NOT_STARTED
        or spawned.revision != 1
        or spawned.children.exists()
        or spawned.execution_records.exists()
        or spawned.strategic_commitments.exists()
        or spawned.focus_blocks.exists()
    ):
        raise RecurrenceConflict("کار تکرارشوندهٔ بعدی استفاده شده است؛ این تغییر دیگر قابل لغو نیست.")
    if suspend_batch:
        # Keep the original revision so reactivation still counts as untouched.
        WorkItem.objects.filter(pk=spawned.pk).update(deleted_at=timezone.now(), deleted_batch=suspend_batch)
    else:
        try:
            spawned.delete()
        except ProtectedError:
            raise RecurrenceConflict("کار تکرارشوندهٔ بعدی سابقه پیدا کرده است؛ این تغییر دیگر قابل لغو نیست.")


def restore_suspended_successor(workspace, spawned_id, suspend_batch):
    query = WorkItem.all_objects.filter(
        workspace=workspace, pk=spawned_id, deleted_batch=suspend_batch, deleted_at__isnull=False,
    )
    spawned = query.select_for_update().first()
    if spawned is None:
        raise RecurrenceConflict("کار تکرارشوندهٔ بعدی برای بازگرداندن پیدا نشد.")
    from planning.models import TaskSchedule
    from planning.task_schedules import has_schedule_overlap

    schedule = TaskSchedule.objects.filter(workspace=workspace, work_item=spawned).first()
    if schedule and schedule.start_time and has_schedule_overlap(
        workspace, schedule.planned_on, schedule.start_time, schedule.duration_minutes or 0, work_item=spawned,
    ):
        raise RecurrenceConflict("زمان کار تکرارشوندهٔ بعدی دیگر در دسترس نیست.")

    from .hierarchy import can_attach
    parent = WorkItem.objects.filter(workspace=workspace, pk=spawned.parent_id).first()
    if spawned.parent_id and (parent is None or not can_attach(spawned.okr_level, parent.okr_level)):
        query.update(parent_id=None)
    query.update(deleted_at=None, deleted_batch=None)
    spawned.refresh_from_db()
    return spawned
