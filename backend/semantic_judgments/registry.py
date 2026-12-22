from __future__ import annotations

import hashlib
import json
import math
import uuid
from dataclasses import asdict, dataclass
from datetime import timedelta

from django.conf import settings
from django.core.serializers.json import DjangoJSONEncoder
from django.db import models, transaction
from django.utils import timezone

CONTEXT_VERSION = "decision-context-v1"
POLICY_VERSION = "decision-policy-v1"
PROTECTED_FIELDS = {"status", "metric_current", "execution_result"}


def json_value(value):
    return json.loads(json.dumps(value, cls=DjangoJSONEncoder, ensure_ascii=False, allow_nan=False))


def canonical(value):
    return json.dumps(json_value(value), ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def bounded(value, limit=32000):
    result = json_value(value)
    if len(canonical(result).encode()) > limit:
        raise ValueError("decision_context_too_large")
    return result


@dataclass(frozen=True)
class DecisionSpec:
    key: str
    risk: str = "reversible"
    primitive: str = "choice"
    high_confidence: float = 0.8
    low_confidence: float = 0.5
    minimum_probability: float = 0.85
    minimum_margin: float = 0.15
    minimum_score: float = 2.0
    expected_value: bool = True
    allow_none: bool = False
    choice_field: str = ""


@dataclass(frozen=True)
class GateResult:
    accepted: bool
    mode: str
    requires_confirm: bool = False
    requires_user_question: bool = False
    reason: str = ""


def _probability(value):
    number = float(value)
    if not math.isfinite(number) or not 0 <= number <= 1:
        raise ValueError("invalid_probability")
    return number


def _distribution(answer):
    probabilities = answer.get("probabilities")
    if not isinstance(probabilities, dict) or len(probabilities) < 2:
        raise ValueError("missing_distribution")
    result = {str(key): _probability(value) for key, value in probabilities.items()}
    if abs(sum(result.values()) - 1) > 0.02:
        raise ValueError("invalid_distribution")
    return result


def gate_answer(spec, answer, *, attempt=1):
    reason = "confidence_below_threshold"
    passed = False
    try:
        if answer.get("type") != spec.primitive:
            raise ValueError("answer_type_mismatch")
        if spec.primitive == "noul":
            probability = _probability(answer.get("noul", answer.get("probability")))
            probability = probability if spec.expected_value else 1 - probability
            passed = probability >= spec.minimum_probability
            reason = "condition_not_supported"
        else:
            probabilities = _distribution(answer)
            confidence = _probability(answer.get("confidence"))
            if spec.primitive == "choice":
                choice = str(answer.get("choice", ""))
                if choice not in probabilities or probabilities[choice] < max(probabilities.values()):
                    raise ValueError("choice_distribution_mismatch")
                ordered = sorted(probabilities.values(), reverse=True)
                passed = confidence >= spec.high_confidence and probabilities[choice] >= spec.minimum_probability and ordered[0] - ordered[1] >= spec.minimum_margin
                if choice == "none" and passed and not spec.allow_none:
                    return GateResult(False, "ask_user", requires_user_question=True, reason="no_supported_option")
            elif spec.primitive == "score":
                score = float(answer.get("score"))
                if not math.isfinite(score):
                    raise ValueError("invalid_score")
                supported = sum(value for key, value in probabilities.items() if float(key) >= spec.minimum_score)
                passed = confidence >= spec.high_confidence and score >= spec.minimum_score and supported >= spec.minimum_probability
                reason = "score_not_supported"
            else:
                raise ValueError("unsupported_primitive")
    except (TypeError, ValueError, OverflowError):
        reason = "invalid_judgment"
    if passed:
        persistent = spec.risk in {"persistent", "destructive", "external"}
        return GateResult(True, "show_draft" if persistent else "auto_prefill", requires_confirm=persistent, reason="supported_requires_confirm" if persistent else "supported")
    if attempt >= 3:
        return GateResult(False, "hold", requires_user_question=True, reason=reason)
    return GateResult(False, "rewrite", reason=reason)


@dataclass(frozen=True)
class DecisionContext:
    decision_key: str
    observed: dict
    explicit: dict
    options: dict | list
    graph: list | dict
    preferences: dict
    inferences: list
    history: list
    context_hash: str
    context_version: str = CONTEXT_VERSION
    policy_version: str = POLICY_VERSION
    subject_id: str = ""
    policy: dict | None = None
    long_context: bool = False

    def as_dict(self):
        result = asdict(self)
        result.pop("long_context")
        return result


def build_decision_context(*, workspace, user=None, decision_key, observed=None, explicit=None, options=None, graph=None, context_version=CONTEXT_VERSION, policy_version=POLICY_VERSION, history_limit=6, subject_id="", policy=None, lightweight=False):
    from graph.models import Memory, Preference
    from .models import DecisionAttempt, DecisionSignal

    if user is not None and workspace.owner_id != user.pk:
        raise ValueError("decision_workspace_mismatch")
    preferences = {} if lightweight else dict(Preference.objects.filter(workspace=workspace).order_by("key").values_list("key", "value")[:32])
    if not lightweight:
        from accounts.models import Profile
        from planning.models import SchedulingPreference
        profile = Profile.objects.filter(user_id=workspace.owner_id).values("timezone", "quiet_start", "quiet_end", "morning_start", "morning_end").first()
        schedule = SchedulingPreference.objects.filter(workspace=workspace).values("working_windows", "protected_windows", "minimum_focus_minutes", "weekly_focus_days").first()
        if profile:
            preferences["profile"] = profile
        if schedule:
            preferences["schedule"] = schedule
    fresh = timezone.now() - timedelta(days=90)
    signals = [] if lightweight else DecisionSignal.objects.filter(workspace=workspace, status="active", updated_at__gte=fresh).filter(
        decision_key__in=[decision_key, "coach.preference", f"preference.{decision_key}"]
    ).order_by("-updated_at")[:32]
    from .learning import fresh_inference_support
    support = fresh_inference_support([signal for signal in signals if signal.kind == "inference" and signal.source == "inferred"])
    inferences = []
    for signal in signals:
        if signal.kind == "outcome":
            continue
        if signal.kind == "preference" and signal.source == "explicit":
            if isinstance(signal.value, dict):
                for key, value in signal.value.items():
                    preferences.setdefault(key, value)
            continue
        if signal.scope_key not in {"", str(subject_id)}:
            continue
        confirmations = support.get(str(signal.pk), {})
        if signal.kind == "inference" and signal.source == "inferred" and len(confirmations) >= 3:
            inferences.append({"value": signal.value, "confidence": min(confirmations.values()), "observations": len(confirmations), "as_of": signal.last_observed_at})
    memories = [] if lightweight else list(Memory.objects.filter(workspace=workspace, status="active").filter(
        models.Q(memory_class=Memory.CLASS_STATED) | models.Q(source="confirmed_draft")
    ).order_by("-updated_at").values("content", "memory_class", "source", "confidence")[:8])
    if memories:
        inferences.extend({"memory": memory} for memory in memories)
    history_rows = DecisionAttempt.objects.filter(workspace=workspace, decision_key=decision_key)
    if subject_id:
        history_rows = history_rows.filter(subject_id=subject_id)
    else:
        history_rows = history_rows.exclude(user_action="")
    history = [] if lightweight else list(history_rows.order_by("-created_at").values("attempt", "status", "candidate", "gate", "outcome", "user_action")[:max(0, min(12, history_limit))])
    outcomes = DecisionSignal.objects.filter(workspace=workspace, decision_key=decision_key, kind="outcome", updated_at__gte=fresh)
    if lightweight:
        outcomes = outcomes.none()
    if subject_id:
        outcomes = outcomes.filter(value__subject_id=str(subject_id))
    history.extend({"user_outcome": row.value, "observed_at": row.last_observed_at} for row in outcomes.order_by("-updated_at")[:4])
    payload = bounded({
        "decision_key": decision_key, "observed": observed or {}, "explicit": explicit or {},
        "options": options if options is not None else {}, "graph": graph if graph is not None else [],
        "preferences": preferences, "inferences": inferences, "history": history,
        "context_version": context_version, "policy_version": policy_version, "subject_id": str(subject_id or ""),
        "policy": policy or {"ai_writes_require_confirmation": True, "protected_fields": sorted(PROTECTED_FIELDS)},
    }, limit=getattr(settings, "DECISION_CONTEXT_MAX_BYTES", 96000))
    return DecisionContext(**payload, context_hash=digest(payload))


def resolve_precedence(*, explicit_value=None, preference_value=None, policy_value=None, inference_value=None, model_value=None, code_default=None):
    for value in (explicit_value, preference_value, policy_value, inference_value, model_value, code_default):
        if value is not None and value != "":
            return value
    return None


def resolve_context_value(context, key, *, model_value=None, code_default=None):
    if key in context.explicit:
        return context.explicit[key]
    inference = next((row["value"][key] for row in context.inferences if isinstance(row.get("value"), dict) and key in row["value"]), None)
    return resolve_precedence(preference_value=context.preferences.get(key), policy_value=(context.policy or {}).get(key), inference_value=inference, model_value=model_value, code_default=code_default)


def answer_payload(answer):
    if isinstance(answer, dict):
        return json_value(answer)
    result = {"type": answer.type}
    for key in ("choice", "noul", "score", "confidence", "probabilities", "legend"):
        value = getattr(answer, key, None)
        if value is not None:
            result[key] = value
    return json_value(result)


def record_decision_attempt(*, context, workspace, user, spec, candidate, answers=None, gate=None, attempt=1, llm_model="", jev_model="", draft=None, outcome="", user_action="", run_id=None, questions=None, error_code="", elapsed_ms=None, actor="llm"):
    from .models import DecisionAttempt

    if workspace.owner_id != user.pk or (draft is not None and draft.workspace_id != workspace.pk):
        raise ValueError("decision_workspace_mismatch")
    if not 1 <= attempt <= 3:
        raise ValueError("decision_attempt_limit")
    gate_data = asdict(gate) if isinstance(gate, GateResult) else json_value(gate or {})
    state = context.as_dict()
    state.pop("context_hash")
    if digest(state) != context.context_hash:
        raise ValueError("decision_context_changed")
    status = {"rewrite": "rewrite", "hold": "hold", "ask_user": "hold", "auto_prefill": "accepted", "show_draft": "accepted"}.get(gate_data.get("mode"), "pending")
    row = DecisionAttempt(
        workspace=workspace, requested_by=user, decision_key=spec.key,
        run_id=run_id or uuid.uuid4(), actor=actor, subject_type="work_item" if context.subject_id else "",
        subject_id=context.subject_id or None, attempt=attempt, status=status,
        context_version=context.context_version, context_hash=context.context_hash, policy_version=context.policy_version,
        state_snapshot=context.as_dict(), candidate=bounded(candidate, 64000), answers=bounded(answers or {}, 64000),
        questions=bounded(questions or {}, 64000), gate=gate_data, outcome=outcome[:32], user_action=user_action[:32],
        llm_model=llm_model[:96], jev_model=jev_model[:96], draft=draft, error_code=error_code[:64], elapsed_ms=elapsed_ms,
    )
    if getattr(settings, "DECISION_REGISTRY_ENABLED", True):
        row.save()
    return row


def validate_candidate_ids(candidate, *, options, graph=None, allow_temp=True):
    allowed = set(str(key) for key in options) if isinstance(options, dict) else {str(row["id"]) for row in options if isinstance(row, dict) and "id" in row}
    if graph:
        allowed.update(str(row["id"]) for row in graph if isinstance(row, dict) and "id" in row)
    temps = set()

    def walk(value):
        if isinstance(value, list):
            for row in value:
                walk(row)
        elif isinstance(value, dict):
            if value.get("temp_id"):
                ref = str(value["temp_id"])
                if not allow_temp or not ref.isascii() or not ref.replace("_", "").isalnum() or len(ref) > 41 or ref in temps:
                    raise ValueError("invalid_temp_id")
                temps.add(ref)
            for key, field in value.items():
                if key.endswith("_id") and key not in {"temp_id", "draft_id", "decomposition_id"} and field not in (None, "", "none"):
                    if str(field) not in allowed and str(field) not in temps:
                        raise ValueError("unknown_candidate_id")
                elif key == "id" and field not in (None, "") and str(field) not in allowed:
                    raise ValueError("unknown_candidate_id")
                elif isinstance(field, (list, dict)):
                    walk(field)

    walk(candidate)


@transaction.atomic
def upsert_decision_signal(*, workspace, user, decision_key, value, source, status="proposed", confidence=None, kind="inference", scope_key="", outcome="", count_observation=True):
    from graph.models import Workspace
    from .models import DecisionSignal

    if workspace.owner_id != user.pk:
        raise ValueError("decision_workspace_mismatch")
    if source not in dict(DecisionSignal.SOURCE_CHOICES) or status not in dict(DecisionSignal.STATUS_CHOICES) or kind not in {"preference", "inference", "outcome"}:
        raise ValueError("invalid_decision_signal")
    if confidence is not None:
        confidence = _probability(confidence)
    value = bounded(value, 24000)
    if not getattr(settings, "DECISION_REGISTRY_ENABLED", True):
        return None
    Workspace.objects.select_for_update().get(pk=workspace.pk, owner_id=user.pk)
    if kind == "preference" and source != "explicit" and status == "active":
        status = "proposed"
    if kind == "preference" and source == "explicit" and status == "active":
        DecisionSignal.objects.filter(workspace=workspace, decision_key=decision_key, kind=kind, scope_key=scope_key, status="active").exclude(value_hash=digest(value)).update(status="archived")
    row, created = DecisionSignal.objects.get_or_create(
        workspace=workspace, decision_key=decision_key, kind=kind, scope_key=scope_key,
        source=source, value_hash=digest(value),
        defaults={"user": user, "value": value, "confidence": confidence, "status": status, "last_observed_at": timezone.now(), "outcome": outcome},
    )
    if not created and count_observation:
        row.observations += 1
        row.confidence = confidence if confidence is not None else row.confidence
        row.last_observed_at = timezone.now()
        row.status = status
        row.outcome = outcome
        row.save(update_fields=["observations", "confidence", "last_observed_at", "status", "outcome", "updated_at"])
    return row


def run_decision_attempt(*, context, workspace, user, spec, candidate, questions=None, attempt=1, llm_model="", jev_answers=None, jev_evaluator=None, answer_key=None, outcome=""):
    from .pipeline import evaluate_candidate

    validate_candidate_ids(candidate, options=context.options, graph=context.graph)
    answers, jev_model = evaluate_candidate(context=context, candidate=candidate, questions=questions or {}, workspace=workspace, user=user, evaluator=jev_evaluator, supplied_answers=jev_answers)
    key = answer_key or next(iter(answers), "")
    gate = gate_answer(spec, answers.get(key, {}), attempt=attempt)
    row = record_decision_attempt(context=context, workspace=workspace, user=user, spec=spec, candidate=candidate, answers=answers, gate=gate, attempt=attempt, llm_model=llm_model, jev_model=jev_model, outcome=outcome)
    return {"context": context, "answers": answers, "gate": gate, "attempt": row}
