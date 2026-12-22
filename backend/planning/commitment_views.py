from datetime import date

from django.db import transaction
from django.db.models import Count
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from accounts.permissions import CanUsePlanner
from analytics.events import record_product_event
from analytics.flags import is_feature_enabled
from graph.idempotency import remember_response, replay_or_lock
from graph.models import WorkItem, Workspace
from graph.tenant import resolve_request_workspace
from graph.ranker import rank_today

from .commitment_serializers import (
    CancelCommitmentSerializer,
    RescheduleCommitmentSerializer,
    SetCommitmentSerializer,
    StartCommitmentSerializer,
)
from .models import PrimaryFocusAssignment, StrategicCommitment
from .recommendations import (
    POLICY_VERSION,
    REASONS,
    _inside_focus,
    _reason_codes,
    choose_must_win,
    must_do_items,
    rank_must_win_candidates,
)
from .services import (
    PlanningMutationError,
    commitment_data,
    reschedule_commitment,
    set_commitment,
    snapshot,
    task_data,
)
from semantic_judgments.services import enqueue_must_win_shadow, record_deterministic_override

PERMISSIONS = [IsAuthenticated, CanUsePlanner]
ACTIVE_STATUSES = [StrategicCommitment.STATUS_PLANNED, StrategicCommitment.STATUS_ACTIVE]


def _workspace(user):
    return resolve_request_workspace(user)


def _check_flag(workspace):
    return is_feature_enabled(workspace, "weekly_planning")


def _feature_off():
    return Response({"detail": "این قابلیت هنوز فعال نیست.", "code": "feature_not_enabled"}, status=404)


def _error(error):
    return Response({"detail": error.detail, "code": error.code}, status=error.status_code)


def _work_items(workspace):
    return (
        WorkItem.objects.filter(workspace=workspace)
        .select_related("parent__parent__parent")
        .annotate(children_count_ann=Count("children"))
        .order_by("id")
    )


def _focus_payload(workspace):
    row = (
        PrimaryFocusAssignment.objects.filter(workspace=workspace, ended_at__isnull=True)
        .select_related("objective")
        .first()
    )
    if row is None:
        return None
    return {
        "id": str(row.pk),
        "objective": {
            "id": str(row.objective_id),
            "title": row.objective.title,
            "eligible": row.objective.status in WorkItem.STATUS_ACTIVE,
        },
        "started_at": row.started_at.isoformat(),
    }


@api_view(["GET"])
@permission_classes(PERMISSIONS)
def planning_today_view(request):
    workspace = _workspace(request.user)
    if not _check_flag(workspace):
        return _feature_off()
    date_arg = request.query_params.get("date")
    try:
        day = date.fromisoformat(date_arg) if date_arg else timezone.localdate()
    except ValueError:
        return Response({"detail": "تاریخ معتبر نیست.", "code": "date_invalid"}, status=400)

    selection = choose_must_win(workspace, day)
    win_task = selection["task"]
    if selection["kind"] == "recommendation" and win_task:
        enqueue_must_win_shadow(workspace, request.user, win_task, day)
    expand_must_do = request.query_params.get("all_must_do") == "1"
    must_do, overflow = must_do_items(workspace, day, win_task, limit=None if expand_must_do else 3)
    today_rows = rank_today(_work_items(workspace), day)
    excluded = {row.pk for row in must_do}
    if win_task:
        excluded.add(win_task.pk)
    other = [task_data(row) for row in today_rows if row.pk not in excluded]

    if selection["kind"] == "recommendation" and win_task:
        record_product_event(
            workspace,
            "must_win_recommended",
            event_key=f"must_win_recommended:{day.isoformat()}:{POLICY_VERSION}:{win_task.pk}",
            entity_type="work_item",
            entity_id=win_task.pk,
            properties={
                "source": "recommendation",
                "fallback": "active_fallback" in selection["reason_codes"],
            },
            request=request,
        )
    response_data = {
        "date": day.isoformat(),
        "policy_version": selection["policy_version"],
        "primary_focus": _focus_payload(workspace),
        "must_win": {
            "kind": selection["kind"],
            "commitment": commitment_data(selection["commitment"]) if selection["commitment"] else None,
            "task": task_data(win_task) if win_task else None,
            "reason_codes": selection["reason_codes"],
            "reasons": selection["reasons"],
        },
        "must_do": [task_data(row) for row in must_do],
        "must_do_overflow": overflow,
        "must_do_expanded": expand_must_do,
        "other": other,
    }
    if request.query_params.get("alternatives") == "1":
        ranked, focus = rank_must_win_candidates(workspace, day)
        alternatives = []
        for task in ranked:
            if task.pk == getattr(win_task, "pk", None):
                continue
            codes = _reason_codes(task, day, _inside_focus(task, focus))
            alternatives.append({
                "task": task_data(task),
                "reason_codes": codes,
                "reasons": [REASONS[code] for code in codes],
            })
            if len(alternatives) == 5:
                break
        response_data["alternatives"] = alternatives
    return Response(response_data)


@api_view(["GET", "POST"])
@permission_classes(PERMISSIONS)
@transaction.atomic
def commitments_view(request):
    workspace = _workspace(request.user)
    if not _check_flag(workspace):
        return _feature_off()
    if request.method == "GET":
        query = StrategicCommitment.objects.filter(workspace=workspace).select_related("task")
        date_arg = request.query_params.get("date")
        if date_arg:
            try:
                date.fromisoformat(date_arg)
            except ValueError:
                return Response({"detail": "تاریخ معتبر نیست.", "code": "date_invalid"}, status=400)
            query = query.filter(date=date_arg)
        rows = query.order_by("-date", "-planned_at")[:60]
        return Response({"commitments": [commitment_data(row) for row in rows]})

    serializer = SetCommitmentSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    values = serializer.validated_data
    day = values["date"]
    task_id = values["task_id"]
    expected = values["expected_commitment_id"]
    source = values["source"]
    key = values.get("idempotency_key", "")
    payload = {
        "task_id": str(task_id),
        "date": day.isoformat(),
        "expected_commitment_id": str(expected) if expected else None,
        "source": source,
    }
    workspace = Workspace.objects.select_for_update().get(pk=workspace.pk)
    fingerprint, replay = replay_or_lock(workspace, "commitment.set", key, payload)
    if replay:
        return replay
    try:
        commitment, changed = set_commitment(
            workspace,
            request.user,
            task_id=task_id,
            day=day,
            expected_id=expected,
            source=source,
            request=request,
        )
    except PlanningMutationError as error:
        return _error(error)
    if changed:
        record_deterministic_override(workspace, day, task_id)
    response = Response({"commitment": commitment_data(commitment), "changed": changed}, status=201 if changed else 200)
    return remember_response(workspace, "commitment.set", key, fingerprint, response)


@api_view(["POST"])
@permission_classes(PERMISSIONS)
@transaction.atomic
def start_commitment_view(request):
    workspace = _workspace(request.user)
    if not _check_flag(workspace):
        return _feature_off()
    serializer = StartCommitmentSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    values = serializer.validated_data
    day = values["date"]
    task_id = values["task_id"]
    expected = values["expected_commitment_id"]
    source = values["source"]
    key = values.get("idempotency_key", "")
    payload = {
        "task_id": str(task_id), "date": day.isoformat(),
        "expected_commitment_id": str(expected) if expected else None, "source": source,
    }
    workspace = Workspace.objects.select_for_update().get(pk=workspace.pk)
    fingerprint, replay = replay_or_lock(workspace, "commitment.start", key, payload)
    if replay:
        return replay
    try:
        row, changed = set_commitment(
            workspace, request.user, task_id=task_id, day=day,
            expected_id=expected, source=source, request=request,
        )
    except PlanningMutationError as error:
        return _error(error)
    if changed:
        record_deterministic_override(workspace, day, task_id)
    was_planned = row.status == StrategicCommitment.STATUS_PLANNED
    if was_planned:
        row.status = StrategicCommitment.STATUS_ACTIVE
        row.save(update_fields=["status", "updated_at"])
        record_product_event(
            workspace,
            "execution_started",
            event_key=f"execution_started:{row.pk}",
            entity_type="commitment",
            entity_id=row.pk,
            properties={"source": row.source},
            request=request,
        )
    response = Response({"commitment": commitment_data(row), "started": True}, status=201 if changed else 200)
    return remember_response(workspace, "commitment.start", key, fingerprint, response)


@api_view(["POST"])
@permission_classes(PERMISSIONS)
@transaction.atomic
def reschedule_commitment_view(request, pk):
    workspace = _workspace(request.user)
    if not _check_flag(workspace):
        return _feature_off()
    serializer = RescheduleCommitmentSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    day = serializer.validated_data["date"]
    key = serializer.validated_data.get("idempotency_key", "")
    payload = {"commitment_id": str(pk), "date": day.isoformat()}
    workspace = Workspace.objects.select_for_update().get(pk=workspace.pk)
    fingerprint, replay = replay_or_lock(workspace, "commitment.reschedule", key, payload)
    if replay:
        return replay
    old = get_object_or_404(
        StrategicCommitment.objects.select_for_update().select_related("task"),
        workspace=workspace,
        pk=pk,
    )
    try:
        new = reschedule_commitment(workspace, old, day, request=request)
    except PlanningMutationError as error:
        return _error(error)
    response = Response({"commitment": commitment_data(new), "history": snapshot(workspace, old.date)["history"]}, status=201)
    return remember_response(workspace, "commitment.reschedule", key, fingerprint, response)


@api_view(["POST"])
@permission_classes(PERMISSIONS)
@transaction.atomic
def cancel_commitment_view(request, pk):
    workspace = _workspace(request.user)
    if not _check_flag(workspace):
        return _feature_off()
    serializer = CancelCommitmentSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    key = serializer.validated_data.get("idempotency_key", "")
    payload = {"commitment_id": str(pk)}
    workspace = Workspace.objects.select_for_update().get(pk=workspace.pk)
    fingerprint, replay = replay_or_lock(workspace, "commitment.cancel", key, payload)
    if replay:
        return replay
    row = get_object_or_404(StrategicCommitment.objects.select_for_update(), workspace=workspace, pk=pk)
    if row.status not in ACTIVE_STATUSES:
        return Response({"detail": "این Must Win دیگر فعال نیست.", "code": "commitment_not_active"}, status=409)
    row.status = StrategicCommitment.STATUS_CANCELLED
    row.save(update_fields=["status", "updated_at"])
    record_product_event(
        workspace,
        "must_win_changed",
        event_key=f"must_win_cancelled:{row.pk}",
        entity_type="commitment",
        entity_id=row.pk,
        properties={"source": row.source},
        request=request,
    )
    response = Response({"ok": True, "commitment": commitment_data(row)})
    return remember_response(workspace, "commitment.cancel", key, fingerprint, response)
