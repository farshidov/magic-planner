"""Routine lifecycle (0.12): backfill for the columns added in 0024.

Backfill rules (never guess):
* ``series_id``: recurring rows that share workspace, parent, title, cadence **and** a
  non-null ``recurrence_anchor`` (copied on every spawn since the anchor existed) get one
  id. Rows without an anchor keep their own id.
* ``completed_at``: only from execution evidence: the latest check-in for the task is a
  ``done`` result. Otherwise the completion time stays unknown (null). ``updated_at`` is
  never used.
"""

import uuid

from django.db import migrations


def backfill(apps, schema_editor):
    WorkItem = apps.get_model("graph", "WorkItem")
    ExecutionRecord = apps.get_model("execution", "ExecutionRecord")
    groups = {}
    rows = WorkItem.objects.filter(recurrence__in=["daily", "weekly"], series_id__isnull=True).values_list(
        "pk", "workspace_id", "parent_id", "title", "recurrence", "recurrence_anchor")
    for pk, workspace_id, parent_id, title, recurrence, anchor in rows.iterator():
        key = (workspace_id, parent_id, title, recurrence, anchor) if anchor else ("own", pk)
        groups.setdefault(key, []).append(pk)
    for pks in groups.values():
        WorkItem.objects.filter(pk__in=pks).update(series_id=uuid.uuid4())

    done = WorkItem.objects.filter(status="done", completed_at__isnull=True).values_list("pk", flat=True)
    for pk in done.iterator():
        latest = ExecutionRecord.objects.filter(task_id=pk).order_by("-reported_at", "-id").values_list(
            "result", "reported_at").first()
        if latest and latest[0] == "done":
            WorkItem.objects.filter(pk=pk).update(completed_at=latest[1])


class Migration(migrations.Migration):
    dependencies = [
        ("graph", "0024_routine_lifecycle"),
        ("execution", "0008_executionrecord_estimated_minutes_snapshot_and_more"),
    ]

    operations = [migrations.RunPython(backfill, migrations.RunPython.noop)]
