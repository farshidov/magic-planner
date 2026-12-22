import uuid
import math

from django.conf import settings
from django.db.models import Count
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from accounts.permissions import CanUsePlanner
from graph.tenant import resolve_request_workspace

from .catalog import CATALOG
from .models import DecisionAttempt, DecisionSignal


def _page(request, queryset, serialize):
    try:
        limit = min(100, max(1, int(request.query_params.get("limit", 25))))
        offset = max(0, int(request.query_params.get("offset", 0)))
    except (ValueError, TypeError):
        return Response({"detail": "limit and offset must be integers"}, status=400)
    count = queryset.count()
    return Response({"count": count, "limit": limit, "offset": offset,
                     "results": [serialize(row) for row in queryset[offset:offset + limit]]})


def _workspace(request):
    return resolve_request_workspace(request.user, create=False)


def _attempt(row, raw=False):
    snapshot = row.state_snapshot if isinstance(row.state_snapshot, dict) else {}
    gate = row.gate if isinstance(row.gate, dict) else {}
    answers = row.answers if isinstance(row.answers, dict) else {}
    primary = next((value for value in answers.values() if isinstance(value, dict)), {})
    result = {"id": str(row.pk), "decision_key": row.decision_key, "draft_id": str(row.draft_id) if row.draft_id else None,
              "attempt": row.attempt, "status": row.status, "outcome": row.outcome,
              "user_action": row.user_action, "options": snapshot.get("options", []),
              "confidence": primary.get("confidence", primary.get("noul")),
              "blocker": gate.get("reason", ""),
              "clarification_question": getattr(row, "clarification_question", "") or gate.get("clarification_question", ""),
              "llm_model": row.llm_model, "jev_model": row.jev_model, "created_at": row.created_at,
              "run_id": str(row.run_id) if getattr(row, "run_id", None) else None,
              "actor": getattr(row, "actor", ""), "error_code": getattr(row, "error_code", ""),
              "elapsed_ms": getattr(row, "elapsed_ms", None)}
    if raw:
        result.update(state_snapshot=row.state_snapshot, candidate=row.candidate, answers=row.answers, gate=row.gate)
    return result


@api_view(["GET"])
@permission_classes([IsAuthenticated, CanUsePlanner])
def catalog(request):
    return Response({"results": CATALOG})


@api_view(["GET"])
@permission_classes([IsAuthenticated, CanUsePlanner])
def attempts(request):
    queryset = DecisionAttempt.objects.filter(workspace=_workspace(request), requested_by=request.user)
    draft_id = request.query_params.get("draft_id")
    if draft_id:
        try:
            uuid.UUID(draft_id)
        except (ValueError, TypeError):
            return Response({"detail": "Invalid draft_id"}, status=400)
        queryset = queryset.filter(draft_id=draft_id)
    return _page(request, queryset.order_by("-created_at", "-pk"),
                 lambda row: _attempt(row, request.query_params.get("raw") == "1"))


@api_view(["GET"])
@permission_classes([IsAuthenticated, CanUsePlanner])
def signals(request):
    queryset = DecisionSignal.objects.filter(workspace=_workspace(request), user=request.user).order_by("-updated_at", "-pk")
    return _page(request, queryset, lambda row: {
        "id": str(row.pk), "decision_key": row.decision_key, "value": row.value,
        "source": row.source, "status": row.status, "confidence": row.confidence,
        "observations": row.observations, "last_observed_at": row.last_observed_at,
        "updated_at": row.updated_at, "kind": getattr(row, "kind", ""),
        "scope_key": getattr(row, "scope_key", ""), "outcome": getattr(row, "outcome", ""),
    })


@api_view(["GET"])
@permission_classes([IsAuthenticated, CanUsePlanner])
def calibration(request):
    queryset = DecisionAttempt.objects.filter(workspace=_workspace(request), requested_by=request.user)
    rows = queryset.values("decision_key", "status").annotate(count=Count("id")).order_by("decision_key", "status")
    response = _page(request, rows, lambda row: row)
    if response.status_code != 200:
        return response
    sample = list(queryset.order_by("-created_at", "-pk").values("run_id", "attempt", "user_action", "answers", "jev_model", "elapsed_ms")[:1000])
    confidence_bins = {"0.0-0.5": 0, "0.5-0.8": 0, "0.8-1.0": 0}
    outcomes = {"accept": 0, "edit": 0, "reject": 0}
    latencies = []
    for row in sample:
        if row["user_action"] in outcomes:
            outcomes[row["user_action"]] += 1
        if row["elapsed_ms"] is not None:
            latencies.append(row["elapsed_ms"])
        if row["jev_model"] and isinstance(row["answers"], dict):
            answer = next((value for value in row["answers"].values() if isinstance(value, dict)), {})
            confidence = answer.get("confidence", answer.get("noul", answer.get("probability")))
            if isinstance(confidence, (int, float)) and not isinstance(confidence, bool) and math.isfinite(confidence) and 0 <= confidence <= 1:
                bucket = "0.0-0.5" if confidence < 0.5 else "0.5-0.8" if confidence < 0.8 else "0.8-1.0"
                confidence_bins[bucket] += 1
    response.data["summary"] = {
        "attempt_count": queryset.count(), "sample_size": len(sample), "sample_limit": 1000,
        "sample_run_count": len({row["run_id"] for row in sample}),
        "sample_retry_count": sum(row["attempt"] > 1 for row in sample),
        "confidence_bins": confidence_bins, "outcomes": outcomes,
        "latency_ms": {"count": len(latencies), "mean": sum(latencies) / len(latencies) if latencies else None,
                       "max": max(latencies) if latencies else None},
    }
    return response


@api_view(["POST"])
@permission_classes([IsAuthenticated, CanUsePlanner])
def notification_report(request):
    if not getattr(settings, "DECISION_REGISTRY_ENABLED", True):
        return Response({"detail": "Decision registry is disabled."}, status=404)
    choices = {"permission": {"granted", "denied", "default"}, "test": {"requested", "shown", "failed"}}
    kind = request.data.get("kind")
    result = request.data.get("result")
    if not isinstance(kind, str) or not isinstance(result, str) or result not in choices.get(kind, set()):
        return Response({"detail": "Invalid notification report."}, status=400)
    if _workspace(request) is None:
        return Response({"detail": "Workspace not found."}, status=404)
    return Response({"accepted": True}, status=202)
