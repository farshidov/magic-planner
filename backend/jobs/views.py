from django.shortcuts import get_object_or_404
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from accounts.permissions import CanUsePlanner
from graph.models import Workspace

from .models import ProposalJob
from .services import public_job_payload


@api_view(["GET"])
@permission_classes([IsAuthenticated, CanUsePlanner])
def proposal_job_view(request, pk):
    workspace = get_object_or_404(Workspace, owner=request.user)
    job = get_object_or_404(
        ProposalJob.objects.select_related("result_draft"),
        pk=pk,
        workspace=workspace,
        requested_by=request.user,
    )
    return Response(public_job_payload(job))
