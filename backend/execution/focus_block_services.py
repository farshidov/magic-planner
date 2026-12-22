from datetime import date
from zoneinfo import ZoneInfo

from django.db import transaction
from django.db.models import F
from django.utils import timezone

from graph.models import WorkItem, Workspace
from planning.models import StrategicCommitment

from .models import FocusBlock


class FocusBlockMutationError(Exception):
    def __init__(self, code, detail, status_code=409):
        self.code = code
        self.detail = detail
        self.status_code = status_code
        super().__init__(detail)


def mark_elapsed_blocks(workspace, now=None):
    now = now or timezone.now()
    expired = FocusBlock.objects.filter(
        workspace=workspace,
        status=FocusBlock.STATUS_PLANNED,
        scheduled_end__lte=now,
    )
    if not expired.exists():
        return 0
    return expired.update(
        status=FocusBlock.STATUS_ELAPSED_UNCONFIRMED,
        sync_version=F("sync_version") + 1,
        updated_at=now,
    )


@transaction.atomic
def create_focus_block(workspace, values):
    """Serialize schedule writes per workspace before checking for collisions."""
    workspace = Workspace.objects.select_for_update().get(pk=workspace.pk)
    now = timezone.now()
    mark_elapsed_blocks(workspace, now)

    task = WorkItem.objects.select_for_update().filter(
        workspace=workspace,
        pk=values["task_id"],
        okr_level=WorkItem.OKR_TASK,
    ).first()
    if task is None:
        raise FocusBlockMutationError("task_unavailable", "این وظیفه در فضای شما پیدا نشد.", 404)
    if task.status not in WorkItem.STATUS_ACTIVE:
        raise FocusBlockMutationError("task_ineligible", "برای کار پایان‌یافته یا کنارگذاشته‌شده زمان ثبت نمی‌شود.", 409)

    commitment_id = values.get("strategic_commitment_id")
    if commitment_id:
        commitment = StrategicCommitment.objects.select_for_update().filter(
            workspace=workspace,
            task=task,
            pk=commitment_id,
            status__in=[StrategicCommitment.STATUS_PLANNED, StrategicCommitment.STATUS_ACTIVE],
        ).first()
        if commitment is None:
            raise FocusBlockMutationError("commitment_unavailable", "این تعهد برای همین کار در دسترس نیست.", 409)
        block_day = values["scheduled_start_utc"].astimezone(ZoneInfo(values["timezone"])).date()
        if commitment.date != block_day:
            raise FocusBlockMutationError("commitment_date_mismatch", "روز تعهد با روز این برنامه یکی نیست.", 409)
    else:
        zone = ZoneInfo(values["timezone"])
        local_day: date = values["scheduled_start_utc"].astimezone(zone).date()
        commitment = StrategicCommitment.objects.filter(
            workspace=workspace,
            task=task,
            date=local_day,
            status__in=[StrategicCommitment.STATUS_PLANNED, StrategicCommitment.STATUS_ACTIVE],
        ).first()

    collision = FocusBlock.objects.filter(
        workspace=workspace,
        status=FocusBlock.STATUS_PLANNED,
        scheduled_start__lt=values["scheduled_end_utc"],
        scheduled_end__gt=values["scheduled_start_utc"],
    ).exists()
    if collision:
        raise FocusBlockMutationError("focus_block_overlap", "این زمان با یک برنامهٔ دیگر هم‌پوشانی دارد.")

    block = FocusBlock.objects.create(
        workspace=workspace,
        task=task,
        strategic_commitment=commitment,
        scheduled_start=values["scheduled_start_utc"],
        scheduled_end=values["scheduled_end_utc"],
        timezone_name=values["timezone"],
        source=FocusBlock.SOURCE_MANUAL,
    )
    from calendar_sync.mirror import queue_focus_block_mirror

    queue_focus_block_mirror(block)
    return block


@transaction.atomic
def cancel_focus_block(workspace, block_id):
    workspace = Workspace.objects.select_for_update().get(pk=workspace.pk)
    block = FocusBlock.objects.select_for_update().filter(
        workspace=workspace,
        pk=block_id,
    ).first()
    if block is None:
        raise FocusBlockMutationError("focus_block_unavailable", "این برنامه پیدا نشد.", 404)
    if block.status in {FocusBlock.STATUS_CONFIRMED_WORKED, FocusBlock.STATUS_UNSCHEDULED}:
        raise FocusBlockMutationError("focus_block_resolved", "برای برنامه‌ای که گزارش شده، لغو ممکن نیست.")
    if block.status != FocusBlock.STATUS_CANCELLED:
        block.status = FocusBlock.STATUS_CANCELLED
        block.sync_version += 1
        block.save(update_fields=["status", "sync_version", "updated_at"])
        from calendar_sync.mirror import queue_focus_block_mirror

        queue_focus_block_mirror(block)
    return block
