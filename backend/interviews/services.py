from __future__ import annotations

import hashlib
import json
import uuid
from datetime import time as datetime_time, timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from graph.lifecycle import live_chain_q
from graph.models import Memory, WorkItem, Workspace
from graph.tenant import resolve_request_workspace
from jobs.models import OutboxEvent, ProposalJob
from personal_context.models import ContextFact, PersonalContext, PersonalProfile, TaskPattern

from .models import InterviewSession, InterviewTurn
from .schema import (
    INTERVIEW_RESULT_SCHEMA,
    MODULES,
    SOURCES,
    TIME_LIMIT_SECONDS,
    InterviewPayloadError,
    question_limit,
    validate_generated_result,
)

POLICY_VERSION = getattr(settings, "PERSONAL_AUTOMATION_POLICY_VERSION", "personal_automation_v1")
QUESTION_SCHEMA_VERSION = "interview-question-v1"
ANSWER_MAX_LENGTH = 12_000
OPENING_QUESTION = {
    "question_id": "opening",
    "module": "roles_areas",
    "target_fields": ["roles_areas", "quarter_goals", "active_projects"],
    "text": "این روزها زندگی و کارت حول چه چیزهایی می‌چرخد و دوست داری این برنامه کدام بخش‌ها را برایت مدیریت کند؟",
    "answer_mode": "free_text",
    "options": [],
    "allow_skip": True,
}


class InterviewError(Exception):
    def __init__(self, code: str, *, status: int = 400):
        super().__init__(code)
        self.code = code
        self.status = status


def _feature_enabled():
    return bool(getattr(settings, "PERSONAL_INTERVIEW_ENABLED", False))


def _profile(workspace):
    profile, _created = PersonalProfile.objects.get_or_create(workspace=workspace)
    return profile


def _running_seconds(session, now=None):
    now = now or timezone.now()
    if not session.active_started_at:
        return 0
    return max(0, int((now - session.active_started_at).total_seconds()))


def _seal_active_time(session, now=None):
    now = now or timezone.now()
    session.active_elapsed_seconds += _running_seconds(session, now)
    session.active_started_at = None
    session.last_activity_at = now


def _start_active_time(session, now=None):
    now = now or timezone.now()
    if session.active_started_at is None:
        session.active_started_at = now
    session.last_activity_at = now


def public_session(session, *, include_catalog=True):
    elapsed = min(TIME_LIMIT_SECONDS, session.active_elapsed_seconds + _running_seconds(session))
    summary = session.checkpoint.get("summary") if isinstance(session.checkpoint, dict) else None
    payload = {
        "id": str(session.pk),
        "trigger": session.trigger,
        "state": session.state,
        "selected_source_ids": session.selected_source_ids,
        "source_selection_revision": session.source_selection_revision,
        "selected_modules": session.selected_modules,
        "modules_proposed": session.modules_proposed,
        "question_count": session.question_count,
        "question_limit": question_limit(session.trigger),
        "active_elapsed_seconds": elapsed,
        "time_limit_seconds": TIME_LIMIT_SECONDS,
        "current_question": session.current_question,
        "summary": summary,
        "revision": session.revision,
        "profile_revision": session.base_profile_revision,
        "job": _latest_job_payload(session),
        "mode": (session.checkpoint or {}).get("mode", "text") if isinstance(session.checkpoint, dict) else "text",
        "covered": list((session.checkpoint or {}).get("covered") or []) if isinstance(session.checkpoint, dict) else [],
        "noted": [
            {"card_id": card.get("card_id"), "title": card.get("title"), "kind": card.get("kind"), "category": card.get("category")}
            for card in ((session.checkpoint or {}).get("facts") or [] if isinstance(session.checkpoint, dict) else [])
            if isinstance(card, dict)
        ],
        "use_existing_data": bool(session.selected_source_ids),
        "purpose": ((session.checkpoint or {}).get("purpose") if isinstance(session.checkpoint, dict) else None) or "onboarding",
    }
    if include_catalog:
        payload["available_sources"] = available_sources(session)
        payload["module_catalog"] = [{"id": key, "label": label} for key, label in MODULES.items()]
    return payload


def available_sources(session=None):
    selected = set(session.selected_source_ids or []) if session else set()
    return [{"id": key, "label": label, "enabled": True, "selected": key in selected} for key, label in SOURCES.items()]


def _latest_job_payload(session):
    job = ProposalJob.objects.filter(
        workspace=session.workspace,
        kind=ProposalJob.KIND_PERSONAL_INTERVIEW,
        input_data__session_id=str(session.pk),
    ).order_by("-created_at").first()
    if job is None:
        job_id = session.checkpoint.get("last_job_id") if isinstance(session.checkpoint, dict) else None
        if job_id:
            job = ProposalJob.objects.filter(pk=job_id, workspace=session.workspace).first()
    if job is None:
        return None
    return {"id": str(job.pk), "status": job.status, "error_code": job.error_code or None}


def start_interview(user, trigger="setup"):
    if not _feature_enabled():
        raise InterviewError("feature_disabled", status=404)
    if trigger not in {item[0] for item in InterviewSession.TRIGGER_CHOICES}:
        raise InterviewError("invalid_trigger")
    workspace = resolve_request_workspace(user, ensure_default_pack=False)
    now = timezone.now()
    with transaction.atomic():
        open_states = [
            InterviewSession.STATE_SOURCE_SELECTION,
            InterviewSession.STATE_OPENING,
            InterviewSession.STATE_MODULE_SELECTION,
            InterviewSession.STATE_INTERVIEWING,
            InterviewSession.STATE_SUMMARY_REVIEW,
            InterviewSession.STATE_PAUSED,
        ]
        existing = InterviewSession.objects.select_for_update().filter(workspace=workspace, state__in=open_states).first()
        if existing:
            return existing, False
        profile = _profile(workspace)
        session = InterviewSession.objects.create(
            workspace=workspace,
            trigger=trigger,
            state=InterviewSession.STATE_SOURCE_SELECTION,
            current_question=None,
            base_profile_revision=profile.revision,
            active_started_at=None,
            last_activity_at=now,
            expires_at=now + timedelta(days=int(getattr(settings, "PERSONAL_INTERVIEW_CHECKPOINT_DAYS", 7))),
        )
    return session, True


def get_current_session(user):
    workspace = resolve_request_workspace(user, create=False)
    if workspace is None:
        return None
    open_states = [
        InterviewSession.STATE_SOURCE_SELECTION,
        InterviewSession.STATE_OPENING,
        InterviewSession.STATE_MODULE_SELECTION,
        InterviewSession.STATE_INTERVIEWING,
        InterviewSession.STATE_SUMMARY_REVIEW,
        InterviewSession.STATE_PAUSED,
    ]
    session = InterviewSession.objects.filter(workspace=workspace, state__in=open_states).first()
    if session and session.expires_at <= timezone.now():
        with transaction.atomic():
            locked = InterviewSession.objects.select_for_update().get(pk=session.pk)
            if locked.expires_at <= timezone.now() and locked.state in open_states:
                _seal_active_time(locked)
                locked.state = InterviewSession.STATE_EXPIRED
                locked.current_question = None
                locked.revision += 1
                locked.save(update_fields=["active_elapsed_seconds", "active_started_at", "last_activity_at", "state", "current_question", "revision", "updated_at"])
        return None
    return session


def _check_revision(session, expected_revision):
    if expected_revision is None or int(expected_revision) != session.revision:
        raise InterviewError("revision_conflict", status=409)


def select_sources(session, *, source_ids, expected_revision):
    if not isinstance(source_ids, list) or len(source_ids) > len(SOURCES) or len(set(source_ids)) != len(source_ids):
        raise InterviewError("invalid_source_selection")
    if any(source not in SOURCES for source in source_ids):
        raise InterviewError("source_permission_changed", status=409)
    with transaction.atomic():
        current = InterviewSession.objects.select_for_update().get(pk=session.pk, workspace=session.workspace)
        _check_revision(current, expected_revision)
        if current.state not in {InterviewSession.STATE_SOURCE_SELECTION, InterviewSession.STATE_OPENING, InterviewSession.STATE_PAUSED}:
            raise InterviewError("invalid_interview_state", status=409)
        if list(current.selected_source_ids) == source_ids and current.state != InterviewSession.STATE_SOURCE_SELECTION:
            return current
        current.selected_source_ids = source_ids
        current.source_selection_revision += 1
        current.checkpoint = {"facts": [], "unresolved_questions": [], "summary": None}
        current.modules_proposed = []
        current.selected_modules = []
        current.state = InterviewSession.STATE_OPENING
        current.current_question = OPENING_QUESTION
        current.question_count = 1
        current.revision += 1
        _start_active_time(current)
        # Any answer still awaiting processing was built against the old source set.
        # A source change invalidates every prior answer for this checkpoint.
        # Blank processed turns too: otherwise a removed source could remain
        # retrievable through the current-session transcript.
        turns = list(current.turns.all())
        for turn in turns:
            turn.answer_text = ""
            turn.selected_options = []
            turn.status = InterviewTurn.STATUS_FAILED
            turn.save(update_fields=["answer_text", "selected_options", "status"])
        current.save(update_fields=["selected_source_ids", "source_selection_revision", "checkpoint", "modules_proposed", "selected_modules", "state", "current_question", "question_count", "revision", "active_started_at", "last_activity_at", "updated_at"])
        return current


def _request_hash(payload):
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def _enqueue_turn_locked(session, *, turn, event_key):
    now = timezone.now()
    revisions = {
        "session_revision": str(session.revision),
        "source_selection_revision": str(session.source_selection_revision),
        "profile_revision": str(session.base_profile_revision),
    }
    input_data = {"session_id": str(session.pk), "turn_id": str(turn.pk)}
    job = ProposalJob.objects.create(
        workspace=session.workspace,
        requested_by=session.workspace.owner,
        kind=ProposalJob.KIND_PERSONAL_INTERVIEW,
        idempotency_key=event_key,
        request_hash=_request_hash(input_data | revisions),
        source_revisions=revisions,
        input_data=input_data,
        available_at=now,
        prompt_version=QUESTION_SCHEMA_VERSION,
        model="",
    )
    OutboxEvent.objects.create(
        workspace=session.workspace,
        event_type="proposal_requested",
        aggregate_id=job.pk,
        payload={"job_id": str(job.pk), "workspace_id": str(session.workspace_id), "requested_by_id": session.workspace.owner_id},
        available_at=now,
    )
    session.checkpoint = {**(session.checkpoint or {}), "last_job_id": str(job.pk)}
    session.save(update_fields=["checkpoint", "updated_at"])
    return job


def submit_interview_answer(session, *, client_event_id, question_id, answer_text="", selected_options=None):
    if not _feature_enabled():
        raise InterviewError("feature_disabled", status=404)
    if not isinstance(client_event_id, str) or not client_event_id.strip() or len(client_event_id) > 64:
        raise InterviewError("invalid_event_id")
    if not isinstance(answer_text, str) or len(answer_text) > ANSWER_MAX_LENGTH:
        raise InterviewError("answer_too_long", status=413)
    selected_options = selected_options or []
    if not isinstance(selected_options, list) or len(selected_options) > 5 or any(not isinstance(value, str) or len(value) > 40 for value in selected_options):
        raise InterviewError("invalid_answer")
    with transaction.atomic():
        current = InterviewSession.objects.select_for_update().get(pk=session.pk, workspace=session.workspace)
        if current.expires_at <= timezone.now():
            raise InterviewError("interview_budget_exhausted", status=409)
        existing = InterviewTurn.objects.filter(workspace=current.workspace, client_event_id=client_event_id).first()
        if existing:
            if existing.session_id != current.pk or existing.question_id != question_id or existing.answer_text != answer_text or existing.selected_options != selected_options:
                raise InterviewError("idempotency_conflict", status=409)
            job = ProposalJob.objects.filter(
                workspace=current.workspace, kind=ProposalJob.KIND_PERSONAL_INTERVIEW,
                idempotency_key=client_event_id,
            ).first()
            if job is None:
                raise InterviewError("job_missing", status=409)
            return {"turn_id": str(existing.pk), "job_id": str(job.pk), "status": job.status, "session_revision": current.revision}
        if current.state not in {InterviewSession.STATE_OPENING, InterviewSession.STATE_INTERVIEWING}:
            raise InterviewError("invalid_interview_state", status=409)
        question = current.current_question or {}
        if question.get("question_id") != question_id:
            raise InterviewError("stale_question", status=409)
        allowed = {item.get("key") for item in question.get("options", []) if isinstance(item, dict)}
        if any(option not in allowed for option in selected_options) or len(set(selected_options)) != len(selected_options):
            raise InterviewError("invalid_option")
        if question.get("answer_mode") == "single_choice_with_free_text" and len(selected_options) > 1:
            raise InterviewError("invalid_option")
        if not answer_text.strip() and not selected_options and not question.get("allow_skip", False):
            raise InterviewError("answer_required")
        if current.question_count == 0:
            current.question_count = 1
        _seal_active_time(current)
        turn = InterviewTurn.objects.create(
            session=current,
            workspace=current.workspace,
            client_event_id=client_event_id,
            question_id=question_id,
            answer_text=answer_text,
            selected_options=selected_options,
            expires_at=timezone.now() + timedelta(hours=int(getattr(settings, "PERSONAL_INTERVIEW_TRANSCRIPT_HOURS", 24))),
        )
        current.current_question = None
        current.revision += 1
        current.save(update_fields=["question_count", "active_elapsed_seconds", "active_started_at", "last_activity_at", "current_question", "revision", "updated_at"])
        job = _enqueue_turn_locked(current, turn=turn, event_key=client_event_id)
        return {"turn_id": str(turn.pk), "job_id": str(job.pk), "status": job.status, "session_revision": current.revision}


def configure_modules(session, *, module_ids, expected_revision):
    if not isinstance(module_ids, list) or len(module_ids) > len(MODULES) or len(set(module_ids)) != len(module_ids) or any(module not in MODULES for module in module_ids):
        raise InterviewError("invalid_modules")
    with transaction.atomic():
        current = InterviewSession.objects.select_for_update().get(pk=session.pk, workspace=session.workspace)
        _check_revision(current, expected_revision)
        if current.state != InterviewSession.STATE_MODULE_SELECTION:
            raise InterviewError("invalid_interview_state", status=409)
        if not module_ids:
            raise InterviewError("module_required")
        current.selected_modules = module_ids
        current.state = InterviewSession.STATE_INTERVIEWING
        current.current_question = None
        current.revision += 1
        _start_active_time(current)
        turn = InterviewTurn.objects.create(
            session=current,
            workspace=current.workspace,
            client_event_id=f"modules:{current.pk}:{current.revision}",
            question_id="__modules__",
            answer_text="",
            selected_options=module_ids,
            expires_at=timezone.now() + timedelta(hours=int(getattr(settings, "PERSONAL_INTERVIEW_TRANSCRIPT_HOURS", 24))),
        )
        current.save(update_fields=["selected_modules", "state", "current_question", "revision", "active_started_at", "last_activity_at", "updated_at"])
        job = _enqueue_turn_locked(current, turn=turn, event_key=turn.client_event_id)
        return current, job


def interview_context(session, *, current_turn=None):
    """Retrieve only the sources explicitly enabled for this interview."""
    selected = set(session.selected_source_ids or [])
    evidence = {}
    allowed_refs = set()
    if current_turn is not None:
        ref = f"turn:{current_turn.pk}"
        allowed_refs.add(ref)
        evidence[ref] = {"text": current_turn.answer_text, "selected_options": current_turn.selected_options}
    if "current_session" in selected:
        turns = session.turns.filter(
            status=InterviewTurn.STATUS_PROCESSED,
            expires_at__gt=timezone.now(),
        ).exclude(question_id__startswith="assistant:").exclude(pk=getattr(current_turn, "pk", None)).order_by("created_at")[:20]
        for turn in turns:
            ref = f"turn:{turn.pk}"
            evidence[ref] = {"text": turn.answer_text, "selected_options": turn.selected_options}
            allowed_refs.add(ref)
    result = {"evidence": evidence, "allowed_evidence": allowed_refs, "contexts": [], "facts": [], "patterns": [], "work_items": [], "memories": [], "outcomes": []}
    if "confirmed_contexts" in selected:
        contexts = PersonalContext.objects.filter(workspace=session.workspace, status=PersonalContext.STATUS_ACTIVE).order_by("created_at")[:100]
        managed_context_ids = {
            str(row.pk) for row in contexts
            if row.scope_mode == PersonalContext.SCOPE_MANAGED
        }
        result["contexts"] = [
            ({"id": str(row.pk), "kind": row.kind, "label": row.label,
              "scope_mode": row.scope_mode, "revision": row.revision}
             if row.scope_mode == PersonalContext.SCOPE_BUSY_ONLY else
             {"id": str(row.pk), "kind": row.kind, "label": row.label, "aliases": row.aliases,
              "definition": row.definition, "included_examples": row.included_examples,
              "excluded_examples": row.excluded_examples, "planning_mode": row.planning_mode,
              "scope_mode": row.scope_mode, "revision": row.revision})
            for row in contexts
        ]
        # Profile-level facts (planning style, today limit, deep-work window…) belong to no area.
        fact_subjects = managed_context_ids | {"profile"}

        def _fact_source_selected(row):
            if str(row.subject_id) not in fact_subjects:
                return False
            source_ref = row.source_ref or ""
            source = "current_session" if source_ref.startswith("turn:") else "confirmed_contexts"
            return source in selected

        fact_source_filter = Q()
        if "confirmed_contexts" in selected:
            fact_source_filter |= ~Q(source_ref__startswith="turn:")
        if "current_session" in selected:
            fact_source_filter |= Q(source_ref__startswith="turn:")
        result["facts"] = [
            {"id": str(row.pk), "subject_id": row.subject_id, "field_key": row.field_key,
             "value": row.typed_value, "source_ref": row.source_ref, "revision": row.revision}
            for row in ContextFact.objects.filter(
                workspace=session.workspace, status=ContextFact.STATUS_CONFIRMED,
                subject_id__in=fact_subjects,
            ).filter(fact_source_filter).order_by("-updated_at")[:100]
            if _fact_source_selected(row)
        ]
        pattern_rows = TaskPattern.objects.filter(
            workspace=session.workspace, status=TaskPattern.STATUS_CONFIRMED,
            context_id__in=managed_context_ids,
        ).order_by("-updated_at")[:80] if "confirmed_contexts" in selected or "current_session" in selected else []
        result["patterns"] = [
            {"id": str(row.pk), "context_id": str(row.context_id) if row.context_id else None,
             "title": row.title, "definition": row.definition, "positive_examples": row.positive_examples,
             "negative_examples": row.negative_examples, "defaults": row.defaults, "revision": row.revision}
            for row in pattern_rows
            if (
                (not row.evidence_refs and "confirmed_contexts" in selected)
                or any(
                    (str(ref).startswith("turn:") and "current_session" in selected)
                    or (not str(ref).startswith("turn:") and "confirmed_contexts" in selected)
                    for ref in row.evidence_refs
                )
            )
        ]
        for item in result["contexts"] + result["facts"] + result["patterns"]:
            ref = f"confirmed:{item['id']}:r{item['revision']}"
            result["allowed_evidence"].add(ref)
            item["evidence_ref"] = ref
    if "work_items" in selected:
        rows = WorkItem.objects.filter(workspace=session.workspace).filter(live_chain_q()).exclude(status__in=[WorkItem.STATUS_DONE, WorkItem.STATUS_DROPPED]).order_by("due_on", "created_at")[:80]
        result["work_items"] = [
             {"id": str(row.pk), "title": row.title, "body": row.body[:500], "level": row.okr_level,
             "status": row.status, "due_on": row.due_on.isoformat() if row.due_on else None,
             "revision": row.revision}
            for row in rows
        ]
        for row in result["work_items"]:
            ref = f"work_item:{row['id']}:r{row['revision']}"
            row["evidence_ref"] = ref
            result["allowed_evidence"].add(ref)
    if "memories" in selected:
        result["memories"] = [
            {"id": str(row.pk), "content": row.content, "class": row.memory_class, "updated_at": row.updated_at.isoformat()}
            for row in Memory.objects.filter(
                workspace=session.workspace, status=Memory.STATUS_ACTIVE,
                memory_class__in=[Memory.CLASS_STATED, Memory.CLASS_FACT],
            ).order_by("-updated_at")[:8]
        ]
        for row in result["memories"]:
            ref = f"memory:{row['id']}:{row['updated_at']}"
            row["evidence_ref"] = ref
            result["allowed_evidence"].add(ref)
    if "outcomes" in selected:
        from semantic_judgments.models import DecisionSignal
        result["outcomes"] = [
            {"id": str(row.pk), "decision_key": row.decision_key, "outcome": row.outcome,
             "value": row.value, "updated_at": row.updated_at.isoformat()}
            for row in DecisionSignal.objects.filter(
                workspace=session.workspace, kind="outcome", status=DecisionSignal.STATUS_ACTIVE
            ).exclude(outcome="").order_by("-updated_at")[:40]
        ]
        for row in result["outcomes"]:
            ref = f"outcome:{row['id']}:{row['updated_at']}"
            row["evidence_ref"] = ref
            result["allowed_evidence"].add(ref)
    result["allowed_evidence"] = sorted(result["allowed_evidence"])
    return result


def _instructions(stage):
    return (
        "You are a Persian-first adaptive interviewer for a personal work planner. "
        "Return the exact JSON schema, no prose. Ask only about selected modules. "
        "Use one concise question at a time, give no more than five useful choices, and always allow free text. "
        "Discover multiple concurrent roles, personal areas, projects, usual task patterns, excluded scope, "
        "busy time windows, soft weekly capacity, and planning style per project. Ask for a definition, real examples, "
        "and boundaries when the distinction affects planning. Preserve uncertainty instead of guessing. "
        "Only cite evidence references provided in the state. A source not present in the state is forbidden. "
        "Do not create tasks unless the user explicitly stated a concrete commitment; represent those as commitment cards. "
        "A repeated verb does not establish the same context. A deadline is distinct from a planned day. "
        "Do not infer completion from elapsed time. Do not store or repeat sensitive employer details for busy-only contexts. "
        "If the user has provided enough information, next_question must be null. "
        f"Current stage: {stage}."
    )


def _candidate_payload(session, turn, context):
    previous = (session.checkpoint or {}).get("facts", [])
    selected = turn.selected_options if turn.question_id == "__modules__" else session.selected_modules
    current_turn = context["evidence"].get(f"turn:{turn.pk}", {})
    return {
        "session": {"trigger": session.trigger, "state": session.state,
                    "selected_modules": selected, "question_count": session.question_count,
                    "question_limit": question_limit(session.trigger),
                    "active_elapsed_seconds": session.active_elapsed_seconds,
                    "time_limit_seconds": TIME_LIMIT_SECONDS},
        "current_question": OPENING_QUESTION if turn.question_id == "opening" else session.current_question,
        "current_answer": current_turn,
        "confirmed_proposals_from_this_session": previous,
        "selected_source_context": {key: value for key, value in context.items() if key != "allowed_evidence"},
        "allowed_evidence_refs": context["allowed_evidence"],
        "module_catalog": [{"id": key, "label": value} for key, value in MODULES.items()],
    }


def _model_and_effort(attempt, stage):
    from ai.router import choose_model
    if attempt == 1:
        choice = choose_model("easy")
        return choice.model, "low" if stage == "opening" else "medium"
    choice = choose_model("medium")
    return choice.model, "high"


def _merge_facts(existing, fresh, session):
    by_key = {(row.get("kind"), row.get("subject_id") or "", row.get("field_key")): dict(row) for row in existing}
    for row in fresh:
        key = (row["kind"], row.get("subject_id") or "", row["field_key"])
        card_id = str(uuid.uuid5(session.pk, "|".join(key)))
        clean = {key: value for key, value in row.items() if key != "value"}
        clean["value"] = row["value"]
        clean["card_id"] = card_id
        by_key[key] = clean
    return list(by_key.values())


def _build_result(session, turn, context, *, stage):
    from ai.personal_provider import PersonalProviderError, complete_personal_json

    payload = _candidate_payload(session, turn, context)
    errors = []
    for attempt in (1, 2):
        model, effort = _model_and_effort(attempt, stage)
        call_payload = payload | {"validation_feedback": errors}
        try:
            result = complete_personal_json(
                model=model, effort=effort, instructions=_instructions(stage), payload=call_payload,
                schema=INTERVIEW_RESULT_SCHEMA,
                max_output_tokens=12_000 if stage == "summary" else 6_000,
            )
        except PersonalProviderError:
            raise
        try:
            valid = validate_generated_result(
                result.json,
                selected_modules=set(turn.selected_options if turn.question_id == "__modules__" else session.selected_modules) or {"roles_areas"},
                allowed_evidence=set(context["allowed_evidence"]),
            )
            if turn.question_id == "opening":
                valid["next_question"] = None
            valid = judge_interview_facts(session, valid, context, str(turn.pk))
            return valid, result.model
        except InterviewPayloadError as exc:
            errors.append({"code": exc.code})
            if attempt == 2:
                raise
    raise InterviewPayloadError()


def judge_interview_facts(session, candidate, context, turn_id):
    """Ask Jev whether each proposed fact is supported and how much its gap matters."""
    facts = candidate.get("facts", [])
    for fact in facts:
        fact["verification"] = "not_run"
    if not facts or not getattr(settings, "DECISION_REGISTRY_ENABLED", True) or not getattr(settings, "DECISION_REGISTRY_JEV_ENABLED", False):
        return candidate
    if not getattr(settings, "TYPESAFE_API_KEY", ""):
        for fact in facts:
            fact["verification"] = "unavailable"
        _record_interview_jev(session, turn_id, facts, {}, {}, "provider_unavailable", "")
        return candidate

    from typesafe_sdk import Noul, NoulCriteria, Score
    from ai.runtime import usage_scope
    from semantic_judgments.client import evaluate_state
    from semantic_judgments.registry import answer_payload

    verification_results = []
    jev_model = ""
    errors = []
    # TypeSafe caps candidate/question volume; each pack holds 12 fact/gap pairs.
    for offset in range(0, len(facts), 12):
        batch = facts[offset:offset + 12]
        questions = {}
        for local_index, fact in enumerate(batch):
            index = offset + local_index
            questions[f"fact_{index}_supported"] = Noul(
                instructions=(
                    "Is this proposed structured fact directly supported by the supplied current answer or an explicitly selected source? "
                    "A model inference, repeated wording, or unselected source is not evidence."
                ),
                criteria=NoulCriteria(
                    true="The supplied evidence directly supports the value and its scope.",
                    false="The evidence is missing, ambiguous, inferred, or contradicts the value.",
                ),
            )
            questions[f"fact_{index}_gap"] = Score(
                instructions="How much would resolving uncertainty about this fact change the user's planning behavior?",
                criteria=[
                    "0: It would not change planning.",
                    "1: It only clarifies an optional preference.",
                    "2: It affects classification or near-term planning.",
                    "3: It is needed to prevent a conflicting or materially wrong decision.",
                ],
            )
        observed = {
            "current_input": context.get("evidence", {}).get(f"turn:{turn_id}", {}),
            "selected_sources": session.selected_source_ids,
            "selected_modules": session.selected_modules,
            "confirmed_contexts": context.get("contexts", []),
            "confirmed_facts": context.get("facts", []),
            "candidate_facts": batch,
            "allowed_evidence_refs": context.get("allowed_evidence", []),
        }
        try:
            with usage_scope(session.workspace, session.workspace.owner, "interview.fact_supported", str(turn_id)):
                response = evaluate_state(
                    state={"observed": observed, "explicit": {"selected_modules": session.selected_modules}},
                    questions=questions,
                    long_context=False,
                )
            raw_answers = getattr(response, "answers", response)
            answers = {key: answer_payload(value) for key, value in raw_answers.items()}
            jev_model = str(getattr(response, "model", "") or settings.TYPESAFE_MODEL)
            for local_index, _fact in enumerate(batch):
                index = offset + local_index
                support = answers.get(f"fact_{index}_supported", {})
                gap = answers.get(f"fact_{index}_gap", {})
                probability = support.get("noul", support.get("probability"))
                score = gap.get("score")
                if isinstance(probability, (int, float)) and probability >= 0.95:
                    facts[index]["verification"] = "supported"
                elif isinstance(probability, (int, float)):
                    facts[index]["verification"] = "needs_clarification" if isinstance(score, (int, float)) and score >= 2 else "unsupported"
                else:
                    facts[index]["verification"] = "unavailable"
                facts[index]["gap_impact"] = int(score) if isinstance(score, (int, float)) and 0 <= score <= 3 else None
                verification_results.extend([support, gap])
            _record_interview_jev(session, turn_id, batch, answers, questions, "", jev_model)
        except Exception as exc:
            errors.append(type(exc).__name__)
            for local_index, _fact in enumerate(batch):
                facts[offset + local_index]["verification"] = "unavailable"
                facts[offset + local_index]["gap_impact"] = None
            _record_interview_jev(session, turn_id, batch, {}, questions, "jev_unavailable", "")
    candidate["jev_status"] = "unavailable" if errors else "evaluated"
    return candidate


def _record_interview_jev(session, turn_id, facts, answers, questions, error_code, jev_model):
    from semantic_judgments.models import DecisionAttempt
    from semantic_judgments.registry import DecisionSpec

    if not getattr(settings, "DECISION_REGISTRY_ENABLED", True):
        return
    run_id = uuid.uuid4()
    supported = all(fact.get("verification") == "supported" for fact in facts) if facts else False
    state_snapshot = {
        "decision_key": "interview.fact_supported",
        "subject_id": str(session.pk),
        "turn_id": str(turn_id),
        "selected_source_ids": list(session.selected_source_ids),
        "selected_modules": list(session.selected_modules),
        "source_refs": sorted({ref for fact in facts for ref in fact.get("source_refs", [])}),
    }
    DecisionAttempt.objects.create(
        workspace=session.workspace,
        requested_by=session.workspace.owner,
        decision_key="interview.fact_supported",
        run_id=run_id,
        actor="llm",
        subject_type="interview_session",
        subject_id=session.pk,
        attempt=1,
        status=DecisionAttempt.STATUS_ACCEPTED if supported and not error_code else DecisionAttempt.STATUS_HOLD,
        context_version="interview-context-v1",
        context_hash=hashlib.sha256(json.dumps(state_snapshot, sort_keys=True).encode()).hexdigest(),
        policy_version=POLICY_VERSION,
        state_snapshot=state_snapshot,
        candidate={"facts": facts},
        answers=answers,
        questions={key: value.model_dump(mode="json", exclude_none=True) for key, value in questions.items()},
        gate={"mode": "show_draft" if supported else "ask_user", "accepted": supported and not error_code,
              "requires_confirm": True, "requires_user_question": not supported or bool(error_code),
              "reason": error_code or ("supported_requires_user_confirmation" if supported else "fact_needs_review")},
        outcome="candidate_review",
        llm_model="",
        jev_model=jev_model,
        error_code=error_code,
    )


def _source_revisions_current(job, session):
    snapshot = job.source_revisions or {}
    return (
        snapshot.get("session_revision") == str(session.revision)
        and snapshot.get("source_selection_revision") == str(session.source_selection_revision)
        and snapshot.get("profile_revision") == str(session.base_profile_revision)
    )


def process_interview_job(job):
    """Process a transcript-bearing turn; the queue and result contain identifiers only."""
    input_data = job.input_data if isinstance(job.input_data, dict) else {}
    session_id, turn_id = input_data.get("session_id"), input_data.get("turn_id")
    if not session_id or not turn_id:
        raise InterviewError("invalid_candidate")
    with transaction.atomic():
        session = InterviewSession.objects.select_for_update().filter(pk=session_id, workspace=job.workspace).first()
        turn = InterviewTurn.objects.select_for_update().filter(pk=turn_id, workspace=job.workspace, session_id=session_id).first()
        if session is None or turn is None:
            raise InterviewError("source_permission_changed", status=409)
        if turn.status == InterviewTurn.STATUS_PROCESSED:
            return {"session_id": str(session.pk), "turn_id": str(turn.pk), "status": "processed"}
        if turn.status != InterviewTurn.STATUS_PENDING or turn.expires_at <= timezone.now():
            raise InterviewError("interview_budget_exhausted", status=409)
        if not _source_revisions_current(job, session):
            turn.answer_text = ""
            turn.selected_options = []
            turn.status = InterviewTurn.STATUS_FAILED
            turn.save(update_fields=["answer_text", "selected_options", "status"])
            raise InterviewError("revision_conflict", status=409)
        if session.question_count >= question_limit(session.trigger) and turn.question_id != "opening":
            stage = "summary"
        elif turn.question_id == "opening":
            stage = "opening"
        elif turn.question_id == "__modules__":
            stage = "question"
        else:
            stage = "question"
        # Copy ephemeral input under the row lock, then release DB before provider call.
        session_snapshot = session
        answer_text = turn.answer_text
    context = interview_context(session_snapshot, current_turn=turn)
    candidate, model = _build_result(session_snapshot, turn, context, stage=stage)
    with transaction.atomic():
        session = InterviewSession.objects.select_for_update().filter(pk=session_id, workspace=job.workspace).first()
        turn = InterviewTurn.objects.select_for_update().filter(pk=turn_id, workspace=job.workspace, session_id=session_id).first()
        if session is None or turn is None or turn.status != InterviewTurn.STATUS_PENDING or not _source_revisions_current(job, session):
            raise InterviewError("revision_conflict", status=409)
        checkpoint = dict(session.checkpoint or {})
        checkpoint["facts"] = _merge_facts(checkpoint.get("facts", []), candidate["facts"], session)
        checkpoint["unresolved_questions"] = candidate["unresolved_questions"]
        checkpoint["last_model"] = model
        checkpoint["policy_version"] = POLICY_VERSION
        if turn.question_id == "opening":
            session.modules_proposed = candidate["module_candidates"] or list(MODULES)
            session.state = InterviewSession.STATE_MODULE_SELECTION
            session.current_question = None
            checkpoint["summary"] = _summary_payload(checkpoint)
        else:
            q = candidate["next_question"]
            budget_exhausted = (
                session.question_count >= question_limit(session.trigger)
                or session.active_elapsed_seconds >= TIME_LIMIT_SECONDS
            )
            if q is not None and not budget_exhausted:
                q = {**q, "question_id": str(uuid.uuid4())}
                session.question_count += 1
                session.current_question = q
                session.state = InterviewSession.STATE_INTERVIEWING
                checkpoint["summary"] = None
            else:
                session.current_question = None
                session.state = InterviewSession.STATE_SUMMARY_REVIEW
                checkpoint["summary"] = _summary_payload(checkpoint)
        turn.status = InterviewTurn.STATUS_PROCESSED
        turn.processed_at = timezone.now()
        session.checkpoint = checkpoint
        session.revision += 1
        if session.state in {InterviewSession.STATE_MODULE_SELECTION, InterviewSession.STATE_SUMMARY_REVIEW}:
            _seal_active_time(session)
        else:
            _start_active_time(session)
        # Keep exact transcript only in its expiring turn row.
        session.save(update_fields=["modules_proposed", "state", "current_question", "checkpoint", "question_count", "active_elapsed_seconds", "active_started_at", "last_activity_at", "revision", "updated_at"])
        turn.save(update_fields=["status", "processed_at"])
        return {"session_id": str(session.pk), "turn_id": str(turn.pk), "question_id": (session.current_question or {}).get("question_id"), "status": session.state}


def _summary_payload(checkpoint):
    return {"cards": list(checkpoint.get("facts", [])), "unresolved_questions": list(checkpoint.get("unresolved_questions", []))}


def _apply_context_card(workspace, card, value, now):
    if not isinstance(value, dict):
        raise InterviewError("invalid_candidate")
    required = {"kind", "label", "definition", "included_examples", "excluded_examples", "planning_mode", "scope_mode", "weekly_capacity_minutes"}
    if not required.issubset(value) or value["kind"] not in {item[0] for item in PersonalContext.KIND_CHOICES}:
        raise InterviewError("invalid_candidate")
    label = value["label"]
    if not isinstance(label, str) or not label.strip() or len(label) > 120:
        raise InterviewError("invalid_candidate")
    aliases = value.get("aliases", [])
    definition = value.get("definition", "")
    included_examples = value.get("included_examples", [])
    excluded_examples = value.get("excluded_examples", [])
    planning_mode = value.get("planning_mode", "")
    scope_mode = value.get("scope_mode")
    capacity = value.get("weekly_capacity_minutes")
    if (
        not isinstance(definition, str) or len(definition) > 4000
        or not isinstance(scope_mode, str) or scope_mode not in {item[0] for item in PersonalContext.SCOPE_CHOICES}
        or not isinstance(planning_mode, str) or planning_mode not in {"", *(item[0] for item in PersonalContext.PLANNING_CHOICES)}
    ):
        raise InterviewError("invalid_candidate")
    for collection in (aliases, included_examples, excluded_examples):
        if (
            not isinstance(collection, list) or len(collection) > 30
            or any(not isinstance(entry, str) or not entry.strip() or len(entry) > 240 for entry in collection)
        ):
            raise InterviewError("invalid_candidate")
    if capacity is not None and (isinstance(capacity, bool) or not isinstance(capacity, int) or not 0 <= capacity <= 10080):
        raise InterviewError("invalid_candidate")
    parent = None
    parent_id = value.get("parent_context_id")
    if parent_id:
        try:
            parent = PersonalContext.objects.filter(pk=parent_id, workspace=workspace, status=PersonalContext.STATUS_ACTIVE).first()
        except (TypeError, ValueError):
            parent = None
        if parent is None:
            raise InterviewError("invalid_candidate")
    if scope_mode == PersonalContext.SCOPE_BUSY_ONLY:
        aliases, definition, included_examples, excluded_examples, planning_mode = [], "", [], [], ""
    try:
        context = PersonalContext.objects.create(
            workspace=workspace,
            kind=value["kind"],
            label=label.strip(),
            aliases=aliases,
            definition=definition,
            included_examples=included_examples,
            excluded_examples=excluded_examples,
            parent_context=parent,
            planning_mode=planning_mode,
            scope_mode=scope_mode,
            weekly_capacity_minutes=capacity,
        )
    except (IntegrityError, TypeError, ValueError):
        raise InterviewError("invalid_candidate")
    return str(context.pk)


def _apply_pattern_card(workspace, value):
    if not isinstance(value, dict) or not isinstance(value.get("title"), str) or not value["title"].strip():
        raise InterviewError("invalid_candidate")
    context = None
    if value.get("context_id"):
        context = PersonalContext.objects.filter(pk=value["context_id"], workspace=workspace).first()
        if context is None:
            raise InterviewError("invalid_candidate")
        if context.scope_mode == PersonalContext.SCOPE_BUSY_ONLY:
            return None
    pattern = TaskPattern.objects.create(
        workspace=workspace, context=context, title=value["title"][:160],
        definition=str(value.get("definition", ""))[:4000],
        positive_examples=value.get("positive_examples", []),
        negative_examples=value.get("negative_examples", []),
        defaults=value.get("defaults", {}), evidence_refs=value.get("source_refs", []),
        status=TaskPattern.STATUS_CONFIRMED,
    )
    return str(pattern.pk)


def _scrub_busy_only_records(workspace):
    """Enforce the busy-only privacy boundary after a summary batch."""
    busy = PersonalContext.objects.filter(
        workspace=workspace, scope_mode=PersonalContext.SCOPE_BUSY_ONLY
    )
    busy_ids = [str(pk) for pk in busy.values_list("pk", flat=True)]
    for context in busy:
        changed = []
        for field, value in (
            ("aliases", []), ("definition", ""), ("included_examples", []),
            ("excluded_examples", []), ("planning_mode", ""),
        ):
            if getattr(context, field) != value:
                setattr(context, field, value)
                changed.append(field)
        if changed:
            context.save(update_fields=changed + ["updated_at"])
    if busy_ids:
        TaskPattern.objects.filter(workspace=workspace, context_id__in=busy_ids).update(
            status=TaskPattern.STATUS_ARCHIVED, definition="", positive_examples=[],
            negative_examples=[], defaults={}, evidence_refs=[]
        )
        ContextFact.objects.filter(workspace=workspace, subject_id__in=busy_ids).update(
            status=ContextFact.STATUS_SUPERSEDED
        )


def _apply_card(workspace, session, card):
    value = card.get("value")
    now = timezone.now()
    kind = card.get("kind")
    if kind == "context":
        return _apply_context_card(workspace, card, value, now)
    if kind == "pattern":
        return _apply_pattern_card(workspace, value)
    if kind == "commitment":
        if not isinstance(value, dict) or not value.get("explicit") or not isinstance(value.get("title"), str) or not value["title"].strip():
            raise InterviewError("invalid_candidate")
        item = WorkItem.objects.create(workspace=workspace, title=value["title"][:300], okr_level=WorkItem.OKR_TASK)
        return str(item.pk)
    if kind == "busy_window":
        from planning.models import SchedulingPreference
        window = value if isinstance(value, dict) else None
        if not window:
            raise InterviewError("invalid_candidate")
        weekday = window.get("weekday")
        start, end = window.get("start"), window.get("end")
        if not isinstance(weekday, int) or not 1 <= weekday <= 7 or not isinstance(start, str) or not isinstance(end, str):
            raise InterviewError("invalid_candidate")
        try:
            start_time = datetime_time.fromisoformat(start)
            end_time = datetime_time.fromisoformat(end)
        except (TypeError, ValueError):
            raise InterviewError("invalid_candidate")
        if start_time >= end_time:
            raise InterviewError("invalid_candidate")
        preference, _ = SchedulingPreference.objects.get_or_create(workspace=workspace)
        existing = list(preference.protected_windows or [])
        new_window = {"weekday": weekday, "start": start, "end": end}
        for row in existing:
            try:
                row_start = datetime_time.fromisoformat(str(row.get("start", "")))
                row_end = datetime_time.fromisoformat(str(row.get("end", "")))
            except (TypeError, ValueError):
                continue
            if row.get("weekday") == weekday and start_time < row_end and row_start < end_time:
                raise InterviewError("invalid_candidate")
        if len(existing) >= 14:
            raise InterviewError("invalid_candidate")
        preference.protected_windows = existing + [new_window]
        preference.save(update_fields=["protected_windows", "updated_at"])
        return "protected_window"
    if kind == "goal_tree":
        from .live import apply_goal_tree
        return apply_goal_tree(workspace, value)
    if kind == "project":
        from .live import apply_project
        return apply_project(workspace, value)
    if kind == "routine":
        from .live import apply_routine
        return apply_routine(workspace, value)
    if kind == "preference":
        from .live import apply_known_preference
        if apply_known_preference(workspace, card.get("field_key"), value):
            return "account_preference"
    if kind in {"fact", "preference"}:
        field_key = card.get("field_key")
        if not isinstance(field_key, str) or not field_key or len(field_key) > 120:
            raise InterviewError("invalid_candidate")
        subject_id = str(card.get("subject_id") or "profile")
        try:
            subject_uuid = uuid.UUID(subject_id)
        except ValueError:
            subject_uuid = None
        if subject_uuid and PersonalContext.objects.filter(
            pk=subject_uuid, workspace=workspace,
            scope_mode=PersonalContext.SCOPE_BUSY_ONLY,
        ).exists():
            return None
        ContextFact.objects.filter(workspace=workspace, subject_id=str(card.get("subject_id") or "profile"), field_key=field_key, status=ContextFact.STATUS_CONFIRMED).update(status=ContextFact.STATUS_SUPERSEDED, revision=2)
        fact = ContextFact.objects.create(
            workspace=workspace,
            subject_id=str(card.get("subject_id") or "profile"),
            field_key=field_key,
            typed_value=value if isinstance(value, dict) else {"value": value},
            source_kind=card.get("source_kind", ContextFact.SOURCE_EXPLICIT),
            source_ref=",".join(card.get("source_refs", []))[:160],
            source_revision=session.base_profile_revision,
            status=ContextFact.STATUS_CONFIRMED,
            confirmed_at=now,
        )
        return str(fact.pk)
    raise InterviewError("invalid_candidate")


def confirm_summary(session, *, expected_revision, edits):
    if not isinstance(edits, dict) or len(edits) > 100:
        raise InterviewError("invalid_candidate")
    with transaction.atomic():
        current = InterviewSession.objects.select_for_update().get(pk=session.pk, workspace=session.workspace)
        _check_revision(current, expected_revision)
        if current.state != InterviewSession.STATE_SUMMARY_REVIEW:
            raise InterviewError("invalid_interview_state", status=409)
        profile = PersonalProfile.objects.select_for_update().get(workspace=current.workspace)
        if profile.revision != current.base_profile_revision:
            raise InterviewError("revision_conflict", status=409)
        cards = {card["card_id"]: card for card in (current.checkpoint.get("facts") or []) if isinstance(card, dict) and card.get("card_id")}
        if set(edits) - set(cards):
            raise InterviewError("invalid_candidate")
        applied = []
        for card_id, edit in edits.items():
            if not isinstance(edit, dict) or not isinstance(edit.get("accepted"), bool):
                raise InterviewError("invalid_candidate")
            if not edit["accepted"]:
                continue
            card = dict(cards[card_id])
            if "value" in edit:
                card["value"] = edit["value"]
            target_id = _apply_card(current.workspace, current, card)
            if target_id is not None:
                applied.append({"card_id": card_id, "target_id": target_id, "kind": card["kind"], "category": card.get("category")})
        _scrub_busy_only_records(current.workspace)
        profile.revision += 1
        profile.policy_version = POLICY_VERSION
        profile.last_reviewed_at = timezone.now()
        profile.save(update_fields=["revision", "policy_version", "last_reviewed_at", "updated_at"])
        workspace = Workspace.objects.select_for_update().get(pk=current.workspace_id)
        workspace.personal_automation_policy_version = POLICY_VERSION
        if workspace.personal_automation_mode == Workspace.PERSONAL_AUTOMATION_OFF:
            workspace.personal_automation_mode = Workspace.PERSONAL_AUTOMATION_SHADOW
        workspace.save(update_fields=["personal_automation_policy_version", "personal_automation_mode", "updated_at"])
        checkpoint = dict(current.checkpoint or {})
        checkpoint["confirmed_cards"] = applied
        checkpoint = {"confirmed_cards": applied, "summary": {"cards": [], "unresolved_questions": [], "applied": applied},
                      "purpose": (current.checkpoint or {}).get("purpose") or "onboarding",
                      "covered": list((current.checkpoint or {}).get("covered") or [])}
        current.state = InterviewSession.STATE_CONFIRMED
        current.current_question = None
        current.base_profile_revision = profile.revision
        current.revision += 1
        _seal_active_time(current)
        current.checkpoint = checkpoint
        current.save(update_fields=["state", "current_question", "base_profile_revision", "revision", "active_elapsed_seconds", "active_started_at", "last_activity_at", "checkpoint", "updated_at"])
        return current


def pause_interview(session, *, expected_revision):
    with transaction.atomic():
        current = InterviewSession.objects.select_for_update().get(pk=session.pk, workspace=session.workspace)
        _check_revision(current, expected_revision)
        if current.state not in {InterviewSession.STATE_OPENING, InterviewSession.STATE_MODULE_SELECTION, InterviewSession.STATE_INTERVIEWING, InterviewSession.STATE_SUMMARY_REVIEW}:
            raise InterviewError("invalid_interview_state", status=409)
        _seal_active_time(current)
        current.state = InterviewSession.STATE_PAUSED
        current.revision += 1
        current.save(update_fields=["active_elapsed_seconds", "active_started_at", "last_activity_at", "state", "revision", "updated_at"])
        return current


def resume_interview(session, *, expected_revision):
    with transaction.atomic():
        current = InterviewSession.objects.select_for_update().get(pk=session.pk, workspace=session.workspace)
        _check_revision(current, expected_revision)
        if current.state != InterviewSession.STATE_PAUSED or current.expires_at <= timezone.now():
            raise InterviewError("invalid_interview_state", status=409)
        _start_active_time(current)
        facts = current.checkpoint.get("facts", []) if isinstance(current.checkpoint, dict) else []
        current.state = InterviewSession.STATE_SUMMARY_REVIEW if current.checkpoint.get("summary") else (InterviewSession.STATE_INTERVIEWING if current.selected_modules else InterviewSession.STATE_OPENING)
        if current.state == InterviewSession.STATE_OPENING:
            current.current_question = OPENING_QUESTION
        current.revision += 1
        current.save(update_fields=["active_started_at", "last_activity_at", "state", "current_question", "revision", "updated_at"])
        return current


def cancel_interview(session, *, expected_revision):
    with transaction.atomic():
        current = InterviewSession.objects.select_for_update().get(pk=session.pk, workspace=session.workspace)
        _check_revision(current, expected_revision)
        if current.state in {InterviewSession.STATE_CONFIRMED, InterviewSession.STATE_CANCELLED, InterviewSession.STATE_EXPIRED}:
            raise InterviewError("invalid_interview_state", status=409)
        _seal_active_time(current)
        current.state = InterviewSession.STATE_CANCELLED
        current.current_question = None
        current.checkpoint = {"facts": [], "summary": None, "cancelled": True}
        current.revision += 1
        current.save(update_fields=["active_elapsed_seconds", "active_started_at", "last_activity_at", "state", "current_question", "checkpoint", "revision", "updated_at"])
        current.turns.filter(status=InterviewTurn.STATUS_PENDING).update(answer_text="", selected_options=[], status=InterviewTurn.STATUS_FAILED)
        return current


def cleanup_expired_interviews(now=None):
    now = now or timezone.now()
    sessions = InterviewSession.objects.filter(
        state__in=[InterviewSession.STATE_SOURCE_SELECTION, InterviewSession.STATE_OPENING, InterviewSession.STATE_MODULE_SELECTION,
                   InterviewSession.STATE_INTERVIEWING, InterviewSession.STATE_SUMMARY_REVIEW, InterviewSession.STATE_PAUSED],
        expires_at__lte=now,
    )
    for session in sessions.iterator():
        with transaction.atomic():
            current = InterviewSession.objects.select_for_update().filter(pk=session.pk).first()
            if current is None or current.expires_at > now:
                continue
            _seal_active_time(current, now)
            current.state = InterviewSession.STATE_EXPIRED
            current.current_question = None
            current.checkpoint = {"facts": [], "summary": None}
            current.revision += 1
            current.save(update_fields=["active_elapsed_seconds", "active_started_at", "last_activity_at", "state", "current_question", "checkpoint", "revision", "updated_at"])
    expired_turns = InterviewTurn.objects.filter(expires_at__lte=now).exclude(answer_text="")
    return expired_turns.update(answer_text="", selected_options=[])
