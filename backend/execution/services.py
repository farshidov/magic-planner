"""Transactional domain operations for execution evidence and undo."""

from datetime import timedelta
import uuid

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from analytics.events import record_product_event
from graph.models import WorkItem, Workspace
from graph.recurrence import (
    RecurrenceConflict, RecurrenceNotDue, ensure_completable, remove_unused_successor, restore_suspended_successor, spawn_next_occurrence,
)
from planning.models import PrimaryFocusAssignment, StrategicCommitment

from .models import ExecutionRecord, FocusBlock


class ExecutionMutationError(Exception):
    def __init__(self, code, detail, status_code=409):
        self.code = code
        self.detail = detail
        self.status_code = status_code
        super().__init__(detail)


def _stale(task, expected):
    if task.updated_at != expected:
        raise ExecutionMutationError(
            "stale_revision",
            "این کار هم‌زمان تغییر کرده است. تازه‌سازی کنید و دوباره گزارش دهید.",
        )


def _active_commitment(workspace, task):
    today = timezone.localdate()
    return (
        StrategicCommitment.objects.filter(
            workspace=workspace,
            task=task,
            date=today,
            status__in=[StrategicCommitment.STATUS_PLANNED, StrategicCommitment.STATUS_ACTIVE],
        )
        .select_for_update(of=("self",))
        .order_by("-planned_at")
        .first()
    )


def _latest_correction_target(workspace, task, target_id):
    if not target_id:
        return None
    target = ExecutionRecord.objects.select_for_update().filter(
        workspace=workspace, task=task, pk=target_id, kind__in=["checkin", "correction"]
    ).first()
    if target is None:
        raise ExecutionMutationError("checkin_unavailable", "گزارش قبلی پیدا نشد.", 404)
    if hasattr(target, "undo_record") or target.corrections.exists():
        raise ExecutionMutationError("checkin_already_revised", "این گزارش قبلاً اصلاح یا لغو شده است.")
    if ExecutionRecord.objects.filter(task=task, created_at__gt=target.created_at).exists():
        raise ExecutionMutationError("checkin_not_latest", "برای اصلاح، ابتدا آخرین گزارش کار را انتخاب کنید.")
    return target


def _event_for_result(workspace, request, record):
    if record.kind == ExecutionRecord.KIND_CORRECTION:
        event = "execution_corrected"
    else:
        event = {
            ExecutionRecord.RESULT_DONE: "execution_confirmed",
            ExecutionRecord.RESULT_PARTLY: "execution_partly",
            ExecutionRecord.RESULT_DID_NOT_START: "execution_not_started",
        }[record.result]
    properties = {"result": record.result}
    if record.actual_minutes is not None:
        minutes = record.actual_minutes
        properties["duration_bucket"] = (
            "under_15" if minutes < 15 else "15_30" if minutes < 30 else "30_60" if minutes < 60 else "over_60"
        )
    record_product_event(
        workspace,
        event,
        event_key=f"execution:{record.pk}",
        entity_type="checkin",
        entity_id=record.pk,
        properties=properties,
        request=request,
    )


@transaction.atomic
def record_checkin(workspace, user, values, key, request):
    """Apply execution evidence, task/commitment state, recurrence, and audit event atomically."""
    Workspace.objects.select_for_update().get(pk=workspace.pk)
    task = WorkItem.objects.select_for_update().filter(workspace=workspace, pk=values["task_id"]).first()
    if task is None:
        raise ExecutionMutationError("task_unavailable", "این کار پیدا نشد.", 404)
    if task.okr_level != WorkItem.OKR_TASK:
        raise ExecutionMutationError("task_level_required", "گزارش اجرا فقط برای وظیفه ثبت می‌شود.", 400)
    if task.status == WorkItem.STATUS_DECOMPOSED:
        raise ExecutionMutationError("task_decomposed", "این کار به کارهای کوچک‌تر شکسته شده است؛ گزارش تازه را روی آن‌ها ثبت کنید.")

    _stale(task, values["expected_updated_at"])
    correction_target = _latest_correction_target(workspace, task, values.get("corrects_id"))
    commitment = correction_target.commitment if correction_target else _active_commitment(workspace, task)
    focus_block_id = values.get("focus_block_id")
    if correction_target:
        if focus_block_id and focus_block_id != correction_target.focus_block_id:
            raise ExecutionMutationError("focus_block_mismatch", "اصلاح گزارش باید به همان برنامه وصل بماند.")
        focus_block_id = correction_target.focus_block_id
    focus_block = None
    if focus_block_id:
        focus_block = FocusBlock.objects.select_for_update().filter(
            workspace=workspace, task=task, pk=focus_block_id
        ).first()
        if focus_block is None:
            raise ExecutionMutationError("focus_block_unavailable", "این برنامه برای همین کار در دسترس نیست.")
        is_correction = bool(correction_target and correction_target.focus_block_id == focus_block.pk)
        if focus_block.status == FocusBlock.STATUS_CANCELLED or (
            focus_block.status == FocusBlock.STATUS_UNSCHEDULED and not is_correction
        ) or (
            focus_block.status == FocusBlock.STATUS_CONFIRMED_WORKED and not is_correction
        ):
            raise ExecutionMutationError("focus_block_resolved", "این برنامه دیگر برای ثبت گزارش باز نیست.")

    result = values["result"]
    previous_status = task.status
    previous_commitment_status = commitment.status if commitment else ""
    previous_commitment_completed_at = commitment.completed_at if commitment else None
    previous_focus_block_status = focus_block.status if focus_block else ""
    if correction_target and result == ExecutionRecord.RESULT_DID_NOT_START:
        desired_status = correction_target.previous_status
        desired_commitment_status = correction_target.previous_commitment_status
        desired_commitment_completed_at = correction_target.previous_commitment_completed_at
    elif result == ExecutionRecord.RESULT_DONE:
        desired_status = WorkItem.STATUS_DONE
        desired_commitment_status = StrategicCommitment.STATUS_COMPLETED
        desired_commitment_completed_at = timezone.now()
    elif result == ExecutionRecord.RESULT_PARTLY:
        desired_status = WorkItem.STATUS_IN_PROGRESS
        desired_commitment_status = correction_target.previous_commitment_status if correction_target else previous_commitment_status
        desired_commitment_completed_at = correction_target.previous_commitment_completed_at if correction_target else previous_commitment_completed_at
    else:
        desired_status = previous_status
        desired_commitment_status = previous_commitment_status
        desired_commitment_completed_at = previous_commitment_completed_at

    from graph.lifecycle import RECURRING, LifecycleConflict, guard_write

    action = values.get("routine_action")
    if action and (task.recurrence not in RECURRING or previous_status not in WorkItem.STATUS_ACTIVE
                   or desired_status != WorkItem.STATUS_DONE or correction_target):
        raise ExecutionMutationError("routine_not_active", "این نوبت دیگر باز نیست. کار را تازه‌سازی کنید.")
    # Only the explicit choice in the item sheet can complete a future turn.
    # A regular tap, push or replay still uses the normal recurrence guard.

    if desired_status != previous_status:
        # Same rule as PATCH: a routine ended with its initiative, or one paused under a
        # closed ancestor, can't be completed or reopened here (no evidence, no successor).
        try:
            guard_write(
                WorkItem.objects.select_related("parent__parent__parent").get(pk=task.pk),
                {"status": desired_status},
            )
        except LifecycleConflict as error:
            raise ExecutionMutationError(error.code, error.detail["detail"]) from error
    if not action and desired_status == WorkItem.STATUS_DONE and previous_status != WorkItem.STATUS_DONE:
        try:
            ensure_completable(task)
        except RecurrenceNotDue as error:
            raise ExecutionMutationError(error.code, error.detail) from error

    record_id = uuid.uuid4()
    previous_successor = correction_target.spawned_item_id if correction_target else None
    if previous_successor and desired_status != WorkItem.STATUS_DONE:
        try:
            remove_unused_successor(workspace, previous_successor, suspend_batch=record_id)
        except RecurrenceConflict as exc:
            raise ExecutionMutationError("recurrence_already_used", str(exc)) from exc

    now = timezone.now()
    ended_recurrence = task.recurrence if action == "finish" else None
    ended_remind_time = task.remind_time if ended_recurrence else None
    if task.status != desired_status:
        task.status = desired_status
        fields = ["status", "updated_at"]
        if ended_recurrence:
            task.recurrence_stopped_from = ended_recurrence
            task.recurrence = WorkItem.RECUR_NONE
            task.remind_time = None
            fields.extend(["recurrence", "remind_time", "recurrence_stopped_from"])
        task.save(update_fields=fields)
    else:
        task.refresh_from_db(fields=["updated_at"])
    if commitment and (commitment.status != desired_commitment_status or commitment.completed_at != desired_commitment_completed_at):
        commitment.status = desired_commitment_status
        commitment.completed_at = desired_commitment_completed_at
        commitment.save(update_fields=["status", "completed_at", "updated_at"])
    if focus_block:
        focus_block.status = (
            FocusBlock.STATUS_UNSCHEDULED
            if result == ExecutionRecord.RESULT_DID_NOT_START
            else FocusBlock.STATUS_CONFIRMED_WORKED
        )
        focus_block.sync_version += 1
        focus_block.save(update_fields=["status", "sync_version", "updated_at"])
        from calendar_sync.mirror import queue_focus_block_mirror

        queue_focus_block_mirror(focus_block)

    spawned = None
    was_done = previous_status == WorkItem.STATUS_DONE
    if desired_status == WorkItem.STATUS_DONE and not was_done:
        spawned = spawn_next_occurrence(task)
    record = ExecutionRecord.objects.create(
        id=record_id,
        workspace=workspace,
        task=task,
        commitment=commitment,
        actor=user,
        kind=ExecutionRecord.KIND_CORRECTION if correction_target else ExecutionRecord.KIND_CHECKIN,
        ended_recurrence=ended_recurrence,
        ended_remind_time=ended_remind_time,
        result=result,
        actual_minutes=values.get("actual_minutes"),
        estimated_minutes_snapshot=(
            correction_target.estimated_minutes_snapshot
            if correction_target
            else task.estimated_minutes
        ),
        duration_source=values.get("duration_source"),
        friction=values.get("friction", ""),
        reported_at=now,
        reported_on=timezone.localdate(now),
        expected_revision=values["expected_updated_at"],
        resulting_revision=task.updated_at,
        previous_status=previous_status,
        previous_commitment_status=previous_commitment_status,
        previous_commitment_completed_at=previous_commitment_completed_at,
        previous_focus_block_status=previous_focus_block_status,
        focus_block=focus_block,
        corrects=correction_target,
        spawned_item_id=spawned.pk if spawned else previous_successor if desired_status == WorkItem.STATUS_DONE else None,
        idempotency_key=key,
    )
    _event_for_result(workspace, request, record)
    if result == ExecutionRecord.RESULT_DONE and commitment:
        record_product_event(
            workspace,
            "must_win_completed",
            event_key=f"must_win_completed:{commitment.pk}",
            entity_type="commitment",
            entity_id=commitment.pk,
            properties={"source": commitment.source},
            request=request,
        )
    if result in {ExecutionRecord.RESULT_DONE, ExecutionRecord.RESULT_PARTLY}:
        focus_defined = PrimaryFocusAssignment.objects.filter(workspace=workspace).exists()
        commitment_defined = StrategicCommitment.objects.filter(
            workspace=workspace,
            status__in=[
                StrategicCommitment.STATUS_PLANNED,
                StrategicCommitment.STATUS_ACTIVE,
                StrategicCommitment.STATUS_COMPLETED,
                StrategicCommitment.STATUS_MISSED,
            ],
        ).exists()
        if focus_defined and commitment_defined:
            record_product_event(
                workspace,
                "activation_achieved",
                event_key=f"activation_achieved:{workspace.pk}",
                entity_type="checkin",
                entity_id=record.pk,
                properties={"result": result},
                request=request,
            )
    return record, task, commitment, spawned


@transaction.atomic
def undo_checkin(workspace, user, record_id, expected_updated_at, key, request):
    """Reverse the latest check-in and restore task/commitment state atomically."""
    Workspace.objects.select_for_update().get(pk=workspace.pk)
    record = ExecutionRecord.objects.select_for_update(of=("self",)).select_related("task", "commitment", "focus_block", "corrects").filter(
        workspace=workspace,
        pk=record_id,
        kind__in=[ExecutionRecord.KIND_CHECKIN, ExecutionRecord.KIND_CORRECTION],
    ).first()
    if record is None:
        raise ExecutionMutationError("checkin_unavailable", "گزارش قبلی پیدا نشد.", 404)
    task = WorkItem.objects.select_for_update().filter(workspace=workspace, pk=record.task_id).first()
    if task is None:
        raise ExecutionMutationError("task_unavailable", "این کار پیدا نشد.", 404)
    _stale(task, expected_updated_at)
    if hasattr(record, "undo_record") or record.corrections.exists():
        raise ExecutionMutationError("checkin_already_revised", "این گزارش قبلاً اصلاح یا لغو شده است.")
    undo_seconds = int(getattr(settings, "EXECUTION_UNDO_SECONDS", 30))
    if timezone.now() - record.reported_at > timedelta(seconds=undo_seconds):
        raise ExecutionMutationError("undo_expired", "زمان لغو این گزارش گذشته است.")
    if ExecutionRecord.objects.filter(task=task, created_at__gt=record.created_at).exists():
        raise ExecutionMutationError("checkin_not_latest", "پس از این گزارش، وضعیت کار تغییر کرده است.")
    commitment = record.commitment
    if commitment:
        commitment = StrategicCommitment.objects.select_for_update().get(pk=commitment.pk, workspace=workspace)
        if record.result == ExecutionRecord.RESULT_DONE and commitment.status != StrategicCommitment.STATUS_COMPLETED:
            raise ExecutionMutationError("commitment_changed", "تعهد بعد از این گزارش تغییر کرده است.")
    previous_successor = record.corrects.spawned_item_id if record.corrects_id else None
    if record.spawned_item_id != previous_successor:
        try:
            if record.spawned_item_id:
                remove_unused_successor(workspace, record.spawned_item_id)
            if previous_successor:
                restore_suspended_successor(workspace, previous_successor, record.pk)
        except RecurrenceConflict as exc:
            raise ExecutionMutationError("recurrence_already_used", str(exc)) from exc

    previous_status = task.status
    previous_commitment_status = commitment.status if commitment else ""
    previous_commitment_completed_at = commitment.completed_at if commitment else None
    previous_focus_block_status = record.focus_block.status if record.focus_block_id else ""
    old_revision = task.updated_at
    task.status = record.previous_status
    fields = ["status", "updated_at"]
    if record.ended_recurrence:
        from graph.lifecycle import LifecycleConflict, guard_write
        try:
            guard_write(task, {"status": task.status, "recurrence": record.ended_recurrence})
        except LifecycleConflict as error:
            raise ExecutionMutationError(error.code, error.detail["detail"]) from error
        task.recurrence = record.ended_recurrence
        task.recurrence_stopped_from = ""
        task.remind_time = record.ended_remind_time
        fields.extend(["recurrence", "remind_time", "recurrence_stopped_from"])
    task.save(update_fields=fields)
    if commitment:
        commitment.status = record.previous_commitment_status
        commitment.completed_at = record.previous_commitment_completed_at
        commitment.save(update_fields=["status", "completed_at", "updated_at"])
    if record.focus_block_id and record.previous_focus_block_status:
        record.focus_block.status = record.previous_focus_block_status
        record.focus_block.sync_version += 1
        record.focus_block.save(update_fields=["status", "sync_version", "updated_at"])
        from calendar_sync.mirror import queue_focus_block_mirror

        queue_focus_block_mirror(record.focus_block)
    now = timezone.now()
    undo = ExecutionRecord.objects.create(
        workspace=workspace,
        task=task,
        commitment=commitment,
        actor=user,
        kind=ExecutionRecord.KIND_UNDO,
        result=None,
        reported_at=now,
        reported_on=timezone.localdate(now),
        expected_revision=old_revision,
        resulting_revision=task.updated_at,
        previous_status=previous_status,
        previous_commitment_status=previous_commitment_status,
        previous_commitment_completed_at=previous_commitment_completed_at,
        previous_focus_block_status=previous_focus_block_status,
        focus_block=record.focus_block,
        reverses=record,
        idempotency_key=key,
    )
    record_product_event(
        workspace,
        "execution_undone",
        event_key=f"execution-undo:{undo.pk}",
        entity_type="checkin",
        entity_id=undo.pk,
        properties={"result": record.result},
        request=request,
    )
    return undo, record, task
