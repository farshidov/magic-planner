from __future__ import annotations

from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from accounts.permissions import CanUsePlanner
from graph.tenant import resolve_request_workspace
from .models import AutomationBatch, AutomationQuestion
from .services import answer_question, batch_detail, reject_question, undo_batch

PERMISSIONS = [IsAuthenticated, CanUsePlanner]


def _workspace(request):
    return resolve_request_workspace(request.user, create=False)


def _error(exc):
    code = str(exc)[:64]
    return Response({"error": code}, status=status.HTTP_409_CONFLICT if "revision" in code or "stale" in code or "conflict" in code else status.HTTP_400_BAD_REQUEST)


@api_view(["GET"])
@permission_classes(PERMISSIONS)
def questions_view(request):
    workspace = _workspace(request)
    if workspace is None:
        return Response({"results": []})
    rows = AutomationQuestion.objects.filter(workspace=workspace, status=AutomationQuestion.STATUS_PENDING).order_by("created_at")[:100]
    return Response({"results": [{
        "id": str(row.pk), "work_item_id": str(row.work_item_id) if row.work_item_id else None,
        "text": row.text, "options": row.options,
        "reason": (row.payload or {}).get("reason", "ambiguous_candidate"),
        "revision": row.revision, "created_at": row.created_at,
    } for row in rows]})


@api_view(["POST"])
@permission_classes(PERMISSIONS)
def answer_question_view(request, pk):
    workspace = _workspace(request)
    row = get_object_or_404(AutomationQuestion, pk=pk, workspace=workspace)
    answer = request.data.get("answer")
    revision = request.data.get("revision")
    if not isinstance(answer, str) or isinstance(revision, bool) or not isinstance(revision, int):
        return Response({"error": "invalid_answer"}, status=400)
    try:
        return Response(answer_question(row, answer=answer, revision=revision))
    except Exception as exc:
        return _error(exc)


@api_view(["POST"])
@permission_classes(PERMISSIONS)
def reject_question_view(request, pk):
    workspace = _workspace(request)
    row = get_object_or_404(AutomationQuestion, pk=pk, workspace=workspace)
    revision = request.data.get("revision")
    if isinstance(revision, bool) or not isinstance(revision, int):
        return Response({"error": "invalid_revision"}, status=400)
    try:
        return Response(reject_question(row, revision=revision))
    except Exception as exc:
        return _error(exc)


@api_view(["GET"])
@permission_classes(PERMISSIONS)
def batches_view(request):
    workspace = _workspace(request)
    if workspace is None:
        return Response({"results": []})
    rows = AutomationBatch.objects.filter(workspace=workspace).order_by("-created_at")[:100]
    return Response({"results": [{
        "id": str(row.pk), "status": row.status, "revision": row.revision,
        "summary": batch_detail(row)["summary"], "created_at": row.created_at,
        "applied_at": row.applied_at,
        "can_undo": batch_detail(row)["can_undo"],
    } for row in rows]})


@api_view(["GET"])
@permission_classes(PERMISSIONS)
def batch_view(request, pk):
    workspace = _workspace(request)
    row = get_object_or_404(AutomationBatch, pk=pk, workspace=workspace)
    result = batch_detail(row)
    result["revision"] = row.revision
    return Response(result)


@api_view(["POST"])
@permission_classes(PERMISSIONS)
def undo_batch_view(request, pk):
    workspace = _workspace(request)
    row = get_object_or_404(AutomationBatch, pk=pk, workspace=workspace)
    revision = request.data.get("revision")
    if isinstance(revision, bool) or not isinstance(revision, int):
        return Response({"error": "invalid_revision"}, status=400)
    if revision != row.revision:
        return Response({"error": "batch_revision_conflict"}, status=409)
    try:
        return Response(undo_batch(row, expected_revision=revision))
    except Exception as exc:
        return _error(exc)
