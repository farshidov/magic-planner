from uuid import UUID

from django.db import transaction
from django.db.models import Exists, OuterRef
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from accounts.permissions import CanUsePlanner
from analytics.flags import is_feature_enabled
from graph.idempotency import remember_response, replay_or_lock
from graph.models import Workspace
from graph.tenant import resolve_request_workspace

from .focus_block_serializers import (
    FocusBlockCancelSerializer,
    FocusBlockCreateSerializer,
    execution_session_projection,
    focus_block_data,
)
from .focus_block_services import (
    FocusBlockMutationError,
    cancel_focus_block,
    create_focus_block,
    mark_elapsed_blocks,
)
from .models import ExecutionRecord, FocusBlock


PERMISSIONS = [IsAuthenticated, CanUsePlanner]


def _workspace(user):
    return resolve_request_workspace(user)


def _feature_off():
    return Response(
        {"detail": "این قابلیت هنوز فعال نیست.", "code": "feature_not_enabled"},
        status=404,
    )


def _mutation_error(error):
    return Response(
        {"detail": error.detail, "code": error.code},
        status=error.status_code,
    )


@api_view(["GET", "POST"])
@permission_classes(PERMISSIONS)
@transaction.atomic
def focus_blocks_view(request):
    workspace = _workspace(request.user)
    if not is_feature_enabled(workspace, "focus_blocks"):
        return _feature_off()

    if request.method == "GET":
        mark_elapsed_blocks(workspace)
        rows = FocusBlock.objects.filter(workspace=workspace).select_related("task").order_by(
            "-scheduled_start", "-id"
        )
        task_id = request.query_params.get("task_id")
        if task_id:
            try:
                UUID(task_id)
            except ValueError:
                return Response({"detail": "شناسهٔ کار معتبر نیست.", "code": "task_id_invalid"}, status=400)
            rows = rows.filter(task_id=task_id)
        return Response({"focus_blocks": [focus_block_data(row) for row in rows[:100]]})

    serializer = FocusBlockCreateSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    values = serializer.validated_data
    key = values["idempotency_key"]
    payload = {
        "task_id": str(values["task_id"]),
        "strategic_commitment_id": str(values["strategic_commitment_id"]) if values.get("strategic_commitment_id") else None,
        "scheduled_start": values["scheduled_start_utc"].isoformat(),
        "scheduled_end": values["scheduled_end_utc"].isoformat(),
        "timezone": values["timezone"],
    }
    Workspace.objects.select_for_update().get(pk=workspace.pk)
    fingerprint, replay = replay_or_lock(workspace, "focus_block.create", key, payload)
    if replay:
        return replay
    try:
        block = create_focus_block(workspace, values)
    except FocusBlockMutationError as error:
        return _mutation_error(error)

    response = Response({"focus_block": focus_block_data(block)}, status=201)
    return remember_response(workspace, "focus_block.create", key, fingerprint, response)


@api_view(["POST"])
@permission_classes(PERMISSIONS)
@transaction.atomic
def cancel_focus_block_view(request, pk):
    workspace = _workspace(request.user)
    if not is_feature_enabled(workspace, "focus_blocks"):
        return _feature_off()

    serializer = FocusBlockCancelSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    key = serializer.validated_data["idempotency_key"]
    payload = {"focus_block_id": str(pk)}
    Workspace.objects.select_for_update().get(pk=workspace.pk)
    fingerprint, replay = replay_or_lock(workspace, "focus_block.cancel", key, payload)
    if replay:
        return replay
    try:
        block = cancel_focus_block(workspace, pk)
    except FocusBlockMutationError as error:
        return _mutation_error(error)

    response = Response({"focus_block": focus_block_data(block)})
    return remember_response(workspace, "focus_block.cancel", key, fingerprint, response)


@api_view(["GET"])
@permission_classes(PERMISSIONS)
@transaction.atomic
def execution_sessions_view(request):
    workspace = _workspace(request.user)
    if not is_feature_enabled(workspace, "focus_blocks"):
        return _feature_off()
    rows = ExecutionRecord.objects.filter(
        workspace=workspace,
        result__in=[ExecutionRecord.RESULT_DONE, ExecutionRecord.RESULT_PARTLY],
    ).order_by("-reported_at", "-id")
    task_id = request.query_params.get("task_id")
    if task_id:
        try:
            UUID(task_id)
        except ValueError:
            return Response({"detail": "شناسهٔ کار معتبر نیست.", "code": "task_id_invalid"}, status=400)
        rows = rows.filter(task_id=task_id)

    undo_records = ExecutionRecord.objects.filter(reverses_id=OuterRef("pk"))
    corrections = ExecutionRecord.objects.filter(corrects_id=OuterRef("pk"))
    rows = rows.annotate(
        superseded=Exists(undo_records) | Exists(corrections)
    )[:100]
    return Response({"sessions": [execution_session_projection(row) for row in rows]})
