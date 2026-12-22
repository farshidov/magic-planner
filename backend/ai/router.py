from __future__ import annotations

from dataclasses import dataclass

from django.conf import settings


TIERS = ("easy", "medium", "hard")


@dataclass(frozen=True)
class ModelChoice:
    requested_tier: str
    selected_tier: str
    model: str
    capped: bool = False


def _tier_index(tier: str) -> int:
    try:
        return TIERS.index(tier)
    except ValueError:
        return 0


def choose_model(tier: str = "easy", *, attempt: int = 1) -> ModelChoice:
    requested = tier if tier in TIERS else "easy"
    if attempt >= 2 and requested == "easy":
        requested = "medium"
    max_tier = getattr(settings, "OPENAI_LLM_MAX_TIER", "medium")
    if max_tier not in TIERS:
        max_tier = "medium"
    selected = TIERS[min(_tier_index(requested), _tier_index(max_tier))]
    model = {
        "easy": getattr(settings, "OPENAI_LLM_MODEL_EASY", "gpt-6-luna"),
        "medium": getattr(settings, "OPENAI_LLM_MODEL_MEDIUM", "gpt-6.1-terra"),
        "hard": getattr(settings, "OPENAI_LLM_MODEL_HARD", "gpt-6.1-sol"),
    }[selected]
    return ModelChoice(
        requested_tier=tier if tier in TIERS else "easy",
        selected_tier=selected,
        model=model,
        capped=selected != requested,
    )
