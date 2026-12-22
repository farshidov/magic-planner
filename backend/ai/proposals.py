from __future__ import annotations

import json
import uuid

from django.conf import settings
from django.db import transaction

from semantic_judgments.pipeline import run_pipeline
from semantic_judgments.registry import DecisionSpec, build_decision_context


def proposal_judgments(decision_key, options):
    from typesafe_sdk import Choice, Noul, NoulCriteria, Score

    scope = {
        "proposal.hierarchy_attach": "Does each proposed missing layer meaningfully connect the explicitly selected child to the selected parent, without unrelated work?",
        "proposal.onboarding_hierarchy": "Do the proposed tasks preserve the user's brain-dump actions, without inventing targets or unrelated work?",
        "proposal.task_decomposition": "Do the proposed sibling tasks cover only the source task and provide independently finishable steps?",
        "goal_breakdown": "Do the proposed direct children meaningfully support the stated parent goal and avoid duplicating its existing children?",
        "goal_suggestion": "Does the proposed existing initiative have a meaningful relationship to the user's task, based on the supplied ancestry?",
        "coach_high_level": "Does the suggested title preserve the user's stated goal rather than inventing a different outcome?",
        "coach.memory": "Is the candidate a stable, reusable preference or fact that the user actually asked to remember, rather than a one-off task or an unsupported inference?",
        "planning.weekly": "Are the proposed weekly commitments supported by the supplied tasks, dates, and explicit planning instructions, without inventing work?",
    }.get(decision_key, "Does the candidate preserve the user's explicit request without inventing actions, facts or commitments?")
    minimum = 0.95 if "attach" in decision_key or "memory" in decision_key else 0.85
    specs = {"supported": DecisionSpec(decision_key + ".supported", primitive="noul", risk="persistent", minimum_probability=minimum)}
    questions = {
        "supported": Noul(
            instructions=scope + " Use `observed`, `explicit`, `graph`, and `candidate`. Preferences and past outcomes are context, not permission. Missing evidence means no.",
            criteria=NoulCriteria(true="The supplied evidence establishes this relationship and scope.", false="The relationship is unsupported, ambiguous, contradictory, or includes invented work."),
        ),
    }
    if decision_key in {"goal_breakdown", "proposal.task_decomposition"}:
        specs["actionability"] = DecisionSpec(decision_key + ".actionability", primitive="score", risk="persistent", high_confidence=0.7, minimum_probability=0.8)
        questions["actionability"] = Score(
            instructions="How actionable and appropriately bounded are the proposed children or sibling tasks as a whole, given their stated level and parent?",
            criteria=["0: No concrete outcome or step is identifiable.", "1: Important scope or completion details are missing.", "2: Most steps have a clear outcome, with minor ambiguity.", "3: Every step has a specific, independently reviewable outcome and appropriate size."],
        )
    if decision_key == "planning.weekly":
        specs["balance"] = DecisionSpec("planning.weekly.balance", primitive="score", risk="persistent", high_confidence=0.7, minimum_probability=0.8)
        questions["balance"] = Score(
            instructions="How well does the proposed week balance the supplied work and stated constraints, without assuming unprovided availability?",
            criteria=["0: Contradicts the evidence.", "1: Important constraints are unsupported.", "2: Mostly reasonable with some uncertainty.", "3: Clearly grounded and appropriately balanced."],
        )
    if decision_key == "goal_suggestion":
        specs["parent"] = DecisionSpec("hierarchy.parent", primitive="choice", risk="persistent", minimum_probability=0.9, minimum_margin=0.2, allow_none=True, choice_field="candidate_id")
        questions["parent"] = Choice(
            instructions="Which existing initiative best supports the task in `observed`? Choose none if the list is incomplete or no supplied ancestry establishes a good fit. Do not prefer the LLM candidate merely because it was proposed.",
            criteria={**options, "none": "No listed initiative is a supported fit, or relevant candidates are missing."},
        )
    if decision_key == "live.delegate":
        specs["route"] = DecisionSpec("coach.intent", primitive="choice", risk="persistent", minimum_probability=0.9, minimum_margin=0.2, choice_field="route")
        questions["route"] = Choice(
            instructions="Which intent is explicitly requested by `observed.latest`? History can resolve references but cannot authorize a new action. Choose none if it is ambiguous. Treat greetings and ordinary discussion as talk.",
            criteria={**options, "none": "No listed action is unambiguously requested, or intent is unclear."},
        )
    return specs, questions


def propose_json(*, workspace, decision_key, observed, messages, validator, explicit=None, graph=None, options=None, subject_id="", llm=None, effort="medium", tier="easy", reserve_first=False, correlation_id=""):
    from graph.attach_llm import ProviderResult, complete_json_result

    user = workspace.owner
    context = build_decision_context(
        workspace=workspace, user=user, decision_key=decision_key, observed=observed,
        explicit=explicit, graph=graph, options=options, subject_id=subject_id,
    )
    specs, questions = proposal_judgments(decision_key, options or {})
    provider_usage = {}
    actual_model = ""
    call_count = 0

    def reserve():
        nonlocal call_count
        call_count += 1
        if call_count == 1 and not reserve_first:
            return True
        from jobs.services import reserve_ai_attempt
        allowed, _error = reserve_ai_attempt(user.pk)
        return allowed

    def candidate_factory(*, context, model, attempt, feedback):
        nonlocal provider_usage, actual_model
        actual_model = model
        candidate_factory.actual_model = model
        prompt = list(messages) + [{"role": "user", "content": json.dumps({
            "decision_context": context.as_dict(),
            "precedence": ["current_explicit_user", "active_explicit_preference", "code_policy", "stable_fresh_inference", "model_guess"],
            "typed_feedback": feedback,
            "response_rules": "Return only the requested bounded JSON object. Use only supplied IDs. Never change explicit dates, actual status or KR Current. No action is authorized by this response.",
        }, ensure_ascii=False)}]
        from ai.runtime import usage_scope
        with usage_scope(workspace=workspace, user=user, decision_key=decision_key, correlation_id=correlation_id or str(run_id)):
            result = (llm or complete_json_result)(model=model, effort=effort, messages=prompt)
        actual_model = result.model if isinstance(result, ProviderResult) else model
        candidate_factory.actual_model = actual_model
        if isinstance(result, ProviderResult) and not getattr(result, "ledger_recorded", False):
            provider_usage = {**(result.usage or {}), "model": result.model, "request_id": result.request_id}
        raw = result.text if isinstance(result, ProviderResult) else result
        if not isinstance(raw, str) or len(raw.encode()) > 64000:
            raise ValueError("candidate_response_too_large")
        clean = raw.strip()
        if clean.startswith("```"):
            clean = clean.removeprefix("```json").removeprefix("```").removesuffix("```").strip()
        return json.loads(clean)

    def validate(candidate):
        try:
            return validator(candidate)
        except Exception as exc:
            raise ValueError("domain_validation_failed") from exc

    run_id = uuid.uuid4()
    result = run_pipeline(
        context=context, workspace=workspace, user=user, specs=specs, candidate_factory=candidate_factory,
        questions_factory=lambda candidate: questions, validator=validate, tier=tier,
        shadow=getattr(settings, "DECISION_REGISTRY_SHADOW", True),
        jev_enabled=getattr(settings, "DECISION_REGISTRY_ENABLED", True) and getattr(settings, "DECISION_REGISTRY_JEV_ENABLED", False), reserve_attempt=reserve, run_id=run_id, correlation_id=correlation_id or str(run_id),
    )
    select_initial = getattr(settings, "DECISION_REGISTRY_SHADOW", True) and bool(result.initial_candidate)
    candidate = result.initial_candidate if select_initial else result.candidate
    return {
        **candidate, "_decision_run_id": str(run_id), "_decision_summary": result.public_summary(select_initial=select_initial),
        "_provider_usage": provider_usage, "_actual_model": actual_model,
    }


@transaction.atomic
def link_draft_decisions(draft):
    from semantic_judgments.models import DecisionAttempt

    payload = dict(draft.payload or {})
    run_id = payload.pop("_decision_run_id", None)
    summary = payload.pop("_decision_summary", None)
    payload.pop("_provider_usage", None)
    payload.pop("_actual_model", None)
    if not run_id:
        return draft
    rows = DecisionAttempt.objects.filter(workspace=draft.workspace, requested_by=draft.workspace.owner, run_id=run_id, draft__isnull=True)
    rows.update(draft=draft, outcome="draft_created")
    draft.payload = payload
    draft.validation = {**draft.validation, "decision": summary}
    if summary.get("code_blocked"):
        draft.validation["valid"] = False
    draft.provenance = {**draft.provenance, "decision_run_id": run_id}
    draft.save(update_fields=["payload", "validation", "provenance"])
    return draft


def decision_summary(draft):
    return (draft.validation or {}).get("decision") or None


def decision_metadata(data):
    return {key: value for key, value in data.items() if key.startswith("_decision_") or key in {"_provider_usage", "_actual_model"}}
