"""Versioned, code-owned policy for personal task automation."""

from __future__ import annotations

from dataclasses import dataclass


POLICY_VERSION = "personal_automation_v1"
RISK_LOW = "low"
RISK_MEDIUM = "medium"
RISK_HIGH = "high"

# Only fields represented by the WorkItem domain serializer can be proposed.
# Ownership, ids, timestamps, auth, billing and feature flags never enter this map.
FIELD_RISK = {
    "primary_context_id": RISK_LOW,
    "related_context_ids": RISK_LOW,
    "task_pattern_id": RISK_LOW,
    "theme": RISK_LOW,
    "body": RISK_LOW,
    "importance": RISK_MEDIUM,
    "urgency": RISK_MEDIUM,
    "estimated_minutes": RISK_MEDIUM,
    "due_on": RISK_MEDIUM,
    "planned_on": RISK_MEDIUM,
    "schedule_start_time": RISK_MEDIUM,
    "schedule_duration_minutes": RISK_MEDIUM,
    "remind_basis": RISK_MEDIUM,
    "defer_on": RISK_MEDIUM,
    "remind_time": RISK_MEDIUM,
    "recurrence": RISK_MEDIUM,
    "priority": RISK_MEDIUM,
    "metric_target": RISK_HIGH,
    "metric_current": RISK_HIGH,
    "metric_unit": RISK_HIGH,
    "status": RISK_HIGH,
    "parent_id": RISK_HIGH,
    "title": RISK_HIGH,
    "okr_status": RISK_HIGH,
    "user_pin_rank": RISK_HIGH,
}

THRESHOLDS = {
    RISK_LOW: {"choice_probability": 0.90, "choice_margin": 0.20, "support": 0.95, "contradiction": 0.05},
    RISK_MEDIUM: {"choice_probability": 0.95, "choice_margin": 0.25, "support": 0.98, "contradiction": 0.02},
    RISK_HIGH: {"choice_probability": 0.99, "choice_margin": 0.40, "support": 0.995, "contradiction": 0.005},
}


@dataclass(frozen=True)
class GateDecision:
    accepted: bool
    reason: str


def can_write_field(field: str) -> bool:
    return field in FIELD_RISK


def validate_probability(value) -> float:
    import math

    number = float(value)
    if not math.isfinite(number) or not 0 <= number <= 1:
        raise ValueError("invalid_probability")
    return number


def gate_choice(answer: dict, *, risk: str) -> GateDecision:
    """Require a valid Jev Choice distribution and per-risk probability/margin."""
    try:
        if answer.get("type") != "choice":
            return GateDecision(False, "invalid_judgment")
        probabilities = answer.get("probabilities")
        if not isinstance(probabilities, dict) or len(probabilities) < 2:
            return GateDecision(False, "missing_distribution")
        parsed = {str(key): validate_probability(prob) for key, prob in probabilities.items()}
        if abs(sum(parsed.values()) - 1.0) > 0.02:
            return GateDecision(False, "invalid_distribution")
        choice = str(answer.get("choice", ""))
        if choice not in parsed or parsed[choice] != max(parsed.values()):
            return GateDecision(False, "choice_distribution_mismatch")
        ordered = sorted(parsed.values(), reverse=True)
        threshold = THRESHOLDS[risk]
        confidence = validate_probability(answer.get("confidence"))
        if confidence < threshold["choice_probability"] or parsed[choice] < threshold["choice_probability"]:
            return GateDecision(False, "confidence_below_threshold")
        if ordered[0] - ordered[1] < threshold["choice_margin"]:
            return GateDecision(False, "margin_below_threshold")
        return GateDecision(True, "supported")
    except (TypeError, ValueError, OverflowError, KeyError):
        return GateDecision(False, "invalid_judgment")


def gate_noul(answer: dict, *, risk: str, expected: bool) -> GateDecision:
    try:
        if answer.get("type") != "noul":
            return GateDecision(False, "invalid_judgment")
        probability = validate_probability(answer.get("probability", answer.get("noul")))
        if not expected:
            probability = 1 - probability
        threshold = THRESHOLDS[risk]
        if probability < threshold["support"]:
            return GateDecision(False, "evidence_not_supported")
        # Contradiction is an independent question. A missing answer fails closed.
        contradiction = answer.get("contradiction_probability")
        if contradiction is not None and validate_probability(contradiction) > threshold["contradiction"]:
            return GateDecision(False, "evidence_conflict")
        return GateDecision(True, "supported")
    except (TypeError, ValueError, OverflowError, KeyError):
        return GateDecision(False, "invalid_judgment")


def risk_for_batch(operations: list[dict]) -> str:
    ranks = {RISK_LOW: 0, RISK_MEDIUM: 1, RISK_HIGH: 2}
    values = [FIELD_RISK.get(field, RISK_HIGH) for op in operations for field in (op.get("changes") or {})]
    return max(values or [RISK_HIGH], key=lambda risk: ranks[risk])
