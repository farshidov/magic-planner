from uuid import UUID
from math import floor
from statistics import median

from django.db import transaction
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from accounts.permissions import CanUsePlanner
from analytics.flags import is_feature_enabled
from graph.idempotency import remember_response, replay_or_lock
from graph.models import WorkItem, Workspace
from graph.tenant import resolve_request_workspace
from planning.models import StrategicCommitment

from .models import ExecutionRecord
from .history import resolve_effective_records
from .decomposition import (
    DecompositionError,
    apply_decomposition,
    create_proposal_job,
    continue_as_is,
    partly_threshold,
    reject_decomposition,
    set_partly_threshold,
    suggestion as decomposition_suggestion,
)
from .serializers import (
    CheckInSerializer,
    DecompositionApplySerializer,
    DecompositionContinueSerializer,
    DecompositionProposalSerializer,
    DecompositionSettingsSerializer,
    UndoCheckInSerializer,
)
from .services import ExecutionMutationError, record_checkin, undo_checkin

PERMISSIONS = [IsAuthenticated, CanUsePlanner]


def _workspace(user):
    return resolve_request_workspace(user)


def _record_data(record):
    return {
        "id": str(record.pk),
        "task_id": str(record.task_id),
        "commitment_id": str(record.commitment_id) if record.commitment_id else None,
        "focus_block_id": str(record.focus_block_id) if record.focus_block_id else None,
        "kind": record.kind,
        "result": record.result,
        "actual_minutes": record.actual_minutes,
        "estimated_minutes_snapshot": record.estimated_minutes_snapshot,
        "duration_source": record.duration_source,
        "friction": record.friction,
        "reported_at": record.reported_at.isoformat(),
        "reported_on": record.reported_on.isoformat() if record.reported_on else None,
        "expected_revision": record.expected_revision.isoformat(),
        "resulting_revision": record.resulting_revision.isoformat(),
        "previous_status": record.previous_status,
        "previous_commitment_status": record.previous_commitment_status,
        "previous_commitment_completed_at": record.previous_commitment_completed_at.isoformat() if record.previous_commitment_completed_at else None,
        "previous_focus_block_status": record.previous_focus_block_status,
        "corrects_id": str(record.corrects_id) if record.corrects_id else None,
        "reverses_id": str(record.reverses_id) if record.reverses_id else None,
        "spawned_item_id": str(record.spawned_item_id) if record.spawned_item_id else None,
    }


@api_view(["GET", "POST"])
@permission_classes(PERMISSIONS)
@transaction.atomic
def checkins_view(request):
    workspace = _workspace(request.user)
    if request.method == "GET":
        task_id = request.query_params.get("task_id")
        rows = ExecutionRecord.objects.filter(workspace=workspace)
        if task_id:
            try:
                UUID(task_id)
            except ValueError:
                return Response({"detail": "شناسهٔ کار معتبر نیست.", "code": "task_id_invalid"}, status=400)
            rows = rows.filter(task_id=task_id)

        result = request.query_params.get("result", "all")
        if result not in {"all", ExecutionRecord.RESULT_DONE, ExecutionRecord.RESULT_PARTLY, ExecutionRecord.RESULT_DID_NOT_START}:
            return Response({"detail": "فیلتر نتیجه معتبر نیست.", "code": "history_filter_invalid"}, status=400)
        if result != "all":
            rows = rows.filter(result=result)

        duration_source = request.query_params.get("duration_source", "all")
        allowed_sources = {"all", "missing", *(choice[0] for choice in ExecutionRecord.DURATION_CHOICES)}
        if duration_source not in allowed_sources:
            return Response({"detail": "فیلتر منبع زمان معتبر نیست.", "code": "history_filter_invalid"}, status=400)
        if duration_source == "missing":
            rows = rows.filter(duration_source__isnull=True)
        elif duration_source != "all":
            rows = rows.filter(duration_source=duration_source)

        has_friction = request.query_params.get("has_friction", "any")
        if has_friction not in {"any", "yes", "no"}:
            return Response({"detail": "فیلتر اصطکاک معتبر نیست.", "code": "history_filter_invalid"}, status=400)
        if has_friction == "yes":
            rows = rows.exclude(friction="")
        elif has_friction == "no":
            rows = rows.filter(friction="")

        commitment_id = request.query_params.get("commitment_id", "all")
        if commitment_id == "none":
            rows = rows.filter(commitment__isnull=True)
        elif commitment_id != "all":
            try:
                UUID(commitment_id)
            except ValueError:
                return Response({"detail": "شناسهٔ تعهد معتبر نیست.", "code": "commitment_id_invalid"}, status=400)
            rows = rows.filter(commitment_id=commitment_id)

        try:
            offset = int(request.query_params.get("offset", "0"))
            limit = int(request.query_params.get("limit", "50"))
        except ValueError:
            return Response({"detail": "صفحه‌بندی معتبر نیست.", "code": "pagination_invalid"}, status=400)
        if offset < 0 or offset > 1_000_000 or not 1 <= limit <= 100:
            return Response({"detail": "صفحه‌بندی معتبر نیست.", "code": "pagination_invalid"}, status=400)

        total = rows.count()
        page = list(rows.select_related("task", "commitment").order_by("-reported_at", "-id")[offset:offset + limit + 1])
        more = len(page) > limit
        page = page[:limit]
        latest_checkin = None
        commitment_options = []
        if task_id:
            editable_candidate = (
                ExecutionRecord.objects.filter(workspace=workspace, task_id=task_id)
                .order_by("-created_at", "-id")
                .first()
            )
            if (
                editable_candidate
                and editable_candidate.kind in {ExecutionRecord.KIND_CHECKIN, ExecutionRecord.KIND_CORRECTION}
                and not hasattr(editable_candidate, "undo_record")
                and not editable_candidate.corrections.exists()
            ):
                latest_checkin = _record_data(editable_candidate)
            commitment_options = [
                {"id": str(row.pk), "date": row.date.isoformat(), "status": row.status}
                for row in StrategicCommitment.objects.filter(workspace=workspace, task_id=task_id)
                .order_by("-date", "-created_at")[:1000]
            ]
        return Response({
            "records": [_record_data(row) for row in page],
            "offset": offset,
            "limit": limit,
            "total": total,
            "more": more,
            "latest_checkin": latest_checkin,
            "commitment_options": commitment_options,
        })

    serializer = CheckInSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    values = serializer.validated_data
    if values.get("focus_block_id") and not is_feature_enabled(workspace, "focus_blocks"):
        return Response(
            {"detail": "این قابلیت هنوز فعال نیست.", "code": "feature_not_enabled"},
            status=404,
        )
    payload = {
        "task_id": str(values["task_id"]),
        "result": values["result"],
        "expected_updated_at": values["expected_updated_at"].isoformat(),
        "actual_minutes": values.get("actual_minutes"),
        "duration_source": values.get("duration_source"),
        "friction": values.get("friction", ""),
        "corrects_id": str(values["corrects_id"]) if values.get("corrects_id") else None,
    }
    if values.get("routine_action"):
        payload["routine_action"] = values["routine_action"]
    if values.get("focus_block_id"):
        payload["focus_block_id"] = str(values["focus_block_id"])
    Workspace.objects.select_for_update().get(pk=workspace.pk)
    key = values["idempotency_key"]
    fingerprint, replay = replay_or_lock(workspace, "execution.checkin", key, payload)
    if replay:
        return replay

    try:
        record, task, commitment, spawned = record_checkin(workspace, request.user, values, key, request)
    except ExecutionMutationError as error:
        return Response({"detail": error.detail, "code": error.code}, status=error.status_code)

    response = Response(
        {
            "record": _record_data(record),
            "task": {"id": str(task.pk), "status": task.status, "updated_at": task.updated_at.isoformat()},
            "commitment": {
                "id": str(commitment.pk), "status": commitment.status,
                "completed_at": commitment.completed_at.isoformat() if commitment.completed_at else None,
            } if commitment else None,
            "spawned_id": str(spawned.pk) if spawned else None,
            "spawned_due_on": spawned._occurrence_day.isoformat() if spawned and spawned._occurrence_day else None,
        },
        status=201,
    )
    return remember_response(workspace, "execution.checkin", key, fingerprint, response)


@api_view(["POST"])
@permission_classes(PERMISSIONS)
@transaction.atomic
def undo_checkin_view(request, pk):
    workspace = _workspace(request.user)
    serializer = UndoCheckInSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    values = serializer.validated_data
    payload = {
        "record_id": str(pk),
        "expected_updated_at": values["expected_updated_at"].isoformat(),
    }
    Workspace.objects.select_for_update().get(pk=workspace.pk)
    key = values["idempotency_key"]
    fingerprint, replay = replay_or_lock(workspace, "execution.undo", key, payload)
    if replay:
        return replay
    try:
        undo, record, task = undo_checkin(
            workspace,
            request.user,
            pk,
            values["expected_updated_at"],
            key,
            request,
        )
    except ExecutionMutationError as error:
        return Response({"detail": error.detail, "code": error.code}, status=error.status_code)

    response = Response(
        {
            "record": _record_data(undo),
            "reversed_record_id": str(record.pk),
            "task": {"id": str(task.pk), "status": task.status, "updated_at": task.updated_at.isoformat()},
        },
        status=201,
    )
    return remember_response(workspace, "execution.undo", key, fingerprint, response)


def _decomposition_gate(workspace):
    return is_feature_enabled(workspace, "task_decomposition")


@api_view(["GET"])
@permission_classes(PERMISSIONS)
@transaction.atomic
def estimation_calibration_view(request):
    workspace = _workspace(request.user)
    if not is_feature_enabled(workspace, "execution_calibration"):
        return Response({"detail": "این قابلیت هنوز فعال نیست.", "code": "feature_not_enabled"}, status=404)
    task_id = request.query_params.get("task_id")
    if not task_id:
        return Response({"detail": "شناسهٔ کار لازم است.", "code": "task_id_required"}, status=400)
    try:
        UUID(task_id)
    except ValueError:
        return Response({"detail": "شناسهٔ کار معتبر نیست.", "code": "task_id_invalid"}, status=400)
    task = WorkItem.objects.filter(
        workspace=workspace, pk=task_id, okr_level=WorkItem.OKR_TASK
    ).first()
    if task is None:
        return Response({"detail": "این کار در دسترس نیست.", "code": "task_unavailable"}, status=404)

    records = list(
        ExecutionRecord.objects.filter(workspace=workspace)
        .order_by("task_id", "reported_at", "created_at", "id")
    )
    effective = resolve_effective_records(records)
    samples = [
        row for row in effective
        if row.result == ExecutionRecord.RESULT_DONE
        and row.duration_source == ExecutionRecord.DURATION_USER
        and isinstance(row.actual_minutes, int) and 1 <= row.actual_minutes <= 1440
        and isinstance(row.estimated_minutes_snapshot, int)
        and 1 <= row.estimated_minutes_snapshot <= 1440
    ]
    ratios = [row.actual_minutes / row.estimated_minutes_snapshot for row in samples]
    sample_size = len(ratios)
    minimum = 5  # Initial product gate; validate with real user evidence before treating it as a quality threshold.
    ratio = median(ratios) if sample_size else None
    enough = sample_size >= minimum
    suggested = None
    if enough and ratio is not None and task.estimated_minutes is not None:
        suggested = max(1, min(1440, floor(task.estimated_minutes * ratio + 0.5)))
    return Response({
        "task_id": str(task.pk),
        "estimated_minutes": task.estimated_minutes,
        "sample_size": sample_size,
        "minimum_sample_size": minimum,
        "sufficient_history": enough,
        "median_actual_to_estimate_ratio": round(ratio, 3) if ratio is not None else None,
        "suggested_minutes": suggested,
        "basis": "effective_done_checkins_with_user_reported_duration_and_estimate_snapshot",
    })


@api_view(["GET", "PUT"])
@permission_classes(PERMISSIONS)
def decomposition_settings_view(request):
    workspace = _workspace(request.user)
    if not _decomposition_gate(workspace):
        return Response({"detail": "این قابلیت هنوز فعال نیست.", "code": "feature_not_enabled"}, status=404)
    if request.method == "GET":
        return Response({"partly_threshold": partly_threshold(workspace)})
    serializer = DecompositionSettingsSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    try:
        value = set_partly_threshold(workspace, serializer.validated_data["partly_threshold"])
    except DecompositionError as error:
        return Response({"detail": error.detail, "code": error.code}, status=error.status_code)
    return Response({"partly_threshold": value})


@api_view(["GET"])
@permission_classes(PERMISSIONS)
def decomposition_suggestion_view(request):
    workspace = _workspace(request.user)
    if not _decomposition_gate(workspace):
        return Response({"detail": "این قابلیت هنوز فعال نیست.", "code": "feature_not_enabled"}, status=404)
    task_id = request.query_params.get("task_id")
    if not task_id:
        return Response({"detail": "شناسهٔ کار لازم است.", "code": "task_id_required"}, status=400)
    try:
        payload = decomposition_suggestion(workspace, task_id)
    except DecompositionError as error:
        return Response({"detail": error.detail, "code": error.code}, status=error.status_code)
    return Response(payload)


@api_view(["POST"])
@permission_classes(PERMISSIONS)
def decomposition_propose_view(request):
    workspace = _workspace(request.user)
    if not _decomposition_gate(workspace):
        return Response({"detail": "این قابلیت هنوز فعال نیست.", "code": "feature_not_enabled"}, status=404)
    serializer = DecompositionProposalSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    values = serializer.validated_data
    try:
        return create_proposal_job(
            workspace=workspace,
            user=request.user,
            task_id=values["task_id"],
            expected_updated_at=values["expected_updated_at"],
            idempotency_key=values["idempotency_key"],
        )
    except DecompositionError as error:
        return Response({"detail": error.detail, "code": error.code}, status=error.status_code)


@api_view(["POST"])
@permission_classes(PERMISSIONS)
def decomposition_continue_view(request):
    workspace = _workspace(request.user)
    if not _decomposition_gate(workspace):
        return Response({"detail": "این قابلیت هنوز فعال نیست.", "code": "feature_not_enabled"}, status=404)
    serializer = DecompositionContinueSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    values = serializer.validated_data
    try:
        return Response(continue_as_is(
            workspace,
            values["task_id"],
            str(values["evidence_id"]),
            values["expected_updated_at"],
        ))
    except DecompositionError as error:
        return Response({"detail": error.detail, "code": error.code}, status=error.status_code)


@api_view(["POST"])
@permission_classes(PERMISSIONS)
def decomposition_apply_view(request, pk):
    workspace = _workspace(request.user)
    if not _decomposition_gate(workspace):
        return Response({"detail": "این قابلیت هنوز فعال نیست.", "code": "feature_not_enabled"}, status=404)
    serializer = DecompositionApplySerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    values = serializer.validated_data
    key = values.pop("idempotency_key")
    try:
        return apply_decomposition(
            workspace=workspace,
            user=request.user,
            decomposition_id=pk,
            values=values,
            key=key,
            request=request,
        )
    except DecompositionError as error:
        return Response({"detail": error.detail, "code": error.code}, status=error.status_code)


@api_view(["POST"])
@permission_classes(PERMISSIONS)
def decomposition_reject_view(request, pk):
    workspace = _workspace(request.user)
    if not _decomposition_gate(workspace):
        return Response({"detail": "این قابلیت هنوز فعال نیست.", "code": "feature_not_enabled"}, status=404)
    try:
        return Response(reject_decomposition(workspace=workspace, decomposition_id=pk))
    except DecompositionError as error:
        return Response({"detail": error.detail, "code": error.code}, status=error.status_code)
