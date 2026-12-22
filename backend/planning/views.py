from django.db import transaction
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from accounts.permissions import CanUsePlanner
from analytics.flags import is_feature_enabled
from graph.idempotency import remember_response, replay_or_lock
from graph.models import WorkItem, Workspace
from graph.tenant import resolve_request_workspace

from .models import PrimaryFocusAssignment
from .serializers import SetPrimaryFocusSerializer
from .services import PlanningMutationError, set_primary_focus

PERMISSIONS = [IsAuthenticated, CanUsePlanner]


def _workspace(user):
    return resolve_request_workspace(user)


def _item_data(item):
    return {"id": str(item.id), "title": item.title, "status": item.status, "eligible": item.status in WorkItem.STATUS_ACTIVE}


def _assignment_data(row):
    return {
        "id": str(row.id),
        "objective": _item_data(row.objective),
        "source": row.source,
        "started_at": row.started_at.isoformat(),
        "ended_at": row.ended_at.isoformat() if row.ended_at else None,
    }


def _snapshot(workspace):
    active = PrimaryFocusAssignment.objects.filter(workspace=workspace, ended_at__isnull=True).select_related("objective").first()
    history = PrimaryFocusAssignment.objects.filter(workspace=workspace).select_related("objective")[:50]
    return {"active": _assignment_data(active) if active else None, "history": [_assignment_data(row) for row in history]}


@api_view(["GET", "POST"])
@permission_classes(PERMISSIONS)
@transaction.atomic
def primary_focus_view(request):
    workspace = _workspace(request.user)
    if not is_feature_enabled(workspace, "today_primary_focus"):
        return Response({"detail": "این قابلیت هنوز فعال نیست.", "code": "feature_not_enabled"}, status=404)
    if request.method == "GET":
        return Response(_snapshot(workspace))
    return _set_primary_focus(request, workspace)


def _set_primary_focus(request, workspace):
    serializer = SetPrimaryFocusSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    values = serializer.validated_data
    key = values.get("idempotency_key", "")
    objective_id = values["objective_id"]
    expected_id = values["expected_assignment_id"]
    payload = {
        "objective_id": str(objective_id) if objective_id else None,
        "expected_assignment_id": str(expected_id) if expected_id else None,
    }

    # Serialize all transitions, including requests without an idempotency key.
    workspace = Workspace.objects.select_for_update().get(pk=workspace.pk)
    fingerprint, replay = replay_or_lock(workspace, "primary_focus.set", key, payload)
    if replay:
        return replay

    try:
        set_primary_focus(workspace, request.user, objective_id, expected_id, request=request)
    except PlanningMutationError as error:
        return Response(
            {"detail": error.detail, "code": error.code, **error.data},
            status=error.status_code,
        )
    response = Response(_snapshot(workspace))
    return remember_response(workspace, "primary_focus.set", key, fingerprint, response)
