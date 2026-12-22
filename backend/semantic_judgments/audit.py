"""Bounded observation of successful direct product choices."""

import json
import hashlib
import logging
import re
import uuid

from django.db import IntegrityError, transaction
from django.conf import settings
from django.core.exceptions import RequestDataTooBig
from django.http.request import RawPostDataException

from graph.models import Workspace
from .models import DecisionAttempt
from .registry import DecisionSpec, build_decision_context, digest, record_decision_attempt, upsert_decision_signal

logger = logging.getLogger(__name__)

WORK_FIELDS = frozenset("title body okr_level parent_id due_on defer_on remind_time importance urgency estimated_minutes recurrence status start_on end_on theme priority okr_status metric_target metric_unit metric_current user_pin_rank".split())
ROUTES = [
    (r"/api/capture/", {"POST"}, "capture.request", WORK_FIELDS),
    (r"/api/items/", {"POST"}, "work.create", WORK_FIELDS),
    (r"/api/items/[0-9a-f-]+/", {"PATCH", "PUT", "DELETE"}, "work.edit", WORK_FIELDS),
    (r"/api/pins/", {"POST"}, "today.pin", frozenset({"pins"})),
    (r"/api/planning/primary-focus/", {"POST", "PUT", "PATCH"}, "objective.focus", frozenset({"objective_id"})),
    (r"/api/planning/commitments/(?:start/|[0-9a-f-]+/(?:reschedule|cancel)/)?", {"POST"}, "commitment.change", frozenset({"item_id", "task_id", "date", "scheduled_date", "reason", "minutes", "duration_minutes"})),
    (r"/api/planning/weekly-review/", {"POST"}, "weekly.reflection", frozenset({"week_start", "status", "reflection_answer"})),
    (r"/api/planning/schedule/preferences/", {"PUT", "PATCH", "POST"}, "weekly.strategic_days", frozenset({"minimum_focus_minutes", "weekly_focus_days"})),
    (r"/api/auth/me/", {"PATCH"}, "notification.quiet", frozenset({"quiet_start", "quiet_end", "morning_start", "morning_end", "timezone", "daily_push_enabled", "morning_digest_enabled", "morning_digest_time", "night_summary_enabled", "night_summary_time"})),
    (r"/api/decisions/notification-report/", {"POST"}, "notification.permission", frozenset({"kind", "result"})),
    (r"/api/planning/experiments/[0-9a-f-]+/lifecycle/", {"POST"}, "experiment.lifecycle", frozenset({"lifecycle"})),
    (r"/api/planning/experiments/[0-9a-f-]+/evaluation/", {"POST"}, "experiment.evaluation", frozenset({"evaluation", "evidence_summary"})),
    (r"/api/execution/checkins/", {"POST"}, "execution.complete", frozenset({"item_id", "task_id", "result", "actual_minutes", "note"})),
    (r"/api/execution/checkins/[0-9a-f-]+/undo/", {"POST"}, "execution.undo", frozenset()),
    (r"/api/execution/sessions/", {"POST", "PATCH"}, "focus.session", frozenset({"item_id", "duration_minutes", "action", "status"})),
    (r"/api/focus-blocks/", {"POST"}, "focus.duration", frozenset({"task_id", "scheduled_start", "scheduled_end", "timezone"})),
    (r"/api/focus-blocks/[0-9a-f-]+/cancel/", {"POST"}, "focus.cancel", frozenset({"reason"})),
    (r"/api/calendar/calendars/select/", {"POST"}, "calendar.select", frozenset({"calendar_ids"})),
    (r"/api/calendar/mirror/enable/", {"POST"}, "calendar.mirror", frozenset({"enabled"})),
    (r"/api/calendar/mirror/cases/[0-9a-f-]+/resolve/", {"POST"}, "calendar.reconcile", frozenset({"choice"})),
    (r"/api/onboarding/focus/", {"POST"}, "onboarding.focus", frozenset({"objective_id", "title"})),
    (r"/api/onboarding/brain-dump/", {"POST"}, "onboarding.brain_dump", frozenset({"text"})),
    (r"/api/onboarding/proposal/", {"POST"}, "proposal.onboarding_hierarchy", frozenset()),
    (r"/api/onboarding/proposal/manual/", {"POST"}, "proposal.onboarding_hierarchy", frozenset({"key_result", "initiative", "metric_target", "metric_unit"})),
    (r"/api/onboarding/proposal/reject/", {"POST"}, "onboarding.progress", frozenset()),
    (r"/api/execution/decompositions/settings/", {"PUT"}, "proposal.task_decomposition", frozenset({"partly_threshold"})),
    (r"/api/execution/decompositions/(?:propose|continue)/", {"POST"}, "proposal.task_decomposition", frozenset({"task_id", "evidence_id", "expected_updated_at"})),
    (r"/api/execution/decompositions/[0-9a-f-]+/(?:apply|reject)/", {"POST"}, "proposal.task_decomposition", frozenset({"tasks", "resolve_decision", "confirm_source_plan_handling"})),
    (r"/api/planning/schedule/proposals/", {"POST"}, "planning.weekly", frozenset({"week_start"})),
    (r"/api/planning/schedule/proposals/[0-9a-f-]+/confirm/", {"POST"}, "planning.weekly", frozenset({"items"})),
    (r"/api/planning/weekly-adjustments/drafts/", {"POST"}, "weekly.adjustment_edit", frozenset({"week_start", "adjustments"})),
    (r"/api/planning/experiments/(?:drafts/|[0-9a-f-]+/draft/)", {"POST"}, "experiment.select", frozenset({"key_result_id", "title", "hypothesis", "success_signal_text", "review_at", "expected_updated_at", "actions"})),
    (r"/api/drafts/[0-9a-f-]+/(?:apply|reject)/", {"POST"}, "draft.action", frozenset({"accepted"})),
    (r"/api/onboarding/(?:complete|skip|first-must-win-visible)/", {"POST"}, "onboarding.progress", frozenset()),
    (r"/api/coach/prefs/", {"PUT", "PATCH"}, "coach.preference", frozenset({"realtime_voice", "realtime_thinking"})),
    (r"/api/coach/memory/", {"POST"}, "coach.memory", frozenset({"content"})),
    (r"/api/coach/memory/[0-9a-f-]+/", {"DELETE"}, "coach.memory", frozenset()),
]

FIELD_DECISIONS = {
    "title": "work.title", "body": "work.body", "okr_level": "work.level", "parent_id": "hierarchy.parent",
    "due_on": "work.due", "defer_on": "work.defer", "remind_time": "work.remind_time",
    "importance": "work.importance", "urgency": "work.urgency", "estimated_minutes": "work.estimate",
    "recurrence": "work.recurrence", "status": "work.status", "start_on": "objective.start",
    "end_on": "objective.end", "theme": "kr.theme", "okr_status": "kr.result", "priority": "initiative.priority",
    "metric_target": "kr.target", "metric_current": "kr.current", "metric_unit": "kr.unit", "user_pin_rank": "task.pin",
}


def _route(path, method):
    return next(((key, fields) for pattern, methods, key, fields in ROUTES if method in methods and re.fullmatch(pattern, path)), None)


def _submitted(request, fields):
    try:
        length = int(request.META.get("CONTENT_LENGTH") or 0)
    except (ValueError, TypeError):
        return {}, ""
    if request.content_type != "application/json" or length < 0 or length > 65536:
        return {}, ""
    try:
        payload = json.loads(request.body or b"{}")
    except (ValueError, UnicodeDecodeError, RequestDataTooBig, RawPostDataException):
        return {}, ""
    if not isinstance(payload, dict):
        return {}, ""
    values = {key: value[:1000] if isinstance(value, str) else value for key, value in payload.items()
              if key in fields and (value is None or isinstance(value, (str, bool, int, float)))}
    if "calendar_ids" in fields and isinstance(payload.get("calendar_ids"), list):
        values["calendar_ids"] = [item[:64] for item in payload["calendar_ids"][:12] if isinstance(item, str)]
    if "pins" in fields and isinstance(payload.get("pins"), list):
        values["pins"] = [{key: value for key, value in row.items() if key in {"item_id", "rank"} and isinstance(value, (str, int))}
                          for row in payload["pins"][:100] if isinstance(row, dict)]
    if "minimum_focus_minutes" in fields:
        for field in ("working_windows", "protected_windows"):
            if isinstance(payload.get(field), list):
                values[field] = [{key: value for key, value in row.items()
                                  if key in {"weekday", "start", "end"} and isinstance(value, (str, int))
                                  and (not isinstance(value, str) or len(value) <= 16)}
                                 for row in payload[field][:14] if isinstance(row, dict)]
    nested_fields = {
        "items": {"task_id", "commitment_id", "date", "start", "duration_minutes"},
        "adjustments": {"date", "task_id", "expected_commitment_id"},
        "actions": {"work_item_id", "role"},
    }
    def bounded_rows(source, field):
        rows = source.get(field)
        if not isinstance(rows, list):
            return None
        return [{key: value[:300] if isinstance(value, str) else value for key, value in row.items()
                 if key in nested_fields[field] and (value is None or isinstance(value, (str, int, float, bool)))}
                for row in rows[:7] if isinstance(row, dict)]

    for field in nested_fields:
        if field in fields:
            rows = bounded_rows(payload, field)
            if rows is not None:
                values[field] = rows
    if "tasks" in fields and isinstance(payload.get("tasks"), list):
        values["tasks"] = [item[:300] for item in payload["tasks"][:8] if isinstance(item, str)]
    if "accepted" in fields and isinstance(payload.get("accepted"), dict):
        accepted = payload["accepted"]
        allowed = {"action", "title", "hypothesis", "success_signal_text", "review_at", "experiment_id", "expected_updated_at"}
        values["accepted"] = {key: value[:1000] if isinstance(value, str) else value for key, value in accepted.items()
                              if key in allowed and (value is None or isinstance(value, (str, int, float, bool)))}
        for field in ("actions", "adjustments"):
            rows = bounded_rows(accepted, field)
            if rows is not None:
                values["accepted"][field] = rows
    return values, str(payload.get("idempotency_key") or "")[:256]


class ProductDecisionAuditMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if not getattr(settings, "DECISION_REGISTRY_ENABLED", True):
            return self.get_response(request)
        try:
            route = _route(request.path, request.method)
            submitted, body_key = _submitted(request, route[1]) if route else (None, "")
        except Exception:
            logger.warning("product_decision_audit_failed")
            return self.get_response(request)
        response = self.get_response(request)
        user = getattr(request, "_workgraph_user", None)
        if not route or not 200 <= response.status_code < 300 or not getattr(user, "is_authenticated", False):
            return response
        if request.path == "/api/auth/me/" and not submitted:
            return response
        try:
            with transaction.atomic():
                workspace = Workspace.objects.filter(owner=user).first()
                if workspace is None:
                    return response
                key = request.META.get("HTTP_IDEMPOTENCY_KEY", "")[:256] or body_key
                body_hash = hashlib.sha256(request.body).hexdigest() if request.content_type == "application/json" else ""
                fingerprint = digest({"path": request.path, "method": request.method, "body_hash": body_hash})
                request_id = getattr(request, "workgraph_request_id", "") or getattr(request, "request_id", "") or str(uuid.uuid4())
                run_id = uuid.uuid5(uuid.NAMESPACE_URL, f"product-audit:{workspace.pk}:{key or request_id}:{fingerprint}")
                if DecisionAttempt.objects.filter(workspace=workspace, run_id=run_id, attempt=1).exists():
                    return response
                decision_key = "work.delete" if route[0] == "work.edit" and request.method == "DELETE" else route[0]
                if decision_key == "draft.action":
                    from graph.models import Draft
                    draft_id = request.path.split("/")[3]
                    draft = Draft.objects.filter(workspace=workspace, pk=draft_id).only("kind", "payload").first()
                    kind = draft.kind if draft else None
                    action = request.path.split("/")[4]
                    decision_key = {
                        (Draft.KIND_ONBOARDING, "apply"): "onboarding.accept",
                        (Draft.KIND_ONBOARDING, "reject"): "onboarding.progress",
                        (Draft.KIND_WEEKLY_ADJUSTMENT, "apply"): "weekly.adjustment_accept",
                        (Draft.KIND_WEEKLY_ADJUSTMENT, "reject"): "weekly.adjustment_reject",
                        (Draft.KIND_EXPERIMENT, "apply"): "experiment.select",
                        (Draft.KIND_EXPERIMENT, "reject"): "experiment.select",
                    }.get((kind, action))
                    if not decision_key:
                        return response
                if request.path == "/api/decisions/notification-report/" and submitted.get("kind") == "test":
                    decision_key = "notification.test"
                decision_keys = [decision_key]
                if decision_key in {"work.create", "work.edit", "capture.request"}:
                    decision_keys.extend(sorted({FIELD_DECISIONS[field] for field in submitted if field in FIELD_DECISIONS}))
                if decision_key == "capture.request" and "due_on" in submitted:
                    decision_keys.append("capture.date")
                if decision_key == "weekly.adjustment_accept" and "adjustments" in submitted.get("accepted", {}):
                    original = [{key: value for key, value in row.items() if key in {"date", "task_id", "expected_commitment_id"}}
                                for row in draft.payload.get("adjustments", []) if isinstance(row, dict)]
                    if submitted["accepted"]["adjustments"] != original:
                        decision_keys.append("weekly.adjustment_edit")
                if decision_key == "experiment.select":
                    experiment_fields = submitted.get("accepted", submitted)
                    decision_keys.extend(key for field, key in (("hypothesis", "experiment.hypothesis"), ("success_signal_text", "experiment.signal"), ("actions", "experiment.actions"), ("review_at", "experiment.review")) if field in experiment_fields)
                if request.path == "/api/auth/me/":
                    if {"morning_start", "morning_end"} & submitted.keys():
                        decision_keys.append("notification.morning")
                path_ids = re.findall(r"(?<=/)[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}(?=/)", request.path)
                subject_id = path_ids[0] if path_ids and request.path.startswith("/api/items/") else ""
                candidate = {**submitted, "decision_keys": decision_keys}
                if decision_key == "capture.request":
                    facts = getattr(request, "_decision_code_facts", {})
                    if isinstance(facts, dict) and facts.get("date_source") in {"text", "calendar", "default"} and re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(facts.get("due_on", ""))):
                        candidate["code_facts"] = {"due_on": facts["due_on"], "date_source": facts["date_source"]}
                        if "capture.date" not in decision_keys:
                            decision_keys.append("capture.date")
                        if facts["date_source"] == "text":
                            decision_keys.append("capture.text_date")
                if path_ids:
                    candidate["path_id"] = path_ids[0]
                context = build_decision_context(workspace=workspace, user=user, decision_key=decision_key, explicit=candidate, subject_id=subject_id, lightweight=True)
                record_decision_attempt(context=context, workspace=workspace, user=user, spec=DecisionSpec(key=decision_key), candidate=candidate,
                    gate={"mode": "auto_prefill", "requires_confirm": False}, outcome="explicit_user_choice", user_action="submitted", run_id=run_id, actor="user")
                upsert_decision_signal(workspace=workspace, user=user, decision_key=decision_key, value={"run_id": str(run_id), "fields": candidate}, source="explicit", kind="outcome", status="proposed", scope_key=str(run_id), outcome="accepted")
        except IntegrityError:
            logger.info("product_decision_audit_duplicate")
        except Exception:
            logger.warning("product_decision_audit_failed")
        return response
