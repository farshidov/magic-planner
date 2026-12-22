"""Field catalog: themes, priorities and statuses shared by the API and the assistant."""

from __future__ import annotations

# Tasks.Importance / Tasks.Urgency (sheet typo Improtance). High/Low only.
IMP_URG_HIGH = 3
IMP_URG_LOW = 1

THEMES = [
    "ثروت آفرینی",
    "رشد (تخصص)",
    "روابط",
    "آسایش",
    "سلامت",
]

PRIORITY_CRITICAL = "critical"
PRIORITY_HIGH = "high"
PRIORITY_MEDIUM = "medium"
PRIORITY_LOW = "low"

PRIORITIES = [
    (PRIORITY_CRITICAL, "بحرانی"),
    (PRIORITY_HIGH, "زیاد"),
    (PRIORITY_MEDIUM, "متوسط"),
    (PRIORITY_LOW, "کم"),
]

# Sheet OKRs.Status — stored on key_result as okr_status.
KR_STATUSES = [
    ("active", "فعال"),
    ("achieved_early", "زودتر تمام شد"),
    ("superseded", "جایگزین شد"),
    ("dropped", "کنار گذاشته شده"),
]

# Sheet Tasks.Status → WorkItem.status
TASK_STATUSES = [
    ("not_started", "شروع نشده"),
    ("in_progress", "در حال انجام"),
    ("done", "انجام شده"),
    ("dropped", "کنار گذاشته شده"),
]

IMP_URG_CHOICES = [
    (IMP_URG_HIGH, "زیاد"),
    (IMP_URG_LOW, "کم"),
]

DEFAULT_TASK_IMPORTANCE = IMP_URG_LOW
DEFAULT_TASK_URGENCY = IMP_URG_LOW
DEFAULT_INITIATIVE_PRIORITY = PRIORITY_MEDIUM
DEFAULT_KR_STATUS = "active"
DEFAULT_VOICE = "marin"
DEFAULT_THINKING = "low"

VOICES = [
    "marin",
    "cedar",
    "coral",
    "sage",
    "alloy",
    "ash",
    "ballad",
    "echo",
    "shimmer",
    "verse",
]
# Reasoning effort for the assistant's delegated model (the Responses "brain").
THINKING = ["low", "medium", "high", "xhigh"]


# Only the fast tier is selectable for now; terra and sol show as "coming soon".
ASSISTANT_ENABLED_TIERS = {"easy"}


def assistant_models() -> list[dict]:
    """The three model tiers the user can pick for the assistant, with list prices per 1M tokens."""
    from django.conf import settings

    from billing.ai_pricing import pricing_catalog

    rates = pricing_catalog().get("models", {})
    rows = []
    for tier, setting, default, label in (
        ("easy", "OPENAI_LLM_MODEL_EASY", "gpt-6-luna", "سریع و ارزان"),
        ("medium", "OPENAI_LLM_MODEL_MEDIUM", "gpt-6.1-terra", "متعادل"),
        ("hard", "OPENAI_LLM_MODEL_HARD", "gpt-6.1-sol", "دقیق‌تر"),
    ):
        model = getattr(settings, setting, "") or default
        rate = rates.get(model, {})
        rows.append({"tier": tier, "model": model, "label": label, "enabled": tier in ASSISTANT_ENABLED_TIERS,
                     "input_per_1m": rate.get("input"), "output_per_1m": rate.get("output"), "cached_per_1m": rate.get("cached_input")})
    return rows


def default_assistant_model() -> str:
    from django.conf import settings

    return getattr(settings, "INTERVIEW_DELEGATE_MODEL", "") or getattr(settings, "OPENAI_LLM_MODEL_EASY", "") or "gpt-6-luna"

MEMORY_CONTENT_MAX = 500

# Mutable columns by entity (sheet tabs).
MUTABLE = {
    "objective": ["title", "start_on", "end_on"],
    "key_result": ["title", "theme", "metric_target", "metric_current", "okr_status", "body"],
    "initiative": ["title", "priority", "due_on", "metric_target", "metric_current", "metric_unit", "body"],
    "task": ["title", "importance", "urgency", "status", "due_on", "body", "metric_target", "metric_current", "metric_unit"],
}


def public_catalog() -> dict:
    return {
        "themes": THEMES,
        "priorities": [{"value": v, "label": lab} for v, lab in PRIORITIES],
        "kr_statuses": [{"value": v, "label": lab} for v, lab in KR_STATUSES],
        "task_statuses": [{"value": v, "label": lab} for v, lab in TASK_STATUSES],
        "importance": [{"value": v, "label": lab} for v, lab in IMP_URG_CHOICES],
        "urgency": [{"value": v, "label": lab} for v, lab in IMP_URG_CHOICES],
        "defaults": {
            "importance": DEFAULT_TASK_IMPORTANCE,
            "urgency": DEFAULT_TASK_URGENCY,
            "priority": DEFAULT_INITIATIVE_PRIORITY,
            "okr_status": DEFAULT_KR_STATUS,
            "voice": DEFAULT_VOICE,
            "thinking": DEFAULT_THINKING,
        },
        "voices": VOICES,
        "thinking": THINKING,
        "mutable": MUTABLE,
        "no_importance_urgency": ["objective", "key_result"],
    }
