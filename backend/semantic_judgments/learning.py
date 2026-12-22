from __future__ import annotations

from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .models import DecisionAttempt, DecisionSignal
from .registry import _probability, bounded, digest, upsert_decision_signal


def _compact(value):
    if isinstance(value, dict):
        return {key: _compact(field) for key, field in value.items() if not key.startswith('_') and key not in {'messages', 'assistant_content'}}
    if isinstance(value, list):
        return [_compact(row) for row in value[:8]]
    return value[:300] if isinstance(value, str) else value


def _supported_confidence(specs, answers):
    probabilities = []
    try:
        for key, spec in specs.items():
            answer = answers[key]
            if answer.get("type") != spec.primitive:
                return None
            if spec.primitive == "noul":
                probability = _probability(answer["noul"])
                probabilities.append(probability if spec.expected_value else 1 - probability)
            else:
                probabilities.append(_probability(answer["confidence"]))
                distribution = answer["probabilities"]
                if spec.primitive == "choice":
                    probabilities.append(_probability(distribution[answer["choice"]]))
                elif spec.primitive == "score":
                    probabilities.append(_probability(sum(value for level, value in distribution.items() if float(level) >= spec.minimum_score)))
                else:
                    return None
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    return min(probabilities) if probabilities else None


def _substantive(value):
    metadata = {"action", "confidence", "reason", "reasoning", "rationale", "needs_confirm", "source", "reply"}
    if isinstance(value, dict):
        return any(not key.startswith("_") and key not in metadata and _substantive(field) for key, field in value.items())
    if isinstance(value, list):
        return any(_substantive(field) for field in value)
    return bool(value.strip()) if isinstance(value, str) else True


def fresh_inference_support(signals):
    by_id = {str(signal.pk): signal for signal in signals}
    support = {key: {} for key in by_id}
    if not by_id:
        return support
    rows = list(DecisionAttempt.objects.filter(
        workspace_id__in={signal.workspace_id for signal in signals},
        gate__inference_signal__id__in=list(by_id),
        user_action__in=["accept", "edit", "reject"],
        updated_at__gte=timezone.now() - timedelta(days=90),
    ).order_by("-updated_at", "-pk").values("run_id", "subject_id", "decision_key", "workspace_id", "gate", "user_action", "jev_model")[:4096])
    for row in reversed(rows):
        reference = row["gate"].get("inference_signal", {})
        signal_id = str(reference.get("id", ""))
        signal = by_id.get(signal_id)
        if signal is None or row["workspace_id"] != signal.workspace_id or row["decision_key"] != signal.decision_key or reference.get("value_hash") != signal.value_hash:
            continue
        if row["user_action"] in {"edit", "reject"}:
            support[signal_id].clear()
        elif row["subject_id"] and str(row["subject_id"]) == signal.scope_key and row["jev_model"] and row["gate"].get("accepted") and reference.get("qualified"):
            confidence = reference.get("confidence")
            if isinstance(confidence, (int, float)) and 0.85 <= confidence <= 1:
                support[signal_id][str(row["run_id"])] = confidence
    return support


def record_candidate_inference(*, workspace, user, context, attempt, specs):
    if not getattr(settings, "DECISION_REGISTRY_ENABLED", True):
        return
    try:
        value = bounded(attempt.candidate, 24000)
    except ValueError:
        return
    if not _substantive(value):
        return
    confidence = _supported_confidence(specs, attempt.answers)
    signal = upsert_decision_signal(
        workspace=workspace, user=user, decision_key=context.decision_key, value=value,
        source="inferred", status="proposed", kind="inference", confidence=confidence,
        scope_key=str(context.subject_id or attempt.run_id), count_observation=False,
    )
    attempt.gate = {**attempt.gate, "inference_signal": {
        "id": str(signal.pk), "value_hash": signal.value_hash, "confidence": confidence,
        "qualified": bool(context.subject_id and attempt.jev_model and attempt.gate.get("accepted") and confidence is not None and confidence >= 0.85),
    }}
    attempt.save(update_fields=["gate"])


def _refresh_inference(attempt, *, action):
    reference = attempt.gate.get("inference_signal", {})
    if not reference:
        return
    signal = DecisionSignal.objects.select_for_update().filter(
        pk=reference.get("id"), workspace=attempt.workspace, decision_key=attempt.decision_key,
        kind="inference", source="inferred", value_hash=reference.get("value_hash"),
    ).first()
    if signal is None:
        return
    confirmations = fresh_inference_support([signal])[str(signal.pk)]
    signal.observations = len(confirmations)
    if confirmations:
        signal.confidence = min(confirmations.values())
    signal.status = "archived" if action in {"edit", "reject"} else "active" if len(confirmations) >= 3 else "proposed"
    signal.outcome = action
    signal.last_observed_at = timezone.now()
    signal.save(update_fields=["observations", "confidence", "status", "outcome", "last_observed_at", "updated_at"])


@transaction.atomic
def record_draft_outcome(draft, *, action, accepted=None):
    if action not in {"accept", "edit", "reject"}:
        raise ValueError("invalid_decision_outcome")
    if not getattr(settings, "DECISION_REGISTRY_ENABLED", True):
        return
    from graph.models import Workspace
    Workspace.objects.select_for_update().get(pk=draft.workspace_id, owner_id=draft.workspace.owner_id)
    rows = DecisionAttempt.objects.select_for_update().filter(workspace=draft.workspace, draft=draft)
    if rows.filter(user_action__in=["accept", "edit", "reject"]).exists():
        return
    rows.update(outcome=f"user_{action}", user_action=action, updated_at=timezone.now())
    for attempt in rows:
        _refresh_inference(attempt, action=action)
    latest = rows.order_by("-created_at").first()
    proposed = _compact(draft.payload) if isinstance(draft.payload, dict) else {}
    value = {
        "proposed": proposed, "accepted": _compact(accepted), "action": action,
        "proposed_hash": digest(draft.payload), "accepted_hash": digest(accepted),
        "subject_id": str(latest.subject_id) if latest and latest.subject_id else "",
    }
    try:
        bounded(value, 24000)
    except ValueError:
        value.pop("proposed")
        value.pop("accepted")
    upsert_decision_signal(
        workspace=draft.workspace, user=draft.workspace.owner, decision_key=latest.decision_key if latest else f"draft.{draft.kind}",
        value=value,
        source=DecisionSignal.SOURCE_EXPLICIT, status=DecisionSignal.STATUS_PROPOSED,
        confidence=1.0, kind="outcome", scope_key=str(draft.pk), outcome=action, count_observation=False,
    )
