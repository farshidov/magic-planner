from __future__ import annotations

import json
import logging
import time
import uuid
from dataclasses import asdict, dataclass

from django.conf import settings

from ai.router import choose_model
from .registry import DecisionSpec, GateResult, answer_payload, bounded, digest, gate_answer, record_decision_attempt, resolve_context_value, validate_candidate_ids

logger = logging.getLogger(__name__)


def serialize_questions(questions):
    return {
        key: value.model_dump(mode="json", exclude_none=True) if hasattr(value, "model_dump") else value
        for key, value in questions.items()
    }


def evaluate_candidate(*, context, candidate, questions, workspace, user, evaluator=None, supplied_answers=None, correlation_id=""):
    if supplied_answers is not None:
        return {key: answer_payload(value) for key, value in supplied_answers.items()}, ""
    from billing.ai_usage import record_usage_event
    from .client import evaluate_state

    state = {**context.as_dict(), "candidate": candidate}
    from ai.runtime import usage_scope
    with usage_scope(workspace=workspace, user=user, decision_key=context.decision_key, correlation_id=correlation_id or context.context_hash):
        response = (evaluator or evaluate_state)(state, questions, long_context=None)
    answers = getattr(response, "answers", response)
    model = str(getattr(response, "model", "") or settings.TYPESAFE_MODEL)
    usage = getattr(response, "usage", None)
    if usage is not None:
        usage = usage if isinstance(usage, dict) else {key: getattr(usage, key, None) for key in ("input_tokens", "output_tokens")}
    if evaluator is not None and usage is not None:
        record_usage_event(
            user=user, workspace=workspace, provider="typesafe", service="jev", model=model,
            requested_model=settings.TYPESAFE_MODEL, request_id=f"decision-jev:{uuid.uuid4()}",
            decision_key=context.decision_key, usage=usage,
        )
    return {key: answer_payload(value) for key, value in answers.items()}, model


def clarification(context):
    if "parent" in context.decision_key or "attach" in context.decision_key or "goal_suggestion" in context.decision_key:
        return "این کار را به کدام مسیر وصل کنیم؟ یکی از گزینه‌های موجود را انتخاب کنید یا بدون والد بگذارید."
    if "memory" in context.decision_key or "preference" in context.decision_key:
        return "این مورد فقط برای همین بار است یا می‌خواهید برای دفعات بعد هم به خاطر بسپارم؟"
    if "decomposition" in context.decision_key or "breakdown" in context.decision_key:
        return "کدام بخش پیشنهاد با منظورتان سازگار نیست؟ نتیجهٔ مشخص موردنظرتان را بگویید."
    return "کدام گزینه با منظورتان سازگار است؟ بخش نامطمئن پیشنهاد را انتخاب یا اصلاح کنید."


def feedback_distribution(answer):
    if answer.get("type") == "noul":
        probability = answer.get("noul")
        return {"true": probability, "false": 1 - probability} if isinstance(probability, (int, float)) else {}
    return answer.get("probabilities", {})


def feedback_choice(answer):
    distribution = feedback_distribution(answer)
    return max(distribution, key=distribution.get) if distribution else None


def validate_explicit_fields(context, candidate):
    for field in ("due_on", "start_on", "end_on", "status", "metric_current", "parent_id"):
        if field in context.explicit and field in candidate and candidate[field] != resolve_context_value(context, field):
            raise ValueError(f"explicit_value_conflict:{field}")


@dataclass
class PipelineResult:
    candidate: dict
    initial_candidate: dict
    mode: str
    attempts: list
    question: str = ""
    candidate_attempt: int | None = None
    initial_candidate_attempt: int | None = None

    def public_summary(self, *, select_initial=False):
        row = self.attempts[-1]
        selected_number = self.initial_candidate_attempt if select_initial and self.initial_candidate else self.candidate_attempt
        selected = next((attempt for attempt in self.attempts if attempt.attempt == selected_number), None)
        candidate = self.initial_candidate if select_initial and self.initial_candidate else self.candidate
        return {
            "run_id": str(row.run_id), "attempt_count": len(self.attempts), "mode": self.mode,
            "code_blocked": not bool(candidate), "selected_attempt": selected_number,
            "latest_attempt": row.attempt, "selected_candidate_hash": digest(candidate),
            "shadow": bool(row.gate.get("shadow")), "options": row.state_snapshot.get("options", {}),
            "judgments": selected.answers if selected else {}, "blocker": row.gate.get("reason", ""),
            "attempts": [{"attempt": attempt.attempt, "llm_model": attempt.llm_model, "jev_model": attempt.jev_model,
                          "elapsed_ms": attempt.elapsed_ms, "mode": attempt.gate.get("mode"),
                          "blocker": attempt.gate.get("reason", ""), "judgments": attempt.answers,
                          "questions": attempt.questions} for attempt in self.attempts],
            "clarification_question": self.question,
        }


def run_pipeline(*, context, workspace, user, specs, candidate_factory, questions_factory, validator, evaluator=None, tier="easy", shadow=False, jev_enabled=True, reserve_attempt=None, run_id=None, correlation_id=""):
    if not specs:
        raise ValueError("decision_specs_required")
    run_id = run_id or uuid.uuid4()
    attempts = []
    feedback = []
    initial_candidate = None
    candidate = {}
    last_valid_candidate = {}
    candidate_attempt = None
    initial_candidate_attempt = None
    mode = "hold"
    question = ""
    for number in range(1, 4):
        started = time.monotonic()
        choice = choose_model(tier, attempt=number)
        candidate = {}
        answers = {}
        questions = {}
        jev_model = ""
        error_code = ""
        results = {}
        try:
            if reserve_attempt is not None and not reserve_attempt():
                raise RuntimeError("decision_usage_limit")
            candidate = bounded(candidate_factory(context=context, model=choice.model, attempt=number, feedback=feedback), 64000)
            if not isinstance(candidate, dict):
                raise ValueError("candidate_object_required")
            validate_candidate_ids(candidate, options=context.options, graph=context.graph)
            validate_explicit_fields(context, candidate)
            candidate = validator(candidate)
            validate_candidate_ids(candidate, options=context.options, graph=context.graph)
            validate_explicit_fields(context, candidate)
            last_valid_candidate = candidate
            candidate_attempt = number
            if initial_candidate is None:
                initial_candidate = candidate
                initial_candidate_attempt = number
            if jev_enabled:
                questions = questions_factory(candidate)
                if set(questions) != set(specs):
                    raise ValueError("question_spec_mismatch")
                answers, jev_model = evaluate_candidate(context=context, candidate=candidate, questions=questions, workspace=workspace, user=user, evaluator=evaluator, correlation_id=correlation_id or str(run_id))
                results = {key: gate_answer(spec, answers.get(key, {}), attempt=number) for key, spec in specs.items()}
                for key, spec in specs.items():
                    if spec.choice_field and results[key].accepted and str(answers.get(key, {}).get("choice")) != str(candidate.get(spec.choice_field)):
                        results[key] = GateResult(False, "hold" if number == 3 else "rewrite", requires_user_question=number == 3, reason="candidate_choice_conflict")
                if all(result.accepted for result in results.values()):
                    mode = "show_draft" if any(result.requires_confirm for result in results.values()) else "auto_prefill"
                elif any(result.mode == "ask_user" for result in results.values()):
                    mode = "ask_user"
                else:
                    mode = "hold" if number == 3 else "rewrite"
            else:
                mode = "show_draft"
        except Exception as exc:
            error_code = str(exc)[:64] if isinstance(exc, (ValueError, RuntimeError)) else "provider_error"
            mode = "hold" if number == 3 or error_code in {"decision_usage_limit", "provider_error"} else "rewrite"
            logger.info("decision_attempt_blocked", extra={"decision_key": context.decision_key, "error_code": error_code})
        if mode in {"hold", "ask_user"}:
            question = clarification(context)
        reason = error_code or next((result.reason for result in results.values() if not result.accepted), "jev_shadow_disabled" if not jev_enabled else "supported_requires_confirm")
        gate = {
            "mode": mode, "accepted": mode in {"show_draft", "auto_prefill"},
            "requires_confirm": any(spec.risk != "reversible" for spec in specs.values()),
            "requires_user_question": bool(question), "reason": reason, "shadow": shadow,
            "judgments": {key: asdict(result) for key, result in results.items()},
            "clarification_question": question,
            "correlation_id": correlation_id or str(run_id),
        }
        actual_model = getattr(candidate_factory, "actual_model", choice.model)
        actual_model = actual_model if isinstance(actual_model, str) else choice.model
        row = record_decision_attempt(
            context=context, workspace=workspace, user=user, spec=DecisionSpec(context.decision_key), candidate=candidate,
            answers=answers, gate=gate, attempt=number, llm_model=actual_model, jev_model=jev_model,
            run_id=run_id, questions=serialize_questions(questions), error_code=error_code,
            elapsed_ms=min(2147483647, round((time.monotonic() - started) * 1000)),
        )
        attempts.append(row)
        feedback = [
            {
                "decision_key": spec.key,
                "top_choice": feedback_choice(answers.get(key, {})),
                "probabilities": feedback_distribution(answers.get(key, {})),
                "validation_error": error_code or (results[key].reason if key in results and not results[key].accepted else ""),
            }
            for key, spec in specs.items()
        ]
        if mode != "rewrite":
            break
    selected_number = initial_candidate_attempt if shadow else candidate_attempt
    selected = next((row for row in attempts if row.attempt == selected_number), None)
    if selected is not None:
        from .learning import record_candidate_inference
        record_candidate_inference(workspace=workspace, user=user, context=context, attempt=selected, specs=specs)
    return PipelineResult(candidate=last_valid_candidate, initial_candidate=initial_candidate or {}, mode=mode, attempts=attempts, question=question, candidate_attempt=candidate_attempt, initial_candidate_attempt=initial_candidate_attempt)
