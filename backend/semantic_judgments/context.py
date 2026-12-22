import hashlib
import json

from django.conf import settings

from graph.models import WorkItem

from .questions import CONTEXT_VERSION


def _short(value, limit=180):
    return (value or "").strip()[:limit]


def build_must_win_state(workspace, task, day):
    """Build a compact task/KR packet and up to five deterministic initiative candidates."""
    if task.workspace_id != workspace.pk or task.okr_level != WorkItem.OKR_TASK:
        return None
    initiative = task.parent
    key_result = initiative.parent if initiative else None
    objective = key_result.parent if key_result else None
    if not (
        initiative and initiative.okr_level == WorkItem.OKR_INITIATIVE
        and key_result and key_result.okr_level == WorkItem.OKR_KEY_RESULT
        and objective and objective.okr_level == WorkItem.OKR_OBJECTIVE
        and task.status in WorkItem.STATUS_ACTIVE
        and initiative.status in WorkItem.STATUS_ACTIVE
        and key_result.status in WorkItem.STATUS_ACTIVE
        and objective.status in WorkItem.STATUS_ACTIVE
    ):
        return None

    candidates = list(
        WorkItem.objects.filter(
            workspace=workspace,
            okr_level=WorkItem.OKR_INITIATIVE,
            status__in=WorkItem.STATUS_ACTIVE,
        ).select_related("parent").order_by("due_on", "id")[: int(settings.TYPESAFE_MAX_CANDIDATES)]
    )
    ordered = [initiative, *(item for item in candidates if item.pk != initiative.pk)]
    ordered = ordered[: int(settings.TYPESAFE_MAX_CANDIDATES)]
    options = {f"candidate_{index + 1}": _short(item.title) for index, item in enumerate(ordered)}

    state = {
        "date": day.isoformat(),
        "objective": {"title": _short(objective.title), "status": objective.status},
        "key_result": {
            "title": _short(key_result.title),
            "status": key_result.status,
            "metric_target": float(key_result.metric_target) if key_result.metric_target is not None else None,
            "metric_current": float(key_result.metric_current) if key_result.metric_current is not None else None,
            "metric_unit": _short(key_result.metric_unit, 32),
        },
        "assigned_initiative": {"title": _short(initiative.title), "status": initiative.status},
        "candidate_initiatives": [
            {"label": label, "title": title} for label, title in options.items()
        ],
        "task": {
            "title": _short(task.title),
            "status": task.status,
            "due_on": task.due_on.isoformat() if task.due_on else None,
        },
    }
    canonical = json.dumps(
        {"context_version": CONTEXT_VERSION, "state": state},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return state, options, hashlib.sha256(canonical.encode()).hexdigest()
