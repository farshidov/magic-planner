"""Provider-free retrieval and ranking for one daily strategic recommendation."""

from datetime import date

from django.db.models import Count

from graph.models import WorkItem
from graph.ranker import rank_today, score_item

from .models import PrimaryFocusAssignment, StrategicCommitment

POLICY_VERSION = "must-win-v1"
HIGH_URGENCY = 3

REASONS = {
    "primary_focus": "در مسیر تمرکز اصلی شماست",
    "user_pin": "خودتان این کار را سنجاق کرده‌اید",
    "overdue": "از موعدش گذشته است",
    "due_today": "موعدش امروز است",
    "deadline_soon": "موعدش نزدیک است",
    "high_urgency": "فوریت بالایی دارد",
    "high_importance": "اهمیت بالایی دارد",
    "stale_result": "نتیجه کلیدی مرتبط نیاز به به‌روزرسانی دارد",
    "active_fallback": "از میان کارهای راهبردی فعال پیشنهاد شده است",
    "committed": "برای امروز انتخاب شماست",
}


def _is_complete_active_path(task: WorkItem, day: date) -> bool:
    if task.okr_level != WorkItem.OKR_TASK or task.status not in WorkItem.STATUS_ACTIVE:
        return False
    if task.defer_on and task.defer_on > day:
        return False
    if getattr(task, "children_count_ann", 0):
        return False
    initiative = task.parent
    key_result = initiative.parent if initiative else None
    objective = key_result.parent if key_result else None
    return bool(
        initiative
        and initiative.okr_level == WorkItem.OKR_INITIATIVE
        and initiative.status in WorkItem.STATUS_ACTIVE
        and key_result
        and key_result.okr_level == WorkItem.OKR_KEY_RESULT
        and key_result.status in WorkItem.STATUS_ACTIVE
        and objective
        and objective.okr_level == WorkItem.OKR_OBJECTIVE
        and objective.status in WorkItem.STATUS_ACTIVE
        and objective.parent_id is None
    )


def _inside_focus(task: WorkItem, focus: PrimaryFocusAssignment | None) -> bool:
    if not focus:
        return False
    ancestor = task.parent
    while ancestor is not None:
        if ancestor.pk == focus.objective_id:
            return True
        ancestor = ancestor.parent
    return False


def _task_key(task: WorkItem, day: date):
    delta = (task.due_on - day).days if task.due_on else 9999
    deadline_bucket = 0 if delta < 0 else 1 if delta == 0 else 2 if delta <= 3 else 3
    pin_bucket = 0 if task.user_pin_rank is not None else 1
    pin_rank = task.user_pin_rank if task.user_pin_rank is not None else 0
    return (
        pin_bucket,
        pin_rank,
        deadline_bucket,
        delta,
        -(task.urgency or 0),
        -score_item(task, day),
        str(task.pk),
    )


def eligible_strategic_tasks(workspace, day: date) -> list[WorkItem]:
    candidates = (
        WorkItem.objects.filter(workspace=workspace, okr_level=WorkItem.OKR_TASK, status__in=WorkItem.STATUS_ACTIVE)
        .select_related("parent__parent__parent")
        .annotate(children_count_ann=Count("children"))
        .order_by("id")
    )
    return [task for task in candidates if _is_complete_active_path(task, day)]


def _reason_codes(task: WorkItem, day: date, focused: bool) -> list[str]:
    reasons = []
    if focused:
        reasons.append("primary_focus")
    if task.user_pin_rank is not None:
        reasons.append("user_pin")
    if task.due_on:
        delta = (task.due_on - day).days
        if delta < 0:
            reasons.append("overdue")
        elif delta == 0:
            reasons.append("due_today")
        elif delta <= 3:
            reasons.append("deadline_soon")
    if (task.urgency or 0) >= HIGH_URGENCY:
        reasons.append("high_urgency")
    if (task.importance or 0) >= HIGH_URGENCY:
        reasons.append("high_importance")
    if task.parent and task.parent.parent and task.parent.parent.metric_current_changed_at:
        # Reuse the existing deterministic stale-KR signal; no semantic model is involved.
        from graph.ranker import is_kr_stale

        if is_kr_stale(task.parent.parent, day):
            reasons.append("stale_result")
    if not reasons:
        reasons.append("active_fallback")
    return reasons


def rank_must_win_candidates(workspace, day: date):
    focus = (
        PrimaryFocusAssignment.objects.filter(workspace=workspace, ended_at__isnull=True)
        .select_related("objective")
        .first()
    )
    if focus and focus.objective.status not in WorkItem.STATUS_ACTIVE:
        focus = None
    candidates = eligible_strategic_tasks(workspace, day)
    focused = [task for task in candidates if _inside_focus(task, focus)]
    outside = [task for task in candidates if task not in focused]
    selected_pool = focused or candidates

    # Pinned and due/overdue items are explicit exceptions to the focus prior.
    justified_outside = [
        task for task in outside
        if task.user_pin_rank is not None or (task.due_on is not None and task.due_on <= day)
    ]
    if focused and justified_outside:
        selected_pool = justified_outside + focused

    ranked = sorted(
        selected_pool,
        key=lambda task: (
            *_task_key(task, day)[:3],
            0 if _inside_focus(task, focus) else 1,
            *_task_key(task, day)[3:],
        ),
    )
    return ranked, focus


def choose_must_win(workspace, day: date):
    commitment = (
        StrategicCommitment.objects.filter(
            workspace=workspace,
            date=day,
            status__in=[StrategicCommitment.STATUS_PLANNED, StrategicCommitment.STATUS_ACTIVE],
        )
        .select_related("task", "primary_focus_assignment__objective")
        .first()
    )
    if commitment:
        return {
            "kind": "commitment",
            "commitment": commitment,
            "task": commitment.task,
            "reason_codes": ["committed"],
            "reasons": [REASONS["committed"]],
            "policy_version": POLICY_VERSION,
        }

    candidates, focus = rank_must_win_candidates(workspace, day)
    if not candidates:
        return {
            "kind": "empty",
            "commitment": None,
            "task": None,
            "reason_codes": [],
            "reasons": [],
            "policy_version": POLICY_VERSION,
        }

    selected = candidates[0]
    focused_selected = _inside_focus(selected, focus)
    codes = _reason_codes(selected, day, focused_selected)
    return {
        "kind": "recommendation",
        "commitment": None,
        "task": selected,
        "reason_codes": codes,
        "reasons": [REASONS[code] for code in codes],
        "policy_version": POLICY_VERSION,
    }


def must_do_items(workspace, day: date, must_win: WorkItem | None, limit: int | None = 3):
    rows = list(
        WorkItem.objects.filter(workspace=workspace)
        .select_related("parent__parent__parent")
        .annotate(children_count_ann=Count("children"))
        .order_by("id")
    )
    ranked = rank_today(rows, day)
    seen = {item.pk for item in ranked}
    explicit_pins = sorted(
        (item for item in rows if _pinned_operation(item, day) and item.pk not in seen),
        key=lambda item: (item.user_pin_rank, str(item.pk)),
    )
    operational = [
        item for item in [*ranked, *explicit_pins]
        if item.okr_level in {WorkItem.OKR_TASK, WorkItem.OKR_INITIATIVE}
        and (must_win is None or item.pk != must_win.pk)
        and (
            item.user_pin_rank is not None
            or (item.due_on is not None and item.due_on <= day)
            or (item.okr_level == WorkItem.OKR_TASK and (item.urgency or 0) >= HIGH_URGENCY)
        )
    ]
    if limit is None:
        return operational, 0
    return operational[:limit], max(0, len(operational) - limit)


def _pinned_operation(item: WorkItem, day: date) -> bool:
    if (
        item.user_pin_rank is None
        or item.okr_level not in {WorkItem.OKR_TASK, WorkItem.OKR_INITIATIVE}
        or item.status not in WorkItem.STATUS_ACTIVE
        or (item.defer_on and item.defer_on > day)
    ):
        return False
    ancestor = item.parent
    seen = {item.pk}
    while ancestor is not None:
        if ancestor.pk in seen or ancestor.status not in WorkItem.STATUS_ACTIVE:
            return False
        seen.add(ancestor.pk)
        ancestor = ancestor.parent
    return True
