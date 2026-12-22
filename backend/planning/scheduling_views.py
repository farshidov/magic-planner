from django.db import IntegrityError, transaction
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from accounts.permissions import CanUsePlanner
from analytics.flags import is_feature_enabled
from graph.idempotency import remember_response, replay_or_lock
from graph.models import Workspace
from graph.tenant import resolve_request_workspace

from .models import ScheduleProposal, SchedulingPreference
from .scheduling import (
    SchedulingError,
    confirm_schedule_proposal,
    create_schedule_proposal,
    preference_data,
    scheduling_enabled,
    set_scheduling_preferences,
)
from .scheduling_serializers import (
    ConfirmScheduleSerializer,
    CreateScheduleProposalSerializer,
    SchedulingPreferencesSerializer,
)

PERMISSIONS = [IsAuthenticated, CanUsePlanner]


def _workspace(user):
    return resolve_request_workspace(user)


def _off():
    return Response({"detail": "زمان‌بندی تأییدی هنوز فعال نیست.", "code": "feature_not_enabled"}, status=404)


def _error(error):
    return Response({"detail": error.detail, "code": error.code}, status=error.status_code)


@api_view(["GET", "PUT"])
@permission_classes(PERMISSIONS)
def scheduling_preferences_view(request):
    workspace = _workspace(request.user)
    if not scheduling_enabled(workspace):
        return _off()
    if request.method == "GET":
        row = SchedulingPreference.objects.filter(workspace=workspace).first()
        return Response({"preferences": preference_data(row), "timezone": request.user.profile.timezone})
    serializer = SchedulingPreferencesSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    row = set_scheduling_preferences(workspace, serializer.validated_data)
    return Response({"preferences": preference_data(row), "timezone": request.user.profile.timezone})


@api_view(["POST"])
@permission_classes(PERMISSIONS)
@transaction.atomic
def create_schedule_proposal_view(request):
    workspace = _workspace(request.user)
    if not scheduling_enabled(workspace):
        return _off()
    serializer = CreateScheduleProposalSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    try:
        proposal = create_schedule_proposal(workspace, serializer.validated_data["week_start"])
    except SchedulingError as error:
        return _error(error)
    return Response({
        "id": str(proposal.pk),
        "status": proposal.status,
        "expires_at": proposal.expires_at.isoformat(),
        "proposal": proposal.proposal_data,
    }, status=201)


@api_view(["GET"])
@permission_classes(PERMISSIONS)
def schedule_proposal_view(request, pk):
    workspace = _workspace(request.user)
    if not scheduling_enabled(workspace):
        return _off()
    proposal = ScheduleProposal.objects.filter(workspace=workspace, pk=pk).first()
    if proposal is None:
        return Response({"detail": "این پیش‌نویس برنامه پیدا نشد.", "code": "schedule_proposal_unavailable"}, status=404)
    return Response({
        "id": str(proposal.pk),
        "status": proposal.status,
        "expires_at": proposal.expires_at.isoformat(),
        "proposal": proposal.proposal_data,
    })


@api_view(["POST"])
@permission_classes(PERMISSIONS)
@transaction.atomic
def confirm_schedule_proposal_view(request, pk):
    workspace = _workspace(request.user)
    if not scheduling_enabled(workspace):
        return _off()
    serializer = ConfirmScheduleSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    values = serializer.validated_data
    rows = [
        {
            "task_id": str(row["task_id"]),
            "commitment_id": str(row["commitment_id"]) if row.get("commitment_id") else None,
            "date": row["date"].isoformat(),
            "start": row["start"].strftime("%H:%M"),
            "duration_minutes": row["duration_minutes"],
        }
        for row in values["items"]
    ]
    payload = {"proposal_id": str(pk), "items": rows}
    workspace = Workspace.objects.select_for_update().get(pk=workspace.pk)
    fingerprint, replay = replay_or_lock(
        workspace,
        "schedule.proposal.confirm",
        values["idempotency_key"],
        payload,
    )
    if replay:
        return replay
    try:
        # A savepoint keeps a rejected selection at zero rows, including a concurrent uniqueness clash.
        with transaction.atomic():
            result = confirm_schedule_proposal(workspace, pk, values["items"], request=request)
    except SchedulingError as error:
        return _error(error)
    except IntegrityError:
        return _error(SchedulingError(
            "schedule_commitment_conflict", "برای یکی از روزها هم‌زمان تعهد دیگری ثبت شد؛ برنامه را دوباره بسازید.", 409,
        ))
    response = Response(result, status=201)
    return remember_response(
        workspace,
        "schedule.proposal.confirm",
        values["idempotency_key"],
        fingerprint,
        response,
    )
