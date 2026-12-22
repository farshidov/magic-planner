"""Trash for work items: preview a subtree, soft-delete it, restore it, purge old batches.

Rows stay in the table (``deleted_at``), so execution history and other PROTECT
references never block a delete. The default manager hides deleted rows.
"""

from __future__ import annotations

import uuid
from datetime import timedelta

from django.db import transaction
from django.db.models.deletion import ProtectedError
from django.utils import timezone

from .hierarchy import can_attach
from .models import WorkItem, Workspace

PREVIEW_LIMIT = 500
TRASH_DAYS = 30
MODE_SUBTREE = "subtree"
MODE_KEEP_CHILDREN = "keep_children"


def subtree(item: WorkItem, *, limit: int = PREVIEW_LIMIT) -> list[dict]:
    """Item first, then descendants depth-first (parents before children), with depth."""
    by_parent: dict = {}
    frontier = [item.pk]
    seen = {item.pk}
    total = 1
    while frontier and total < limit:
        rows = list(
            WorkItem.objects.filter(workspace_id=item.workspace_id, parent_id__in=frontier)
            .order_by("created_at")
            .values("id", "title", "okr_level", "status", "parent_id")
        )
        frontier = []
        for row in rows:
            if row["id"] in seen or total >= limit:
                continue
            seen.add(row["id"])
            total += 1
            by_parent.setdefault(row["parent_id"], []).append(row)
            frontier.append(row["id"])

    out = [{"id": str(item.pk), "title": item.title, "okr_level": item.okr_level, "status": item.status, "depth": 0}]

    def walk(parent_id, depth):
        for row in by_parent.get(parent_id, []):
            out.append({"id": str(row["id"]), "title": row["title"], "okr_level": row["okr_level"], "status": row["status"], "depth": depth})
            walk(row["id"], depth + 1)

    walk(item.pk, 1)
    return out


def preview(item: WorkItem) -> dict:
    rows = subtree(item)
    counts: dict[str, int] = {}
    for row in rows[1:]:
        counts[row["okr_level"]] = counts.get(row["okr_level"], 0) + 1
    return {
        "item_id": str(item.pk),
        "items": rows,
        "total": len(rows),
        "children_total": len(rows) - 1,
        "counts": counts,
        "truncated": len(rows) >= PREVIEW_LIMIT,
        "keep_days": TRASH_DAYS,
    }


@transaction.atomic
def soft_delete(item: WorkItem, *, mode: str = MODE_SUBTREE) -> dict:
    """Move the item (and, in subtree mode, everything under it) to the trash as one batch."""
    Workspace.objects.select_for_update().get(pk=item.workspace_id)
    item = WorkItem.objects.select_for_update().get(pk=item.pk, workspace_id=item.workspace_id)
    batch = uuid.uuid4()
    now = timezone.now()
    if mode == MODE_KEEP_CHILDREN:
        # Children always become roots (بدون والد): a strict hierarchy never allows
        # them under the grandparent, and orphans are first-class.
        kept = list(item.children.values_list("pk", flat=True))
        for child in WorkItem.objects.select_for_update().filter(pk__in=kept):
            child.parent = None
            child.save(update_fields=["parent"])
        ids = [item.pk]
    else:
        kept = []
        ids = [row["id"] for row in subtree(item, limit=10_000)]
    WorkItem.objects.filter(workspace_id=item.workspace_id, pk__in=ids).update(deleted_at=now, deleted_batch=batch)
    from planning.models import PrimaryFocusAssignment

    # A trashed goal can't stay the primary focus.
    PrimaryFocusAssignment.objects.filter(objective_id__in=ids, ended_at__isnull=True).update(ended_at=now)
    return {"batch_id": str(batch), "deleted": len(ids), "kept_children": len(kept)}


def _restorable(workspace):
    from execution.models import ExecutionRecord

    cutoff = timezone.now() - timedelta(days=TRASH_DAYS)
    # Corrections can suspend an unused recurrence successor. Its batch is
    # reserved for execution undo, not general trash restore.
    corrections = ExecutionRecord.objects.filter(
        workspace=workspace, kind=ExecutionRecord.KIND_CORRECTION,
    ).values("pk")
    return WorkItem.all_objects.filter(
        workspace=workspace, deleted_batch__isnull=False, deleted_at__gt=cutoff,
    ).exclude(deleted_batch__in=corrections)


def trash_batches(workspace) -> list[dict]:
    rows = (
        _restorable(workspace)
        .order_by("-deleted_at", "created_at")
        .values("id", "title", "okr_level", "parent_id", "deleted_batch", "deleted_at")
    )
    batches: dict = {}
    for row in rows:
        entry = batches.setdefault(row["deleted_batch"], {"batch_id": str(row["deleted_batch"]), "deleted_at": row["deleted_at"], "count": 0, "ids": set(), "rows": []})
        entry["count"] += 1
        entry["ids"].add(row["id"])
        entry["rows"].append(row)
    out = []
    for entry in batches.values():
        root = next((row for row in entry["rows"] if row["parent_id"] not in entry["ids"]), entry["rows"][0])
        out.append({
            "batch_id": entry["batch_id"],
            "title": root["title"],
            "okr_level": root["okr_level"],
            "count": entry["count"],
            "deleted_at": entry["deleted_at"].isoformat(),
            "purge_after": (entry["deleted_at"] + timedelta(days=TRASH_DAYS)).isoformat(),
        })
    out.sort(key=lambda row: row["deleted_at"], reverse=True)
    return out


@transaction.atomic
def restore_batch(workspace, batch_id) -> dict:
    from planning.models import TaskSchedule
    from planning.task_schedules import has_schedule_overlap

    Workspace.objects.select_for_update().get(pk=workspace.pk)
    rows = list(_restorable(workspace).select_for_update().filter(deleted_batch=batch_id).order_by("created_at", "pk"))
    if not rows:
        return {"restored": 0, "detached": 0, "unscheduled_ids": []}
    by_id = {row.pk: row for row in rows}
    parent_ids = {row.parent_id for row in rows if row.parent_id and row.parent_id not in by_id}
    parents = WorkItem.objects.filter(workspace=workspace).in_bulk(parent_ids)
    schedules = {
        row.work_item_id: row for row in TaskSchedule.objects.filter(workspace=workspace, work_item_id__in=by_id)
    }
    detached = 0
    unscheduled_ids = []
    for row in rows:
        if row.parent_id:
            parent = by_id.get(row.parent_id) or parents.get(row.parent_id)
            if parent is None or not can_attach(row.okr_level, parent.okr_level):
                row.parent_id = None
                detached += 1
        schedule = schedules.get(row.pk)
        if schedule and schedule.start_time and has_schedule_overlap(
            workspace, schedule.planned_on, schedule.start_time, schedule.duration_minutes or 0, work_item=row,
        ):
            schedule.delete()
            unscheduled_ids.append(str(row.pk))
        row.deleted_at = None
        row.deleted_batch = None
        row.save(update_fields=["parent", "deleted_at", "deleted_batch"])
    return {"restored": len(rows), "detached": detached, "unscheduled_ids": unscheduled_ids}


def purge_expired(*, now=None) -> int:
    """Hard-delete trash older than TRASH_DAYS. Rows still referenced by history stay hidden."""
    now = now or timezone.now()
    cutoff = now - timedelta(days=TRASH_DAYS)
    purged = 0
    batches = (
        WorkItem.all_objects.filter(deleted_at__lte=cutoff, deleted_batch__isnull=False)
        .order_by().values_list("workspace_id", "deleted_batch").distinct()
    )
    for workspace_id, batch in list(batches):
        with transaction.atomic():
            Workspace.objects.select_for_update().filter(pk=workspace_id).first()
            expired = WorkItem.all_objects.filter(
                workspace_id=workspace_id, deleted_batch=batch, deleted_at__lte=cutoff,
            )
            remaining = set(expired.select_for_update().order_by("pk").values_list("pk", flat=True))
            progress = True
            while remaining and progress:
                progress = False
                parents = set(WorkItem.all_objects.filter(parent_id__in=remaining).values_list("parent_id", flat=True))
                for pk in [pk for pk in remaining if pk not in parents]:
                    try:
                        with transaction.atomic():
                            deleted, _ = expired.filter(pk=pk).delete()
                        purged += int(deleted > 0)
                        remaining.discard(pk)
                        progress = True
                    except ProtectedError:
                        remaining.discard(pk)  # keep hidden; never purge history
    return purged
