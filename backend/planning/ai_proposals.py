from datetime import date, timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from rest_framework import serializers
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from accounts.permissions import CanUsePlanner
from ai.proposals import decision_metadata, link_draft_decisions, propose_json
from graph.idempotency import replay_or_lock
from graph.models import Draft, IdempotencyRecord, WorkItem, Workspace
from jobs.services import reserve_ai_attempt

from .advanced_services import _hierarchy_ids, _source_snapshot, create_weekly_adjustments_draft
from .advanced_views import _draft_receipt
from .commitment_views import _check_flag, _error, _feature_off, _workspace
from .models import StrategicCommitment, WeeklyReview
from .review_views import _summary
from .services import PlanningMutationError


class WeeklyProposalSerializer(serializers.Serializer):
    week_start = serializers.DateField()
    instructions = serializers.CharField(max_length=1000, allow_blank=True, required=False, default="")
    idempotency_key = serializers.CharField(max_length=64, allow_blank=False)


def _snapshot(workspace, week_start):
    review = WeeklyReview.objects.filter(workspace=workspace, week_start=week_start).first()
    summary = _summary(workspace, week_start, review)
    days = []
    selected_ids = set()
    noneditable_dates = set(StrategicCommitment.objects.filter(workspace=workspace, date__gte=week_start + timedelta(days=7), date__lte=week_start + timedelta(days=13), status=StrategicCommitment.STATUS_MISSED).values_list("date", flat=True))
    for day in summary["next_week"]["days"]:
        if not day["editable"] or date.fromisoformat(day["date"]) in noneditable_dates:
            continue
        commitment = day["commitment"]
        tasks = []
        for task in day["eligible_tasks"]:
            if task["id"] not in selected_ids and len(selected_ids) >= 20:
                continue
            selected_ids.add(task["id"])
            tasks.append({"id": task["id"], "title": task["title"][:120]})
        days.append({"date": day["date"], "commitment": {"id": commitment["id"], "task_id": commitment["task"]["id"]} if commitment else None, "eligible_tasks": tasks})
    commitment_revisions = {str(row.pk): row.updated_at.isoformat() for row in StrategicCommitment.objects.filter(workspace=workspace, pk__in=[day["commitment"]["id"] for day in days if day["commitment"]])}
    task_ids = {task["id"] for day in days for task in day["eligible_tasks"]}
    items = list(WorkItem.objects.filter(workspace=workspace, pk__in=task_ids).select_related("parent__parent__parent"))
    revisions = _source_snapshot(workspace, _hierarchy_ids(items))
    return {"summary": summary["summary"], "momentum": summary["momentum"], "days": days, "commitment_revisions": commitment_revisions}, revisions


def _validate(candidate, snapshot):
    if not isinstance(candidate, dict) or set(candidate) != {"adjustments"}:
        raise ValueError("invalid_candidate")
    rows = candidate["adjustments"]
    if not isinstance(rows, list) or not 1 <= len(rows) <= 7:
        raise ValueError("invalid_adjustments")
    days = {day["date"]: day for day in snapshot["days"]}
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"date", "task_id", "expected_commitment_id"}:
            raise ValueError("invalid_fields")
        day = days.get(row["date"])
        if day is None or row["date"] in seen:
            raise ValueError("invalid_date")
        seen.add(row["date"])
        commitment = day["commitment"]
        if row["expected_commitment_id"] != (commitment["id"] if commitment else None):
            raise ValueError("invalid_commitment")
        allowed = {task["id"] for task in day["eligible_tasks"]}
        if row["task_id"] is not None and row["task_id"] not in allowed:
            raise ValueError("invalid_task")
        if row["task_id"] is None and commitment is None:
            raise ValueError("empty_change")
        if commitment and row["task_id"] == commitment["task_id"]:
            raise ValueError("unchanged_commitment")
    return candidate


@api_view(["POST"])
@permission_classes([IsAuthenticated, CanUsePlanner])
def weekly_ai_proposal_view(request):
    workspace = _workspace(request.user)
    if not _check_flag(workspace):
        return _feature_off()
    serializer = WeeklyProposalSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    values = serializer.validated_data
    week = values["week_start"]
    if week.weekday() != 5 or week + timedelta(days=13) < timezone.localdate():
        return Response({"code": "week_start_invalid"}, status=400)
    if not settings.OPENAI_API_KEY:
        return Response({"code": "provider_unavailable"}, status=503)
    operation = "planning.weekly_adjustment.propose"
    key = values["idempotency_key"]
    with transaction.atomic():
        fingerprint, replay = replay_or_lock(workspace, operation, key, {"week_start": week.isoformat(), "instructions": values["instructions"]})
        if replay:
            return replay
        receipt = IdempotencyRecord.objects.create(workspace=workspace, operation=operation, key=key, request_hash=fingerprint)
    def finish(response):
        IdempotencyRecord.objects.filter(pk=receipt.pk, workspace=workspace).update(response_payload=response.data, response_status=response.status_code, completed_at=timezone.now())
        return response
    allowed, error = reserve_ai_attempt(request.user.pk)
    if not allowed:
        return finish(Response({"code": error or "decision_usage_limit"}, status=429))
    try:
        snapshot, revisions = _snapshot(workspace, week)
        option_ids = {task["id"]: task["title"] for day in snapshot["days"] for task in day["eligible_tasks"]}
        option_ids.update({day["commitment"]["id"]: "Existing commitment" for day in snapshot["days"] if day["commitment"]})
        ancestry = list(WorkItem.objects.filter(workspace=workspace, pk__in=revisions).values("id", "title", "okr_level", "parent_id", "updated_at"))
        ancestry = [{**row, "id": str(row["id"]), "title": row["title"][:120], "parent_id": str(row["parent_id"]) if row["parent_id"] else None, "updated_at": row["updated_at"].isoformat()} for row in ancestry]
        proposal = propose_json(
            workspace=workspace, decision_key="planning.weekly", observed=snapshot,
            explicit={"instructions": values["instructions"], "week_start": week.isoformat()},
            graph=ancestry, options=option_ids,
            messages=[{"role": "system", "content": "Propose weekly adjustments only. Return JSON with adjustments: date, task_id, expected_commitment_id. Use only supplied IDs and dates; no other fields. No execution, status or metric changes."}],
            validator=lambda candidate: _validate(candidate, snapshot),
        )
        with transaction.atomic():
            Workspace.objects.select_for_update().get(pk=workspace.pk)
            list(WorkItem.objects.select_for_update().filter(workspace=workspace, pk__in=revisions).values_list("pk", flat=True))
            list(StrategicCommitment.objects.select_for_update().filter(workspace=workspace, date__gte=week + timedelta(days=7), date__lte=week + timedelta(days=13)).values_list("pk", flat=True))
            current, current_revisions = _snapshot(workspace, week)
            if current != snapshot or current_revisions != revisions:
                return finish(Response({"code": "stale_revision"}, status=409))
            rows = proposal.get("adjustments", [])
            if rows:
                _validate({"adjustments": rows}, snapshot)
                adjustments = [{**row, "date": date.fromisoformat(row["date"])} for row in rows]
                draft = create_weekly_adjustments_draft(workspace, request.user, week_start=week, adjustments=adjustments)
                draft.source_revisions = revisions
                draft.provenance = {**draft.provenance, "origin": "ai_candidate"}
                draft.payload = {**draft.payload, **decision_metadata(proposal)}
                draft.save(update_fields=["source_revisions", "provenance", "payload"])
            else:
                draft = Draft.objects.create(workspace=workspace, kind=Draft.KIND_WEEKLY_ADJUSTMENT, source="weekly_review", payload={"action": "apply_weekly_adjustments", "week_start": week.isoformat(), "adjustments": [], **decision_metadata(proposal)}, source_revisions=revisions, provenance={"origin": "ai_candidate", "policy_version": "weekly-adjustments-v1"}, expires_at=timezone.now() + timedelta(minutes=getattr(settings, "DRAFT_TTL_MINUTES", 30)))
            link_draft_decisions(draft)
            return finish(Response(_draft_receipt(draft), status=201))
    except PlanningMutationError as error:
        return finish(_error(error))
    except Exception:
        return finish(Response({"code": "proposal_failed", "detail": "پیشنهاد آماده نشد؛ برای تلاش دوباره درخواست جدیدی ثبت کنید."}, status=503))
