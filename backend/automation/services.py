"""Versioned inference, Jev gates and reversible application for task autofill."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import uuid
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .policy import FIELD_RISK, POLICY_VERSION, RISK_HIGH, RISK_LOW, RISK_MEDIUM, gate_choice, gate_noul
from graph.dates import zone_name_for_user

logger = logging.getLogger(__name__)
DECISION_KEY = "personal.autofill"
PROMPT_VERSION = "personal-autofill-v1"
UNDO_WINDOW = timedelta(days=30)

# User-editable WorkItem domain fields, excluding identifiers, ownership and server timestamps.
ITEM_FIELDS = {
    "title", "body", "status", "due_on", "defer_on", "start_on", "end_on", "remind_time",
    "theme", "priority", "okr_status", "urgency", "importance", "estimated_minutes",
    "metric_target", "metric_current", "metric_unit", "user_pin_rank", "recurrence",
    "recurrence_anchor", "is_project", "parent_id", "primary_context_id", "related_context_ids",
    "task_pattern_id",
    "planned_on", "schedule_start_time", "schedule_duration_minutes", "remind_basis",
}
DATE_FIELDS = {"due_on", "defer_on", "start_on", "end_on", "recurrence_anchor", "planned_on"}
NULLABLE_FIELDS = {"due_on", "defer_on", "start_on", "end_on", "remind_time", "estimated_minutes", "metric_target", "metric_current", "urgency", "importance", "user_pin_rank", "parent_id", "primary_context_id", "task_pattern_id", "schedule_start_time", "schedule_duration_minutes"}


def _mode() -> str:
    return getattr(settings, "PERSONAL_AUTOMATION_MODE", "shadow")


def _effective_mode(workspace) -> str:
    from graph.models import Workspace
    order = {Workspace.PERSONAL_AUTOMATION_OFF: 0, Workspace.PERSONAL_AUTOMATION_SHADOW: 1,
             Workspace.PERSONAL_AUTOMATION_ACTIVE: 2}
    global_mode = _mode()
    workspace_mode = getattr(workspace, "personal_automation_mode", Workspace.PERSONAL_AUTOMATION_OFF)
    if global_mode not in order or workspace_mode not in order:
        return Workspace.PERSONAL_AUTOMATION_OFF
    return min((global_mode, workspace_mode), key=order.get)


def _flag(name: str, default=False) -> bool:
    return bool(getattr(settings, name, default))


def _decision_is_calibrated(key: str) -> bool:
    keys = getattr(settings, "PERSONAL_AUTOMATION_CALIBRATED_KEYS", ()) or ()
    return key in keys


def _configured_policy_version() -> str:
    """Return the policy version the running server is prepared to execute."""
    return str(getattr(settings, "PERSONAL_AUTOMATION_POLICY_VERSION", POLICY_VERSION) or "")


def _policy_versions_match(workspace, profile=None, batch=None) -> bool:
    """Require every policy-bearing record to match the server policy exactly."""
    configured = _configured_policy_version()
    if configured != POLICY_VERSION:
        return False
    if getattr(workspace, "personal_automation_policy_version", "") != configured:
        return False
    if profile is not None and getattr(profile, "policy_version", "") != configured:
        return False
    if batch is not None and getattr(batch, "policy_version", "") != configured:
        return False
    return True


def _active_automation_ready(workspace, profile=None, batch=None) -> tuple[bool, str]:
    """Return whether an active workspace may apply an automatic batch."""
    from graph.models import Workspace

    if not _flag("PERSONAL_CONTEXT_AUTOFILL_ENABLED", False):
        return False, "automation_flag_disabled"
    mode = _effective_mode(workspace)
    if mode == Workspace.PERSONAL_AUTOMATION_OFF:
        return False, "automation_disabled"
    if mode == Workspace.PERSONAL_AUTOMATION_SHADOW:
        return False, "shadow_mode"
    if not _policy_versions_match(workspace, profile=profile, batch=batch):
        return False, "policy_version_conflict"
    if not _decision_is_calibrated(DECISION_KEY):
        fields = {
            field
            for operation in (getattr(batch, "operations", None) or [])
            for field in (operation.get("changes") or {})
        }
        if not fields or not all(_decision_is_calibrated(f"{DECISION_KEY}.{field}") for field in fields):
            return False, "shadow_uncalibrated"
    return True, "ready"


def _profile(workspace):
    from personal_context.models import PersonalContext, PersonalProfile

    profile, _created = PersonalProfile.objects.get_or_create(workspace=workspace)
    return profile


def _hash(value) -> str:
    body = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(body.encode()).hexdigest()


def _personal_autofill_idempotency_key(item, event_id) -> str:
    """Build the bounded key required by ProposalJob's 64-character column."""
    return _hash({
        "item": str(item.pk),
        "revision": getattr(item, "revision", 1),
        "event": str(event_id),
    })


def _item_state(item) -> dict:
    from graph.models import WorkItemContext
    from planning.models import TaskSchedule
    schedule = TaskSchedule.objects.filter(work_item=item, workspace=item.workspace).first()
    return {
        "id": str(item.pk),
        "revision": getattr(item, "revision", 1),
        "title": item.title,
        "body": item.body,
        "okr_level": item.okr_level,
        "status": item.status,
        "due_on": item.due_on.isoformat() if item.due_on else None,
        "defer_on": item.defer_on.isoformat() if item.defer_on else None,
        "estimated_minutes": item.estimated_minutes,
        "importance": item.importance,
        "urgency": item.urgency,
        "priority": item.priority,
        "recurrence": item.recurrence,
        "metric_target": item.metric_target,
        "metric_current": item.metric_current,
        "metric_unit": item.metric_unit,
        "parent_id": str(item.parent_id) if item.parent_id else None,
        "primary_context_id": str(item.primary_context_id) if getattr(item, "primary_context_id", None) else None,
        "related_context_ids": sorted(str(value) for value in WorkItemContext.objects.filter(work_item=item, workspace=item.workspace).values_list("context_id", flat=True)),
        "task_pattern_id": str(item.task_pattern_id) if getattr(item, "task_pattern_id", None) else None,
        "planned_on": schedule.planned_on.isoformat() if schedule else None,
        "schedule_start_time": schedule.start_time.isoformat() if schedule and schedule.start_time else None,
        "schedule_duration_minutes": schedule.duration_minutes if schedule else None,
        "remind_basis": schedule.remind_basis if schedule else None,
        "field_provenance": getattr(item, "field_provenance", {}) or {},
    }


def _context_state(workspace, item, *, shortlist_limit=None) -> tuple[list[dict], list[dict]]:
    from personal_context.models import PersonalContext, TaskPattern

    context_query = PersonalContext.objects.filter(
        workspace=workspace, status=PersonalContext.STATUS_ACTIVE,
        scope_mode=PersonalContext.SCOPE_MANAGED,
    ).order_by("created_at", "id")
    limit = getattr(settings, "PERSONAL_AUTOMATION_SHORTLIST_LIMIT", 12) if shortlist_limit is None else shortlist_limit
    contexts = list(context_query[:limit] if limit else context_query)
    result = [{
        "id": str(row.pk), "label": row.label, "kind": row.kind, "definition": row.definition,
        "included_examples": row.included_examples, "excluded_examples": row.excluded_examples,
        "revision": row.revision,
    } for row in contexts]
    pattern_query = TaskPattern.objects.filter(
        workspace=workspace, status=TaskPattern.STATUS_CONFIRMED,
        context__workspace=workspace,
        context__status=PersonalContext.STATUS_ACTIVE,
        context__scope_mode=PersonalContext.SCOPE_MANAGED,
    ).select_related("context").order_by("created_at", "id")
    patterns = list(pattern_query[:20] if limit else pattern_query)
    return result, [{
        "id": str(row.pk), "title": row.title, "definition": row.definition,
        "positive_examples": row.positive_examples, "negative_examples": row.negative_examples,
        "defaults": row.defaults,
        "context_id": str(row.context_id) if row.context_id else None,
        "revision": row.revision,
    } for row in patterns]


def _payload_schema() -> dict:
    return {
        "type": "object", "additionalProperties": False,
        "required": ["changes", "evidence_by_field", "reason_codes", "question"],
        "properties": {
            # Responses strict schemas do not permit dynamic object keys or
            # ``additionalProperties: true``.  Use bounded arrays and convert
            # them back to maps in ``_normalize_candidate``.
            "changes": {"type": "array", "maxItems": len(FIELD_RISK), "items": {
                "type": "object", "additionalProperties": False,
                "required": ["field", "value_json"],
                "properties": {
                    "field": {"type": "string", "enum": sorted(FIELD_RISK)},
                    "value_json": {"type": "string", "maxLength": 4000},
                },
            }},
            "evidence_by_field": {"type": "array", "maxItems": len(FIELD_RISK), "items": {
                "type": "object", "additionalProperties": False,
                "required": ["field", "refs"],
                "properties": {
                    "field": {"type": "string", "enum": sorted(FIELD_RISK)},
                    "refs": {"type": "array", "maxItems": 8, "items": {"type": "string", "maxLength": 180}},
                },
            }},
            "reason_codes": {"type": "array", "items": {"type": "string"}, "maxItems": 12},
            "question": {
                "type": ["object", "null"], "additionalProperties": False,
                "required": ["text", "options", "field"],
                "properties": {
                    "text": {"type": "string", "maxLength": 240},
                    "field": {"type": "string"},
                    "options": {"type": "array", "maxItems": 5, "items": {
                        "type": "object", "additionalProperties": False,
                        "required": ["key", "label", "value_json"],
                        "properties": {"key": {"type": "string", "maxLength": 40}, "label": {"type": "string", "maxLength": 60}, "value_json": {"type": "string", "maxLength": 4000}},
                    }},
                },
            },
        },
    }


def _candidate_evidence_refs(item, contexts, patterns, profile=None) -> set[str]:
    """Return source identifiers the model actually received in its state."""
    refs = {f"item:{item.pk}:r{getattr(item, 'revision', 1)}"}
    refs.update(f"context:{row['id']}:r{row['revision']}" for row in contexts)
    refs.update(f"pattern:{row['id']}:r{row['revision']}" for row in patterns)
    if profile is not None:
        refs.add(f"profile:r{getattr(profile, 'revision', 1)}")
    return refs


def _normalize_candidate(raw: dict, item, contexts: list[dict], patterns: list[dict], profile=None) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("candidate_object_required")
    raw_changes = raw.get("changes")
    raw_evidence = raw.get("evidence_by_field")
    if isinstance(raw_changes, list):
        changes = {}
        try:
            for row in raw_changes:
                if not isinstance(row, dict) or not isinstance(row.get("field"), str) or not isinstance(row.get("value_json"), str):
                    raise ValueError("candidate_contract_invalid")
                field = row["field"]
                if field in changes:
                    raise ValueError("candidate_contract_invalid")
                changes[field] = json.loads(row["value_json"])
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ValueError("candidate_contract_invalid") from exc
    else:
        changes = raw_changes
    if isinstance(raw_evidence, list):
        evidence = {}
        for row in raw_evidence:
            if not isinstance(row, dict) or not isinstance(row.get("field"), str) or not isinstance(row.get("refs"), list):
                raise ValueError("candidate_contract_invalid")
            field = row["field"]
            if field in evidence:
                raise ValueError("candidate_contract_invalid")
            evidence[field] = row["refs"]
    else:
        evidence = raw_evidence
    if not isinstance(changes, dict) or not isinstance(evidence, dict):
        raise ValueError("candidate_contract_invalid")
    if set(changes) - ITEM_FIELDS:
        raise ValueError("candidate_field_not_allowed")
    if set(changes) - set(FIELD_RISK):
        raise ValueError("candidate_field_not_automatable")
    allowed_context_ids = {row["id"] for row in contexts}
    allowed_pattern_ids = {row["id"] for row in patterns}
    clean = {}
    for field, value in changes.items():
        if field in {"primary_context_id", "related_context_ids"}:
            values = value if isinstance(value, list) and field == "related_context_ids" else [value]
            if any(str(identifier) not in allowed_context_ids for identifier in values if identifier is not None):
                raise ValueError("candidate_context_id_invalid")
            if field == "related_context_ids":
                value = list(dict.fromkeys(str(identifier) for identifier in values if identifier is not None))
            else:
                value = str(value) if value is not None else None
        elif field == "task_pattern_id":
            if value is not None and str(value) not in allowed_pattern_ids:
                raise ValueError("candidate_pattern_id_invalid")
            value = str(value) if value is not None else None
        elif field in {"schedule_start_time"} and value is not None:
            from datetime import time
            value = time.fromisoformat(str(value)).isoformat()
        elif field == "schedule_duration_minutes" and value is not None:
            if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 1440:
                raise ValueError("candidate_duration_invalid")
        elif field == "remind_basis" and value is not None and value not in {"planned", "deadline"}:
            raise ValueError("candidate_remind_basis_invalid")
        elif field == "parent_id":
            # The candidate may only select a concrete existing ID already present in item state.
            raise ValueError("autofill_parent_not_supported")
        elif field in DATE_FIELDS and value is not None:
            from datetime import date
            value = date.fromisoformat(str(value)).isoformat()
        elif field == "status" and value not in {"not_started", "in_progress", "done", "dropped"}:
            raise ValueError("candidate_status_invalid")
        elif field == "recurrence" and value not in {"none", "daily", "weekly"}:
            raise ValueError("candidate_recurrence_invalid")
        if value is None and field not in NULLABLE_FIELDS:
            raise ValueError("candidate_null_not_allowed")
        if field in {"importance", "urgency"} and value not in (None, 1, 2, 3):
            raise ValueError("candidate_scale_invalid")
        if field == "estimated_minutes" and value is not None and (not isinstance(value, int) or not 1 <= value <= 1440):
            raise ValueError("candidate_duration_invalid")
        if field in {"metric_current", "metric_target"} and value is not None:
            import math
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
                raise ValueError("candidate_metric_invalid")
        if field == "status" and value == "done":
            item_text = f"{item.title} {item.body}".casefold()
            source_refs = evidence.get(field)
            explicit_completion = re.search(r"\b(done|completed|finished)\b|انجام\s*دادم|تموم\s*کردم|تمام\s*کردم|فرستادم|ارسال\s*کردم", item_text)
            if not explicit_completion or not isinstance(source_refs, list) or not source_refs or not any(str(ref).casefold() in item_text for ref in source_refs):
                # A deadline, stale row or model explanation cannot prove completion.
                raise ValueError("completion_requires_item_evidence")
        clean[field] = value
    if set(evidence) - set(changes):
        raise ValueError("orphan_evidence")
    allowed_evidence = _candidate_evidence_refs(item, contexts, patterns, profile)
    for field in changes:
        refs = evidence.get(field)
        if not isinstance(refs, list) or not refs or any(not isinstance(ref, str) or not ref.strip() for ref in refs):
            raise ValueError("field_evidence_required")
        if any(ref not in allowed_evidence for ref in refs):
            raise ValueError("evidence_reference_invalid")
    schedule_fields = {"planned_on", "schedule_start_time", "schedule_duration_minutes", "remind_basis"}
    if set(clean) & schedule_fields:
        from planning.models import TaskSchedule
        existing_schedule = TaskSchedule.objects.filter(work_item=item, workspace=item.workspace).exists()
        if ("planned_on" not in clean and not existing_schedule) or (clean.get("schedule_start_time") and not clean.get("schedule_duration_minutes") and not existing_schedule):
            raise ValueError("schedule_group_incomplete")
    question = raw.get("question")
    if question is not None:
        if not isinstance(question, dict) or question.get("field") not in {"primary_context_id", "due_on", "planned_on", "schedule_start_time", "schedule_duration_minutes", "estimated_minutes", "importance", "urgency"}:
            raise ValueError("question_contract_invalid")
        options = question.get("options")
        if not isinstance(options, list) or not 2 <= len(options) <= 5:
            raise ValueError("question_options_invalid")
        for option in options:
            if isinstance(option, dict) and "value_json" in option and "value" not in option:
                if not isinstance(option["value_json"], str):
                    raise ValueError("question_options_invalid")
                try:
                    option["value"] = json.loads(option.pop("value_json"))
                except (TypeError, ValueError, json.JSONDecodeError) as exc:
                    raise ValueError("question_options_invalid") from exc
        keys = [option.get("key") for option in options if isinstance(option, dict)]
        if len(keys) != len(options) or len(set(keys)) != len(keys):
            raise ValueError("question_options_invalid")
        if not any(option.get("key") == "unknown" for option in options):
            options.append({"key": "unknown", "label": "فعلاً مشخص نکن", "value": None})
        if len(options) > 5:
            raise ValueError("question_options_invalid")
    return {"changes": clean, "evidence_by_field": evidence, "reason_codes": [str(v)[:60] for v in raw.get("reason_codes", [])], "question": question}


def _current_field(item, field):
    if field in {"planned_on", "schedule_start_time", "schedule_duration_minutes", "remind_basis"}:
        from planning.models import TaskSchedule
        schedule = TaskSchedule.objects.filter(work_item=item, workspace=item.workspace).first()
        if not schedule:
            return None
        value = {"planned_on": schedule.planned_on, "schedule_start_time": schedule.start_time,
                 "schedule_duration_minutes": schedule.duration_minutes, "remind_basis": schedule.remind_basis}[field]
        return value.isoformat() if hasattr(value, "isoformat") else value
    if field == "primary_context_id":
        return str(item.primary_context_id) if item.primary_context_id else None
    if field == "related_context_ids":
        from graph.models import WorkItemContext
        return sorted(str(value) for value in WorkItemContext.objects.filter(work_item=item, workspace=item.workspace).values_list("context_id", flat=True))
    if field == "task_pattern_id":
        return str(item.task_pattern_id) if item.task_pattern_id else None
    value = getattr(item, field)
    return value.isoformat() if hasattr(value, "isoformat") else value


def _filter_manual_overwrites(item, candidate: dict) -> dict:
    provenance = getattr(item, "field_provenance", {}) or {}
    default_values = {"status": "not_started", "recurrence": "none", "is_project": False}
    changes = {}
    for field, new_value in candidate["changes"].items():
        current = _current_field(item, field)
        empty = current in (None, "", [], {})
        origin = (provenance.get(field) or {}).get("source") if isinstance(provenance.get(field), dict) else provenance.get(field)
        if origin == "user":
            continue
        if not empty and current != new_value and not (origin == "automation" or current == default_values.get(field)):
            continue
        if current == new_value:
            continue
        changes[field] = new_value
    return {**candidate, "changes": changes}


def _make_state(item, contexts, patterns, profile):
    return {
        "current_item": _item_state(item),
        "confirmed_contexts": contexts,
        "confirmed_task_patterns": patterns,
        "profile_revision": profile.revision,
        "allowed_evidence_refs": sorted(_candidate_evidence_refs(item, contexts, patterns, profile)),
        "timezone": zone_name_for_user(item.workspace.owner),
        "rules": {
            "source_scope": "Current captured item plus confirmed context and confirmed task patterns only.",
            "none_is_valid": True,
            "planned_date_is_not_deadline": True,
            "deadline_passage_is_not_completion_evidence": True,
        },
    }


def _score_candidate(state, candidate, contexts):
    from .jev import judge_candidate

    # Judge context fit separately from all field evidence. Noul has no separate confidence.
    answers, jev_model = judge_candidate(state=state, candidate=candidate, contexts=contexts)
    risk_by_field = {field: FIELD_RISK[field] for field in candidate["changes"]}
    if "primary_context_id" in candidate["changes"]:
        expected_value = candidate["changes"]["primary_context_id"]
        expected = str(expected_value) if expected_value is not None else "none"
        context_answer = answers.get("primary_context", {})
        result = gate_choice(context_answer, risk=RISK_LOW)
        if context_answer.get("choice") != expected:
            result = type(result)(False, "candidate_choice_conflict")
        if not result.accepted:
            risk_by_field["primary_context_id"] = RISK_HIGH
    if "related_context_ids" in candidate["changes"]:
        selected = set(candidate["changes"]["related_context_ids"])
        missing_related = [identifier for identifier in selected if not gate_noul(answers.get(f"related_context_{identifier}_fits", {}), risk=RISK_LOW, expected=True).accepted]
        if missing_related:
            risk_by_field["related_context_ids"] = RISK_HIGH
    gates = {}
    for field in candidate["changes"]:
        risk = risk_by_field[field]
        supported_key = f"field_{field}_supported"
        conflict_key = f"field_{field}_conflicts"
        supported = gate_noul(answers.get(supported_key, {}), risk=risk, expected=True)
        conflict = gate_noul(answers.get(conflict_key, {}), risk=risk, expected=False)
        if field == "related_context_ids" and "related_context_ids" in candidate["changes"]:
            selected = set(candidate["changes"][field])
            related_ok = all(gate_noul(answers.get(f"related_context_{identifier}_fits", {}), risk=risk, expected=True).accepted for identifier in selected)
            if not related_ok:
                supported = type(supported)(False, "related_context_not_supported")
        gates[field] = {
            "accepted": supported.accepted and conflict.accepted,
            "reason": supported.reason if not supported.accepted else conflict.reason,
            "risk": risk,
        }
    return answers, gates, jev_model


def _public_reason(operation: dict) -> str:
    fields = set((operation.get("changes") or {}).keys())
    if "primary_context_id" in fields or "related_context_ids" in fields:
        return "به زمینه‌های تأییدشدهٔ شما مربوط است."
    if "status" in fields:
        return "از متن صریح همین کار استخراج شد."
    return "از متن همین کار و ترجیحات تأییدشده پیشنهاد شد."


def _build_operations(item, candidate, gates, contexts):
    context_map = {row["id"]: row for row in contexts}
    accepted = {}
    before = {}
    labels = []
    waiting = {}
    evidence = candidate["evidence_by_field"]
    for field, value in candidate["changes"].items():
        question = candidate.get("question")
        if question and question.get("field") == field:
            waiting[field] = value
            continue
        gate = gates.get(field, {"accepted": False, "reason": "missing_judgment", "risk": RISK_HIGH})
        if not gate["accepted"]:
            waiting[field] = value
            continue
        before[field] = _current_field(item, field)
        if field == "primary_context_id" and value is not None:
            label = context_map.get(value, {}).get("label", "زمینهٔ شما")
        elif field == "related_context_ids":
            label = "زمینه‌های مرتبط"
        elif field in {"planned_on", "schedule_start_time", "schedule_duration_minutes", "remind_basis"}:
            label = "روز انجام"
        else:
            label = field
        accepted[field] = value
        labels.append(label)
    operations = []
    if accepted:
        operations.append({
            "operation_id": str(uuid.uuid4()), "target_id": str(item.pk), "target_revision": getattr(item, "revision", 1),
            "changes": accepted, "before": before,
            "evidence_refs": {field: evidence[field] for field in accepted},
            "risk_class": max((gates[field]["risk"] for field in accepted), key={RISK_LOW: 0, RISK_MEDIUM: 1, RISK_HIGH: 2}.get),
            "reason": "تغییرها بر اساس شواهد ثبت‌شده پیشنهاد شدند.", "label": "، ".join(dict.fromkeys(labels)),
        })
    return operations, waiting


def _record_attempt(*, item, profile, state, candidate, answers, gates, attempt, llm_model, jev_model, error_code=""):
    from semantic_judgments.models import DecisionAttempt
    from semantic_judgments.registry import digest

    gate = {"mode": "auto_eligible" if gates and all(v["accepted"] for v in gates.values()) else "ask_user", "field_gates": gates, "reason": error_code}
    return DecisionAttempt.objects.create(
        workspace=item.workspace, requested_by=item.workspace.owner, decision_key=DECISION_KEY,
        run_id=uuid.UUID(state["run_id"]), actor="llm", subject_type="work_item", subject_id=item.pk,
        attempt=attempt, status=DecisionAttempt.STATUS_ACCEPTED if gates and all(v["accepted"] for v in gates.values()) else DecisionAttempt.STATUS_HOLD,
        context_version="personal-autofill-context-v1", context_hash=digest({k: v for k, v in state.items() if k != "run_id"}),
        policy_version=profile.policy_version or POLICY_VERSION,
        state_snapshot={"item_id": str(item.pk), "item_revision": getattr(item, "revision", 1), "profile_revision": profile.revision},
        candidate=candidate, answers=answers, questions={}, gate=gate, outcome="candidate_evaluated",
        llm_model=llm_model, jev_model=jev_model, error_code=error_code,
    )


def _new_question(workspace, item, question, candidate, profile, source_revisions):
    from .models import AutomationQuestion

    options = question["options"]
    payload = {
        "field": question["field"], "candidate": candidate,
        "source_revisions": source_revisions, "profile_revision": profile.revision,
        "reason": "ambiguous_candidate",
    }
    row, created = AutomationQuestion.objects.get_or_create(
        workspace=workspace, work_item=item, status=AutomationQuestion.STATUS_PENDING,
        defaults={"text": question["text"], "options": options, "payload": payload,
                  "revision": 1, "expires_at": timezone.now() + timedelta(days=7)},
    )
    return row


def _save_batch(*, workspace, profile, item, operations, source_revisions, candidate, run_id, status):
    from .models import AutomationBatch

    key = f"{item.pk}:{getattr(item, 'revision', 1)}:{profile.revision}:{POLICY_VERSION}"
    return AutomationBatch.objects.create(
        workspace=workspace, decision_run_id=run_id, policy_version=POLICY_VERSION,
        prompt_versions={"autofill": PROMPT_VERSION}, model_versions={"llm": candidate.get("_actual_model", ""), "jev": candidate.get("_jev_model", "")},
        status=status, operations=operations, source_revisions=source_revisions,
        before_snapshot={"item": _item_state(item)}, after_snapshot={},
        evidence_refs=candidate.get("evidence_by_field", {}), idempotency_key=key,
    )


def create_autofill_job(*, workspace, user, item, event_id="capture"):
    """Create identifier-only outbox job. Capture itself remains successful if automation is off."""
    from jobs.models import OutboxEvent, ProposalJob

    mode = _effective_mode(workspace)
    if not _flag("PERSONAL_CONTEXT_AUTOFILL_ENABLED", False) or mode == "off":
        return None
    from graph.models import WorkItem
    item = WorkItem.objects.filter(pk=item.pk, workspace=workspace).first()
    if item is None:
        return None
    profile = _profile(workspace)
    key = _personal_autofill_idempotency_key(item, event_id)
    with transaction.atomic():
        existing = ProposalJob.objects.filter(workspace=workspace, kind=ProposalJob.KIND_PERSONAL_AUTOFILL, idempotency_key=key).first()
        if existing:
            return existing
        now = timezone.now()
        job = ProposalJob.objects.create(
            workspace=workspace, requested_by=user, kind=ProposalJob.KIND_PERSONAL_AUTOFILL,
            child_id=item.pk, idempotency_key=key, request_hash=_hash({"item": str(item.pk), "revision": getattr(item, "revision", 1)}),
            source_revisions={"item": str(getattr(item, "revision", 1)), "profile": str(profile.revision)},
            input_data={"item_id": str(item.pk), "event_id": str(event_id)[:80]},
            available_at=now, max_attempts=1, prompt_version=PROMPT_VERSION,
        )
        OutboxEvent.objects.get_or_create(
            workspace=workspace, event_type="proposal_requested", aggregate_id=job.pk,
            defaults={"payload": {"job_id": str(job.pk), "workspace_id": str(workspace.pk), "requested_by_id": user.pk}, "available_at": now},
        )
    return job


def process_autofill_job(job) -> dict:
    """Produce a versioned, gated batch. In shadow it records a batch but does not write."""
    from graph.models import WorkItem
    from personal_context.models import PersonalContext, PersonalProfile
    from .models import AutomationBatch

    workspace = job.workspace
    item_id = (job.input_data or {}).get("item_id") or job.child_id
    item = WorkItem.objects.select_related("parent").filter(pk=item_id, workspace=workspace).first()
    if item is None:
        return {"status": "failed", "reason": "item_unavailable"}
    profile = _profile(workspace)
    if job.source_revisions.get("item") != str(getattr(item, "revision", 1)) or job.source_revisions.get("profile") != str(profile.revision):
        return {"status": "stale", "reason": "source_revision_changed"}
    mode = _effective_mode(workspace)
    if mode not in {"shadow", "active"} or not _policy_versions_match(workspace, profile=profile):
        return {"status": "skipped", "reason": "automation_disabled"}
    contexts, patterns = _context_state(workspace, item)
    state = _make_state(item, contexts, patterns, profile)
    state["run_id"] = str(uuid.uuid4())
    from ai.personal_provider import complete_personal_json
    from ai.runtime import check_provider_guard
    from ai.router import choose_model

    feedback = []
    last_candidate, last_answers, last_gates, last_model, last_jev = {}, {}, {}, "", ""
    error = ""
    source_revisions = {"item": str(getattr(item, "revision", 1)), "profile": str(profile.revision), **{f"context:{r['id']}": str(r["revision"]) for r in contexts}, **{f"pattern:{r['id']}": str(r["revision"]) for r in patterns}}
    for attempt in (1, 2):
        choice = choose_model("easy", attempt=attempt)
        effort = "low" if attempt == 1 else "high"
        prompt_payload = {"state": state, "feedback": feedback, "max_questions": 10,
                          "rules": ["Only propose fields supported by evidence_refs from this item or confirmed profile.",
                                    "Do not invent a context; choose only a supplied context id.",
                                    "Do not change a field with a current user value.",
                                    "Do not propose completion from dates, plans or overdue state.",
                                    "A date stated as a work day is not necessarily a due date.",
                                    "Return one optional concise user question only when ambiguity materially changes the action."]}
        try:
            check_provider_guard()
            provider_result = complete_personal_json(
                model=choice.model, effort=effort,
                instructions="Classify the saved task using only supplied state. Return JSON matching schema. Values must be literal supported values; evidence_by_field must contain only the structured source refs present in state (item:<id>:r<revision>, context:<id>:r<revision>, pattern:<id>:r<revision>, or profile:r<revision>).",
                payload=prompt_payload, schema=_payload_schema(), max_output_tokens=6000,
            )
            actual_model = str(getattr(provider_result, "model", "") or choice.model)
            candidate = _normalize_candidate(provider_result.json, item, contexts, patterns, profile)
            candidate = _filter_manual_overwrites(item, candidate)
            answers, gates, jev_model = _score_candidate(state, candidate, contexts)
            # `none` only means no match in the shortlist. Re-run the bounded
            # Jev set against the full confirmed catalog before preserving a
            # no-match result or creating an ambiguity question.
            if (
                candidate.get("changes", {}).get("primary_context_id") is None
                and len(contexts) < PersonalContext.objects.filter(
                    workspace=workspace, status=PersonalContext.STATUS_ACTIVE,
                    scope_mode=PersonalContext.SCOPE_MANAGED,
                ).count()
            ):
                broad_contexts, broad_patterns = _context_state(workspace, item, shortlist_limit=0)
                if len(broad_contexts) > len(contexts):
                    contexts, patterns = broad_contexts, broad_patterns
                    state = _make_state(item, contexts, patterns, profile)
                    state["run_id"] = str(uuid.uuid4())
                    source_revisions = {
                        "item": str(getattr(item, "revision", 1)),
                        "profile": str(profile.revision),
                        **{f"context:{r['id']}": str(r["revision"]) for r in contexts},
                        **{f"pattern:{r['id']}": str(r["revision"]) for r in patterns},
                    }
                    answers, gates, jev_model = _score_candidate(state, candidate, contexts)
            _record_attempt(item=item, profile=profile, state=state, candidate=candidate, answers=answers, gates=gates,
                            attempt=attempt, llm_model=actual_model, jev_model=jev_model)
            last_candidate, last_answers, last_gates, last_model, last_jev = candidate, answers, gates, actual_model, jev_model
            failed = [key for key, gate in gates.items() if not gate["accepted"]]
            if not failed:
                break
            feedback = [{"field": key, "reason": gates[key]["reason"]} for key in failed]
            error = "jev_gate_failed"
        except Exception as exc:
            error = str(exc)[:64] if isinstance(exc, (ValueError, RuntimeError)) else "provider_error"
            logger.info("personal_autofill_failed", extra={"job_id": str(job.pk), "error_code": error})
            if attempt == 1 and error not in {"provider_error", "provider_delivery_unknown", "decision_usage_limit"}:
                feedback = [{"reason": error}]
                continue
            break

    if not last_candidate:
        return {"status": "failed", "reason": error or "no_candidate"}
    operations, waiting = _build_operations(item, last_candidate, last_gates, contexts)
    run_id = uuid.UUID(state["run_id"])
    # Shadow is useful only if it records the same gate result without affecting user data.
    status = AutomationBatch.STATUS_PROPOSED if mode == "shadow" else AutomationBatch.STATUS_READY
    batch = None
    if operations:
        batch = _save_batch(workspace=workspace, profile=profile, item=item, operations=operations,
                            source_revisions=source_revisions, candidate={**last_candidate, "_actual_model": last_model, "_jev_model": last_jev}, run_id=run_id, status=status)
        if mode == "active":
            apply_batch(batch, require_calibrated=True)
    question = last_candidate.get("question")
    if question and (mode == "active" or _flag("PERSONAL_AUTOMATION_SHOW_SHADOW_QUESTIONS", False)):
        _new_question(workspace, item, question, last_candidate, profile, source_revisions)
    if not operations and not waiting and not last_candidate.get("changes"):
        return {"status": "no_match", "batch_id": None, "question_created": False,
                "unresolved_fields": [], "reason": error or "no_match"}
    return {"status": "shadow_recorded" if mode == "shadow" else "processed",
            "batch_id": str(batch.pk) if batch else None, "question_created": bool(question),
            "unresolved_fields": sorted(waiting.keys()), "reason": error}


def _validate_operation(item, operation, workspace):
    from graph.models import WorkItem
    from graph.serializers import WorkItemSerializer
    from graph.hierarchy import can_attach
    from personal_context.models import PersonalContext, TaskPattern

    changes = operation.get("changes")
    if not isinstance(changes, dict) or not changes or set(changes) - ITEM_FIELDS:
        raise ValueError("invalid_operation_fields")
    if set(changes) - set(FIELD_RISK):
        raise ValueError("field_not_automatable")
    if operation.get("target_id") != str(item.pk) or operation.get("target_revision") != getattr(item, "revision", 1):
        raise ValueError("target_revision_conflict")
    if "parent_id" in changes:
        parent_id = changes["parent_id"]
        if parent_id is None:
            parent = None
        else:
            parent = WorkItem.objects.filter(pk=parent_id, workspace=workspace).first()
            if parent is None or item.would_cycle(parent) or not can_attach(item.okr_level, parent.okr_level):
                raise ValueError("parent_invalid")
    if "primary_context_id" in changes and changes["primary_context_id"] is not None:
        if not PersonalContext.objects.filter(pk=changes["primary_context_id"], workspace=workspace, status=PersonalContext.STATUS_ACTIVE, scope_mode=PersonalContext.SCOPE_MANAGED).exists():
            raise ValueError("context_invalid")
    if "related_context_ids" in changes:
        ids = set(changes["related_context_ids"])
        if ids and PersonalContext.objects.filter(pk__in=ids, workspace=workspace, status=PersonalContext.STATUS_ACTIVE, scope_mode=PersonalContext.SCOPE_MANAGED).count() != len(ids):
            raise ValueError("context_invalid")
        primary = str(changes.get("primary_context_id") or item.primary_context_id or "")
        if primary in ids:
            raise ValueError("duplicate_primary_context")
    if "task_pattern_id" in changes and changes["task_pattern_id"] is not None:
        if not TaskPattern.objects.filter(
            pk=changes["task_pattern_id"],
            workspace=workspace,
            status=TaskPattern.STATUS_CONFIRMED,
            context__workspace=workspace,
            context__status=PersonalContext.STATUS_ACTIVE,
            context__scope_mode=PersonalContext.SCOPE_MANAGED,
        ).exists():
            raise ValueError("task_pattern_invalid")
    # Reuse the domain serializer for its existing field and hierarchy validators.
    serializer_values = {key: value for key, value in changes.items() if key not in {"primary_context_id", "related_context_ids", "task_pattern_id"}}
    serializer = WorkItemSerializer(
        instance=item,
        data=serializer_values,
        partial=True,
        context={"workspace": workspace, "automation_actor": True, "schedule_source": "automation"},
    )
    if not serializer.is_valid():
        raise ValueError("work_item_validation_failed")
    if "status" in changes and changes["status"] == WorkItem.STATUS_DONE:
        evidence = operation.get("evidence_refs", {}).get("status") or []
        if not evidence:
            raise ValueError("completion_requires_evidence")
    return serializer


def _assert_batch_current(batch, item, profile):
    if not _policy_versions_match(batch.workspace, profile=profile, batch=batch):
        raise ValueError("policy_version_conflict")
    revisions = batch.source_revisions or {}
    if revisions.get("item") != str(getattr(item, "revision", 1)):
        raise ValueError("item_revision_conflict")
    if revisions.get("profile") != str(profile.revision):
        raise ValueError("profile_revision_conflict")
    from personal_context.models import PersonalContext, TaskPattern
    for key, expected in revisions.items():
        if key.startswith("context:"):
            if not PersonalContext.objects.filter(pk=key.split(":", 1)[1], workspace=batch.workspace, revision=int(expected), status=PersonalContext.STATUS_ACTIVE).exists():
                raise ValueError("context_revision_conflict")
        elif key.startswith("pattern:"):
            if not TaskPattern.objects.filter(pk=key.split(":", 1)[1], workspace=batch.workspace, revision=int(expected), status=TaskPattern.STATUS_CONFIRMED).exists():
                raise ValueError("pattern_revision_conflict")


@transaction.atomic
def apply_batch(batch, *, require_calibrated=False, job_id=None) -> dict:
    """Apply a previously gated batch under a fresh flag/revision and domain validation."""
    from graph.models import Workspace, WorkItem
    from personal_context.models import PersonalProfile
    from .models import AutomationBatch

    if job_id is not None:
        from jobs.services import assert_current_claim
        assert_current_claim(job_id)
    Workspace.objects.select_for_update().get(pk=batch.workspace_id)
    locked = AutomationBatch.objects.select_for_update().get(pk=batch.pk, workspace=batch.workspace)
    if locked.status == AutomationBatch.STATUS_APPLIED:
        return {"status": "applied", "batch_id": str(locked.pk), "replayed": True}
    if locked.status not in {AutomationBatch.STATUS_READY, AutomationBatch.STATUS_PROPOSED}:
        raise ValueError("batch_not_applicable")
    profile = PersonalProfile.objects.select_for_update().get(workspace=locked.workspace)
    ready, reason = _active_automation_ready(locked.workspace, profile=profile, batch=locked)
    if not ready:
        # Shadow mode preserves the proposal for observation. Off/disabled and
        # version mismatches make it stale so it cannot be applied later by
        # accident. Calibration is retryable and remains a proposal.
        if reason in {"shadow_mode", "shadow_uncalibrated"}:
            locked.status = AutomationBatch.STATUS_PROPOSED
            locked.save(update_fields=["status"])
            return {"status": "shadow_blocked" if reason == "shadow_mode" else reason, "batch_id": str(locked.pk)}
        locked.status = AutomationBatch.STATUS_STALE
        locked.save(update_fields=["status"])
        return {"status": "stale", "reason": reason}
    item_ids = {operation.get("target_id") for operation in locked.operations}
    if len(item_ids) != 1:
        raise ValueError("batch_must_target_one_item")
    item = WorkItem.objects.select_for_update().filter(pk=next(iter(item_ids)), workspace=locked.workspace).first()
    if item is None:
        locked.status = AutomationBatch.STATUS_STALE
        locked.save(update_fields=["status"])
        return {"status": "stale", "reason": "item_unavailable"}
    _assert_batch_current(locked, item, profile)
    before = {"item": _item_state(item), "revision": getattr(item, "revision", 1)}
    from graph.serializers import WorkItemSerializer

    spawn_ids = []
    for operation in locked.operations:
        serializer = _validate_operation(item, operation, locked.workspace)
        changes = operation["changes"]
        domain = {key: value for key, value in changes.items() if key not in {"primary_context_id", "related_context_ids", "task_pattern_id"}}
        if domain:
            serializer = WorkItemSerializer(instance=item, data=domain, partial=True, context={"workspace": locked.workspace, "automation_actor": True, "schedule_source": "automation"})
            serializer.is_valid(raise_exception=True)
            updated = serializer.save()
            if getattr(updated, "_spawned_id", None):
                spawn_ids.append(str(updated._spawned_id))
        if "primary_context_id" in changes:
            item.primary_context_id = changes["primary_context_id"]
        if "task_pattern_id" in changes:
            item.task_pattern_id = changes["task_pattern_id"]
        if "primary_context_id" in changes or "task_pattern_id" in changes:
            item.save(update_fields=["primary_context", "task_pattern", "updated_at"])
        if "related_context_ids" in changes:
            item.related_contexts.set(changes["related_context_ids"], through_defaults={"workspace": locked.workspace})
        provenance = dict(getattr(item, "field_provenance", {}) or {})
        for field in changes:
            provenance[field] = {"source": "automation", "batch_id": str(locked.pk), "at": timezone.now().isoformat()}
        item.field_provenance = provenance
        item.save(update_fields=["field_provenance", "updated_at"])
    item.refresh_from_db()
    after = {"item": _item_state(item), "revision": getattr(item, "revision", 1), "spawned_ids": spawn_ids}
    locked.before_snapshot = before
    locked.after_snapshot = after
    locked.status = AutomationBatch.STATUS_APPLIED
    locked.revision += 1
    locked.applied_at = timezone.now()
    locked.undo_expires_at = timezone.now() + UNDO_WINDOW
    locked.save(update_fields=["before_snapshot", "after_snapshot", "status", "revision", "applied_at", "undo_expires_at"])
    return {"status": "applied", "batch_id": str(locked.pk), "spawned_ids": spawn_ids}


def _restore_snapshot(item, snapshot):
    from graph.serializers import WorkItemSerializer
    values = dict(snapshot or {})
    values.pop("id", None)
    values.pop("revision", None)
    values.pop("spawned_ids", None)
    serializer = WorkItemSerializer(instance=item, data=values, partial=True, context={"workspace": item.workspace, "automation_actor": True, "schedule_source": "automation"})
    serializer.is_valid(raise_exception=True)
    serializer.save()


@transaction.atomic
def undo_batch(batch, *, expected_revision=None) -> dict:
    from graph.models import Workspace, WorkItem
    from personal_context.models import PersonalContext
    from .models import AutomationBatch

    Workspace.objects.select_for_update().get(pk=batch.workspace_id)
    locked = AutomationBatch.objects.select_for_update().get(pk=batch.pk, workspace=batch.workspace)
    if locked.status == AutomationBatch.STATUS_UNDONE:
        return {"status": "undone", "batch_id": str(locked.pk), "replayed": True}
    if locked.status != AutomationBatch.STATUS_APPLIED or not locked.undo_expires_at or locked.undo_expires_at <= timezone.now():
        raise ValueError("undo_unavailable")
    item = WorkItem.objects.select_for_update().filter(pk=locked.after_snapshot.get("item", {}).get("id"), workspace=locked.workspace).first()
    if item is None:
        raise ValueError("undo_item_unavailable")
    if expected_revision is not None and locked.revision != expected_revision:
        locked.status = AutomationBatch.STATUS_UNDO_CONFLICT
        locked.save(update_fields=["status"])
        return {"status": "undo_conflict", "reason": "item_revision_conflict"}
    after = locked.after_snapshot.get("item", {})
    current = _item_state(item)
    # Refuse to overwrite any subsequent edit to fields this batch changed.
    fields = {key for operation in locked.operations for key in operation.get("changes", {})}
    field_map = {"primary_context_id": "primary_context_id", "related_context_ids": "related_context_ids", "task_pattern_id": "task_pattern_id"}
    for field in fields:
        if field in field_map:
            continue
        if current.get(field) != after.get(field):
            locked.status = AutomationBatch.STATUS_UNDO_CONFLICT
            locked.save(update_fields=["status"])
            return {"status": "undo_conflict", "reason": "field_changed_after_apply", "field": field}
    if "primary_context_id" in fields:
        before_id = locked.before_snapshot.get("item", {}).get("primary_context_id")
        item.primary_context_id = PersonalContext.objects.filter(pk=before_id, workspace=locked.workspace).first() if before_id else None
    if "task_pattern_id" in fields:
        from personal_context.models import TaskPattern
        before_id = locked.before_snapshot.get("item", {}).get("task_pattern_id")
        item.task_pattern_id = TaskPattern.objects.filter(pk=before_id, workspace=locked.workspace).first() if before_id else None
    if "primary_context_id" in fields or "task_pattern_id" in fields:
        item.save(update_fields=["primary_context", "task_pattern", "updated_at"])
    scalar_before = locked.before_snapshot.get("item", {})
    scalar_values = {field: scalar_before.get(field) for field in fields if field in ITEM_FIELDS and field not in {"primary_context_id", "related_context_ids", "task_pattern_id"}}
    if scalar_values:
        _restore_snapshot(item, scalar_values)
    if "related_context_ids" in fields:
        before_ids = set(locked.before_snapshot.get("item", {}).get("related_context_ids", []))
        item.related_contexts.set(before_ids, through_defaults={"workspace": locked.workspace})
    for spawned_id in locked.after_snapshot.get("spawned_ids", []):
        spawned = WorkItem.objects.select_for_update().filter(pk=spawned_id, workspace=locked.workspace, status=WorkItem.STATUS_NOT_STARTED).first()
        if spawned and not spawned.children.exists():
            spawned.delete()
        elif spawned:
            locked.status = AutomationBatch.STATUS_UNDO_CONFLICT
            locked.save(update_fields=["status"])
            return {"status": "undo_conflict", "reason": "spawned_item_changed"}
    locked.status = AutomationBatch.STATUS_UNDONE
    locked.revision += 1
    locked.save(update_fields=["status", "revision"])
    return {"status": "undone", "batch_id": str(locked.pk)}


def answer_question(question, *, answer: str, revision: int):
    """Apply only a user-selected server-stored option; clients cannot submit operations."""
    from graph.models import Workspace, WorkItem, WorkItemContext
    from personal_context.models import PersonalProfile
    from .models import AutomationBatch, AutomationQuestion

    with transaction.atomic():
        Workspace.objects.select_for_update().get(pk=question.workspace_id)
        row = AutomationQuestion.objects.select_for_update().get(pk=question.pk, workspace=question.workspace)
        if row.revision != revision or row.status != AutomationQuestion.STATUS_PENDING:
            raise ValueError("question_revision_conflict")
        if row.expires_at and row.expires_at <= timezone.now():
            row.status = AutomationQuestion.STATUS_EXPIRED
            row.save(update_fields=["status"])
            raise ValueError("question_expired")
        selected = next((option for option in row.options if option.get("key") == answer), None)
        if selected is None:
            raise ValueError("question_option_invalid")
        row.status = AutomationQuestion.STATUS_ANSWERED
        row.revision += 1
        row.save(update_fields=["status", "revision"])
        if selected.get("key") == "unknown":
            return {"status": "answered", "applied": False}
        item = WorkItem.objects.select_for_update().filter(pk=row.work_item_id, workspace=row.workspace).first()
        if item is None:
            raise ValueError("question_item_unavailable")
        profile = PersonalProfile.objects.select_for_update().get(workspace=row.workspace)
        payload = row.payload or {}
        if payload.get("source_revisions", {}).get("item") != str(getattr(item, "revision", 1)) or payload.get("profile_revision") != profile.revision:
            raise ValueError("question_stale")
        field = payload["field"]
        value = selected.get("value")
        operation = {"operation_id": str(uuid.uuid4()), "target_id": str(item.pk), "target_revision": getattr(item, "revision", 1),
                     "changes": {field: value}, "before": {field: _current_field(item, field)},
                     "evidence_refs": {field: ["user_answer"]}, "risk_class": FIELD_RISK[field],
                     "reason": "با پاسخ شما مشخص شد.", "label": "پاسخ شما"}
        # User answer itself is the authority; it still passes domain and tenant validation.
        batch = AutomationBatch.objects.create(
            workspace=row.workspace, policy_version=POLICY_VERSION, prompt_versions={}, model_versions={},
            status=AutomationBatch.STATUS_READY, operations=[operation],
            source_revisions={"item": str(getattr(item, "revision", 1)), "profile": str(profile.revision)},
            before_snapshot={"item": _item_state(item)}, after_snapshot={}, evidence_refs={field: ["user_answer"]},
            idempotency_key=f"question:{row.pk}:revision:{revision}",
        )
        # Explicit user choice can be persisted regardless of calibration; execution is still code validated.
        _validate_operation(item, operation, row.workspace)
        if field == "primary_context_id":
            item.primary_context_id = value
            item.save(update_fields=["primary_context", "updated_at"])
        elif field == "task_pattern_id":
            item.task_pattern_id = value
            item.save(update_fields=["task_pattern", "updated_at"])
        elif field == "related_context_ids":
            item.related_contexts.set(value or [], through_defaults={"workspace": row.workspace})
        elif field in ITEM_FIELDS:
            from graph.serializers import WorkItemSerializer
            serializer = WorkItemSerializer(instance=item, data={field: value}, partial=True, context={"workspace": row.workspace, "schedule_source": "user"})
            serializer.is_valid(raise_exception=True)
            serializer.save()
        provenance = dict(item.field_provenance or {})
        provenance[field] = {"source": "user", "at": timezone.now().isoformat()}
        item.field_provenance = provenance
        item.save(update_fields=["field_provenance", "updated_at"])
        item.refresh_from_db()
        batch.after_snapshot = {"item": _item_state(item), "revision": getattr(item, "revision", 1), "spawned_ids": []}
        batch.status = AutomationBatch.STATUS_APPLIED
        batch.revision += 1
        batch.applied_at = timezone.now()
        batch.undo_expires_at = timezone.now() + UNDO_WINDOW
        batch.save(update_fields=["after_snapshot", "status", "revision", "applied_at", "undo_expires_at"])
        return {"status": "answered", "applied": True, "batch_id": str(batch.pk)}


def reject_question(question, *, revision: int):
    from .models import AutomationQuestion
    with transaction.atomic():
        row = AutomationQuestion.objects.select_for_update().get(pk=question.pk, workspace=question.workspace)
        if row.revision != revision or row.status != AutomationQuestion.STATUS_PENDING:
            raise ValueError("question_revision_conflict")
        row.status = AutomationQuestion.STATUS_REJECTED
        row.revision += 1
        row.save(update_fields=["status", "revision"])
    return {"status": "rejected"}


def batch_detail(batch) -> dict:
    return {
        "id": str(batch.pk), "status": batch.status,
        "summary": "تغییرهای پیشنهادی روی کار" if batch.status != "applied" else "تغییرهای خودکار روی کار",
        "operations": [{"label": operation.get("label", "تغییر"),
                        "before": next(iter((operation.get("before") or {}).values()), None),
                        "after": next(iter((operation.get("changes") or {}).values()), None),
                        "reason": operation.get("reason", "از اطلاعات ثبت‌شده پیشنهاد شد.")}
                       for operation in batch.operations],
        "created_at": batch.created_at, "applied_at": batch.applied_at,
        "can_undo": batch.status == "applied" and bool(batch.undo_expires_at and batch.undo_expires_at > timezone.now()),
    }


def cleanup_automation_data(*, now=None):
    """Expire ephemeral questions and remove verbose decision traces after 30 days."""
    from semantic_judgments.models import DecisionAttempt
    from .models import AutomationQuestion

    now = now or timezone.now()
    expired_questions = AutomationQuestion.objects.filter(status=AutomationQuestion.STATUS_PENDING, expires_at__lte=now).update(status=AutomationQuestion.STATUS_EXPIRED)
    traces = DecisionAttempt.objects.filter(decision_key=DECISION_KEY, created_at__lt=now - timedelta(days=30))
    redacted = traces.update(state_snapshot={}, candidate={}, answers={}, questions={}, gate={"expired": True}, error_code="")
    return {"expired_questions": expired_questions, "redacted_traces": redacted}

