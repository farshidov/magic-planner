"""Transactional domain operations for strategic commitments."""

from datetime import date

from django.db.models import Count
from django.utils import timezone

from analytics.events import record_product_event
from graph.models import WorkItem, Workspace

from .models import PrimaryFocusAssignment, StrategicCommitment
from .recommendations import _is_complete_active_path, choose_must_win


class PlanningMutationError(Exception):
    def __init__(self, code: str, detail: str, status_code: int = 409, *, data=None):
        self.code = code
        self.detail = detail
        self.status_code = status_code
        self.data = data or {}
        super().__init__(detail)


def set_primary_focus(
    workspace, user, objective_id, expected_assignment_id, request=None,
    source=PrimaryFocusAssignment.SOURCE_USER,
):
    """Change the active focus while preserving every prior assignment."""
    from .models import PrimaryFocusAssignment

    current = (
        PrimaryFocusAssignment.objects.select_for_update()
        .filter(workspace=workspace, ended_at__isnull=True)
        .first()
    )
    current_id = str(current.pk) if current else None
    expected_id = str(expected_assignment_id) if expected_assignment_id else None
    if current_id != expected_id:
        raise PlanningMutationError(
            "stale_revision",
            "تمرکز اصلی هم‌زمان تغییر کرده است. صفحه را تازه کنید.",
            data={"current_assignment_id": current_id},
        )

    objective = None
    if objective_id is not None:
        objective = WorkItem.objects.filter(workspace=workspace, pk=objective_id).first()
        if objective is None:
            raise PlanningMutationError("objective_unavailable", "هدف پیدا نشد یا در دسترس نیست.")
        if objective.okr_level != WorkItem.OKR_OBJECTIVE:
            raise PlanningMutationError("objective_level_invalid", "فقط یک هدف می‌تواند تمرکز اصلی باشد.", 400)
        if objective.status not in WorkItem.STATUS_ACTIVE:
            raise PlanningMutationError("objective_ineligible", "هدف انتخاب‌شده فعال نیست.")

    same = current is not None and objective is not None and current.objective_id == objective.pk
    clearing_empty = current is None and objective is None
    if same or clearing_empty:
        return current

    now = timezone.now()
    if current:
        current.ended_at = now
        current.save(update_fields=["ended_at"])
    if objective is None:
        return None

    created = PrimaryFocusAssignment.objects.create(
        workspace=workspace,
        objective=objective,
        source=source,
        started_at=now,
        created_by=user,
    )
    record_product_event(
        workspace,
        "primary_focus_set",
        event_key=f"primary_focus_set:{created.pk}",
        entity_type="primary_focus",
        entity_id=created.pk,
        properties={"source": source},
        request=request,
    )
    return created


def active_commitment(workspace: Workspace, day: date, *, lock: bool = False):
    rows = StrategicCommitment.objects.filter(
        workspace=workspace,
        date=day,
        status__in=[StrategicCommitment.STATUS_PLANNED, StrategicCommitment.STATUS_ACTIVE],
    ).select_related("task", "primary_focus_assignment__objective")
    if lock:
        rows = rows.select_for_update(of=("self",))
    return rows.first()


def snapshot(workspace: Workspace, day: date):
    current = active_commitment(workspace, day)
    history = StrategicCommitment.objects.filter(workspace=workspace, date=day).select_related("task")[:20]
    return {
        "date": day.isoformat(),
        "current": commitment_data(current) if current else None,
        "history": [commitment_data(row) for row in history],
    }


def commitment_data(row):
    return {
        "id": str(row.id),
        "date": row.date.isoformat(),
        "task": task_data(row.task),
        "primary_focus_assignment_id": str(row.primary_focus_assignment_id) if row.primary_focus_assignment_id else None,
        "status": row.status,
        "source": row.source,
        "rescheduled_from_id": str(row.rescheduled_from_id) if row.rescheduled_from_id else None,
        "rescheduled_to_id": str(row.rescheduled_to_id) if row.rescheduled_to_id else None,
        "planned_at": row.planned_at.isoformat(),
        "completed_at": row.completed_at.isoformat() if row.completed_at else None,
    }


def task_data(task):
    return {
        "id": str(task.pk),
        "title": task.title,
        "okr_level": task.okr_level,
        "status": task.status,
        "due_on": task.due_on.isoformat() if task.due_on else None,
        "urgency": task.urgency,
        "importance": task.importance,
        "updated_at": task.updated_at.isoformat(),
        "user_pin_rank": task.user_pin_rank,
    }


def _eligible_task(workspace, task_id, day):
    task = (
        WorkItem.objects.filter(workspace=workspace, pk=task_id)
        .select_related("parent__parent__parent")
        .annotate(children_count_ann=Count("children"))
        .first()
    )
    if task is None:
        raise PlanningMutationError("task_unavailable", "این کار پیدا نشد یا در دسترس نیست.")
    if not _is_complete_active_path(task, day):
        raise PlanningMutationError(
            "task_ineligible",
            "برای Must Win، یک کار فعال در مسیر هدف ← نتیجه کلیدی ← ابتکار عمل لازم است.",
        )
    return task


def _focus_assignment(workspace):
    assignment = (
        PrimaryFocusAssignment.objects.filter(workspace=workspace, ended_at__isnull=True)
        .select_related("objective")
        .first()
    )
    if assignment and assignment.objective.status in WorkItem.STATUS_ACTIVE:
        return assignment
    return None


def _validate_date(day: date):
    if day < timezone.localdate():
        raise PlanningMutationError("date_in_past", "برای روز گذشته نمی‌توان Must Win جدید ساخت.", 400)


def set_commitment(
    workspace: Workspace,
    user,
    *,
    task_id,
    day: date,
    expected_id,
    source: str,
    request=None,
):
    _validate_date(day)
    recommendation = choose_must_win(workspace, day)
    recommended_task = recommendation["task"]
    old = active_commitment(workspace, day, lock=True)
    actual_id = str(old.pk) if old else None
    expected_string = str(expected_id) if expected_id else None
    if actual_id != expected_string:
        raise PlanningMutationError(
            "stale_revision",
            "Must Win هم‌زمان تغییر کرده است. آخرین وضعیت را بارگذاری کنید.",
        )
    if source not in dict(StrategicCommitment.SOURCE_CHOICES):
        raise PlanningMutationError("source_invalid", "مبدأ برنامه‌ریزی معتبر نیست.", 400)
    task = _eligible_task(workspace, task_id, day)
    if old and old.task_id == task.pk:
        return old, False

    if old:
        old.status = StrategicCommitment.STATUS_CANCELLED
        old.save(update_fields=["status", "updated_at"])

    commitment = StrategicCommitment.objects.create(
        workspace=workspace,
        date=day,
        task=task,
        primary_focus_assignment=_focus_assignment(workspace),
        source=source,
        status=StrategicCommitment.STATUS_PLANNED,
        planned_at=timezone.now(),
    )
    event_name = "must_win_changed" if old else "must_win_committed"
    overridden = bool(recommended_task and recommended_task.pk != task.pk)
    record_product_event(
        workspace,
        event_name,
        event_key=f"{event_name}:{commitment.pk}",
        entity_type="commitment",
        entity_id=commitment.pk,
        properties={"source": source, "overridden": overridden},
        request=request,
    )
    return commitment, True


def reschedule_commitment(workspace, old, day: date, request=None):
    _validate_date(day)
    if old.status not in {StrategicCommitment.STATUS_PLANNED, StrategicCommitment.STATUS_ACTIVE}:
        raise PlanningMutationError("commitment_not_active", "فقط Must Win فعال را می‌توان جابه‌جا کرد.")
    if old.date == day:
        raise PlanningMutationError("same_date", "این Must Win از قبل برای همین روز است.", 400)
    if active_commitment(workspace, day, lock=True):
        raise PlanningMutationError("day_already_has_must_win", "برای این روز یک Must Win دیگر ثبت شده است.")
    task = _eligible_task(workspace, old.task_id, day)
    new = StrategicCommitment.objects.create(
        workspace=workspace,
        date=day,
        task=task,
        primary_focus_assignment_id=old.primary_focus_assignment_id,
        source=old.source,
        status=StrategicCommitment.STATUS_PLANNED,
        rescheduled_from=old,
        planned_at=timezone.now(),
    )
    old.status = StrategicCommitment.STATUS_RESCHEDULED
    old.rescheduled_to = new
    old.save(update_fields=["status", "rescheduled_to", "updated_at"])
    record_product_event(
        workspace,
        "must_win_changed",
        event_key=f"must_win_rescheduled:{new.pk}",
        entity_type="commitment",
        entity_id=new.pk,
        properties={"source": old.source},
        request=request,
    )
    return new
