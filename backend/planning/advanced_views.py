import json

from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from accounts.permissions import CanUsePlanner
from analytics.flags import is_feature_enabled
from analytics.events import record_product_event
from graph.idempotency import remember_response, replay_or_lock
from graph.models import WorkItem, Workspace

from .advanced_serializers import (
    CreateExperimentDraftSerializer,
    CreateWeeklyAdjustmentDraftSerializer,
    ExperimentEvaluationSerializer,
    ExperimentTransitionSerializer,
    UpdateExperimentDraftSerializer,
)
from .advanced_services import (
    create_experiment_draft,
    create_experiment_update_draft,
    create_weekly_adjustments_draft,
    evaluate_experiment,
    experiment_data,
    transition_experiment,
)
from .models import StrategyExperiment
from .services import PlanningMutationError
from .commitment_views import _check_flag, _error, _feature_off, _workspace

PERMISSIONS = [IsAuthenticated, CanUsePlanner]


def _experiments_enabled(workspace):
    return _check_flag(workspace) and is_feature_enabled(workspace, "strategy_experiments")


def _json_safe(value):
    return json.loads(DjangoJSONEncoder().encode(value))


def _draft_receipt(draft):
    return {
        "draft_id": str(draft.pk),
        "kind": draft.kind,
        "proposal": draft.payload,
        "expires_at": draft.expires_at.isoformat(),
        "needs_confirm": True,
        "decision": (draft.validation or {}).get("decision"),
    }


@api_view(["GET"])
@permission_classes(PERMISSIONS)
def experiments_view(request):
    workspace = _workspace(request.user)
    if not _experiments_enabled(workspace):
        return _feature_off()
    experiments = StrategyExperiment.objects.filter(workspace=workspace).select_related("key_result").prefetch_related(
        "actions__work_item", "evaluation_history"
    )[:100]
    key_results = WorkItem.objects.filter(
        workspace=workspace,
        okr_level=WorkItem.OKR_KEY_RESULT,
        status__in=WorkItem.STATUS_ACTIVE,
        parent__status__in=WorkItem.STATUS_ACTIVE,
        parent__okr_level=WorkItem.OKR_OBJECTIVE,
    ).select_related("parent").order_by("created_at", "id")[:100]
    tasks = WorkItem.objects.filter(
        workspace=workspace,
        okr_level=WorkItem.OKR_TASK,
        status__in=WorkItem.STATUS_ACTIVE,
        parent__status__in=WorkItem.STATUS_ACTIVE,
        parent__okr_level=WorkItem.OKR_INITIATIVE,
        parent__parent__status__in=WorkItem.STATUS_ACTIVE,
        parent__parent__okr_level=WorkItem.OKR_KEY_RESULT,
        parent__parent__parent__status__in=WorkItem.STATUS_ACTIVE,
        parent__parent__parent__okr_level=WorkItem.OKR_OBJECTIVE,
    ).select_related("parent__parent").order_by("created_at", "id")[:200]
    return Response({
        "experiments": [experiment_data(row) for row in experiments],
        "key_results": [
            {"id": str(row.pk), "title": row.title, "objective_title": row.parent.title}
            for row in key_results
        ],
        "candidate_tasks": [
            {
                "id": str(row.pk), "title": row.title,
                "key_result_id": str(row.parent.parent.pk),
                "key_result_title": row.parent.parent.title,
            }
            for row in tasks
        ],
    })


@api_view(["POST"])
@permission_classes(PERMISSIONS)
@transaction.atomic
def experiment_draft_view(request):
    workspace = _workspace(request.user)
    if not _experiments_enabled(workspace):
        return _feature_off()
    serializer = CreateExperimentDraftSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    values = serializer.validated_data
    key = values["idempotency_key"]
    fingerprint, replay = replay_or_lock(
        workspace, "planning.experiment.draft", key,
        _json_safe({key: value for key, value in values.items() if key != "idempotency_key"}),
    )
    if replay:
        return replay
    try:
        draft = create_experiment_draft(workspace, request.user, values, request=request)
    except PlanningMutationError as error:
        return _error(error)
    response = Response(_draft_receipt(draft), status=201)
    return remember_response(workspace, "planning.experiment.draft", key, fingerprint, response)


@api_view(["POST"])
@permission_classes(PERMISSIONS)
@transaction.atomic
def experiment_update_draft_view(request, pk):
    workspace = _workspace(request.user)
    if not _experiments_enabled(workspace):
        return _feature_off()
    serializer = UpdateExperimentDraftSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    values = serializer.validated_data
    key = values["idempotency_key"]
    operation = f"planning.experiment.update_draft:{pk}"
    safe_values = _json_safe({field: value for field, value in values.items() if field != "idempotency_key"})
    fingerprint, replay = replay_or_lock(workspace, operation, key, safe_values)
    if replay:
        return replay
    experiment = get_object_or_404(StrategyExperiment, workspace=workspace, pk=pk)
    try:
        draft = create_experiment_update_draft(workspace, request.user, experiment, values)
    except PlanningMutationError as error:
        return _error(error)
    response = Response(_draft_receipt(draft), status=201)
    return remember_response(workspace, operation, key, fingerprint, response)


@api_view(["POST"])
@permission_classes(PERMISSIONS)
@transaction.atomic
def weekly_adjustment_draft_view(request):
    workspace = _workspace(request.user)
    if not _check_flag(workspace):
        return _feature_off()
    serializer = CreateWeeklyAdjustmentDraftSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    values = serializer.validated_data
    if values["week_start"].weekday() != 5:
        return Response({"detail": "هفته باید از شنبه شروع شود.", "code": "week_start_invalid"}, status=400)
    key = values["idempotency_key"]
    safe_payload = _json_safe({key: value for key, value in values.items() if key != "idempotency_key"})
    fingerprint, replay = replay_or_lock(workspace, "planning.weekly_adjustment.draft", key, safe_payload)
    if replay:
        return replay
    try:
        draft = create_weekly_adjustments_draft(
            workspace, request.user, week_start=values["week_start"], adjustments=values["adjustments"]
        )
    except PlanningMutationError as error:
        return _error(error)
    response = Response(_draft_receipt(draft), status=201)
    return remember_response(workspace, "planning.weekly_adjustment.draft", key, fingerprint, response)


@api_view(["POST"])
@permission_classes(PERMISSIONS)
@transaction.atomic
def experiment_lifecycle_view(request, pk):
    workspace = _workspace(request.user)
    if not _experiments_enabled(workspace):
        return _feature_off()
    serializer = ExperimentTransitionSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    values = serializer.validated_data
    operation = f"planning.experiment.lifecycle:{pk}"
    payload = _json_safe({"experiment_id": pk, **values})
    fingerprint, replay = replay_or_lock(workspace, operation, values["idempotency_key"], payload)
    if replay:
        return replay
    experiment = get_object_or_404(StrategyExperiment, workspace=workspace, pk=pk)
    try:
        updated = transition_experiment(
            workspace,
            experiment,
            lifecycle=values["lifecycle"],
            expected_updated_at=values["expected_updated_at"],
        )
    except PlanningMutationError as error:
        return _error(error)
    response = Response({"experiment": experiment_data(updated)})
    event_name = {
        StrategyExperiment.LIFECYCLE_ACTIVE: "experiment_started",
        StrategyExperiment.LIFECYCLE_COMPLETED: "experiment_completed",
    }.get(values["lifecycle"])
    if event_name:
        record_product_event(
            workspace,
            event_name,
            event_key=f"{event_name}:{updated.pk}:{updated.updated_at.isoformat()}",
            entity_type="experiment",
            entity_id=updated.pk,
            request=request,
        )
    return remember_response(workspace, operation, values["idempotency_key"], fingerprint, response)


@api_view(["POST"])
@permission_classes(PERMISSIONS)
@transaction.atomic
def experiment_evaluation_view(request, pk):
    workspace = _workspace(request.user)
    if not _experiments_enabled(workspace):
        return _feature_off()
    serializer = ExperimentEvaluationSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    values = serializer.validated_data
    operation = f"planning.experiment.evaluate:{pk}"
    payload = _json_safe({"experiment_id": pk, **values})
    fingerprint, replay = replay_or_lock(workspace, operation, values["idempotency_key"], payload)
    if replay:
        return replay
    experiment = get_object_or_404(StrategyExperiment, workspace=workspace, pk=pk)
    try:
        updated = evaluate_experiment(
            workspace,
            request.user,
            experiment,
            evaluation=values["evaluation"],
            evidence_summary=values["evidence_summary"],
            expected_updated_at=values["expected_updated_at"],
        )
    except PlanningMutationError as error:
        return _error(error)
    response = Response({"experiment": experiment_data(updated)})
    record_product_event(
        workspace,
        "experiment_evaluated",
        event_key=f"experiment_evaluated:{updated.pk}:{updated.updated_at.isoformat()}",
        entity_type="experiment",
        entity_id=updated.pk,
        request=request,
    )
    return remember_response(workspace, operation, values["idempotency_key"], fingerprint, response)
