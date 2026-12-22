from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from accounts.permissions import CanUsePlanner
from graph.models import Workspace

from .flags import get_feature_snapshot
from .context import set_workspace_id


@api_view(["GET"])
@permission_classes([IsAuthenticated, CanUsePlanner])
def features_view(request):
    workspace, _ = Workspace.objects.get_or_create(
        owner=request.user, defaults={"name": "فضای شخصی"}
    )
    set_workspace_id(workspace.pk)
    return Response({"features": get_feature_snapshot(workspace)})
