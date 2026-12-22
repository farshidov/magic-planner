"""Resolve append-only check-in, correction, and undo events into current evidence."""

from collections import defaultdict

from .models import ExecutionRecord


def _resolve_task_records(records: list[ExecutionRecord]) -> list[ExecutionRecord]:
    by_id = {row.pk: row for row in records}
    effective: list[ExecutionRecord] = []
    positions: dict[object, int] = {}
    for row in records:
        if row.kind == ExecutionRecord.KIND_CHECKIN:
            positions[row.pk] = len(effective)
            effective.append(row)
        elif row.kind == ExecutionRecord.KIND_CORRECTION and row.corrects_id in positions:
            index = positions.pop(row.corrects_id)
            prior = effective[index]
            positions.pop(prior.pk, None)
            effective[index] = row
            positions[row.pk] = index
        elif row.kind == ExecutionRecord.KIND_UNDO and row.reverses_id in positions:
            index = positions.pop(row.reverses_id)
            reversed_row = by_id.get(row.reverses_id)
            if reversed_row and reversed_row.kind == ExecutionRecord.KIND_CORRECTION and reversed_row.corrects_id:
                restored = by_id.get(reversed_row.corrects_id)
                if restored:
                    effective[index] = restored
                    positions[restored.pk] = index
            else:
                effective.pop(index)
                positions = {
                    record_id: pos - (1 if pos > index else 0)
                    for record_id, pos in positions.items()
                    if pos != index
                }
    return effective


def resolve_effective_records(records) -> list[ExecutionRecord]:
    """Return the evidence still standing, restoring an original after correction undo."""
    grouped: dict[object, list[ExecutionRecord]] = defaultdict(list)
    for row in records:
        grouped[row.task_id].append(row)
    effective = [
        row
        for task_records in grouped.values()
        for row in _resolve_task_records(task_records)
    ]
    return sorted(effective, key=lambda row: (row.reported_at, row.created_at, str(row.pk)))
