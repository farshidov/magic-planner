"""AI proposes; code writes. Fail closed. No API key required for deterministic fallback."""

from __future__ import annotations

import json
import re

from datetime import date

from django.conf import settings

from ai.router import choose_model
from billing.ai_usage import record_usage_event

from .dates import parse_persian_dates, local_today
from .defaults import apply_level_defaults, coerce_date, proposal_defaults_for_task
from .models import WorkItem
from .packs import should_coach


def classify_capture(
    title: str,
    *,
    focus_id: str | None = None,
    focus_title: str | None = None,
    transcript: str | None = None,
    due_on: date | str | None = None,
    planned_on: date | str | None = None,
    personal_dates: bool = False,
    decision_trace: dict | None = None,
) -> dict:
    """Voice/text → proposed card. Always cream-confirm in v1.

    Due: NLP in the title (امروز/فردا/…) wins, else an explicit calendar
    ``due_on``, else Tehran today.
    """
    raw = (transcript or title or "").strip()
    cleaned, nlp_due = parse_persian_dates(raw, local_today())
    pinned = coerce_date(due_on) if due_on else None
    chosen = nlp_due or pinned or local_today()
    if decision_trace is not None:
        decision_trace.update(due_on=chosen.isoformat(), date_source="text" if nlp_due else "calendar" if pinned else "default")
    proposed = {
        "title": cleaned or raw,
        "body": "",
        "parent_id": focus_id,
        **proposal_defaults_for_task(chore=False),
        "due_on": chosen.isoformat(),
        "confidence": "low",
        "needs_confirm": True,
        "reason": "",
    }
    if focus_id:
        if focus_title:
            proposed["reason"] = f"زیر «{focus_title.strip()}» ثبت می‌شود."
        else:
            proposed["reason"] = "زیر همان موردی که باز کردید ثبت می‌شود."
    enriched = proposed
    blob = {
        k: enriched.get(k)
        for k in (
            "title",
            "okr_level",
            "importance",
            "urgency",
            "status",
            "due_on",
            "priority",
            "theme",
            "is_project",
            "body",
        )
    }
    blob["okr_level"] = blob.get("okr_level") or WorkItem.OKR_TASK
    blob = apply_level_defaults(blob)
    for k, v in blob.items():
        enriched[k] = v.isoformat() if hasattr(v, "isoformat") else v
    if (blob.get("okr_level") or WorkItem.OKR_TASK) == WorkItem.OKR_TASK:
        enriched["due_on"] = chosen.isoformat()
    if personal_dates:
        from .dates import parse_personal_dates
        personal_title, text_plan, text_deadline = parse_personal_dates(raw, local_today())
        plan_pin = coerce_date(planned_on) if planned_on else None
        # Explicit deadline language stays a deadline. Otherwise a calendar day
        # denotes the intention to work, never a fabricated due date.
        deadline_language = bool(re.search(r'سررسید|تحویل|مهلت|ددلاین|deadline|due\b|(?:تا|حداکثر)\s+(?:امروز|فردا|پس.?فردا|هفته)', raw, re.I))
        deadline = text_deadline or pinned or (nlp_due if deadline_language else None)
        intention = text_plan or (nlp_due if not deadline_language else None) or plan_pin or local_today()
        enriched['title'] = personal_title
        enriched['due_on'] = deadline.isoformat() if deadline else None
        enriched['planned_on'] = intention.isoformat()
        if decision_trace is not None:
            decision_trace.update(due_on=enriched['due_on'], planned_on=enriched['planned_on'], date_source='explicit_deadline' if deadline else 'planned')
    enriched["needs_confirm"] = True
    return enriched


def coach_high_level(
    title: str,
    *,
    okr_level: str | None = None,
    is_project: bool = False,
    workspace=None,
) -> dict:
    if not should_coach(okr_level=okr_level, is_project=is_project):
        return {"error": "coach_not_applicable"}

    if okr_level == WorkItem.OKR_OBJECTIVE:
        questions = [
            "این یک نتیجه برای این فصل است یا یک پروژه/کار؟",
            "«تمام‌شدن» این هدف در یک جمله چه شکلی است؟",
        ]
    elif okr_level == WorkItem.OKR_KEY_RESULT:
        questions = [
            "چطور اندازه می‌گیرید؟ عدد و واحد را بگویید.",
            "اگر عدد ندارید، بهتر است این را یک ابتکار عمل بنامیم؟",
        ]
    else:
        questions = [
            "این یک پیامد چندمرحله‌ای (پروژه) است یا فقط یک کار بعدی؟",
        ]

    result = {
        "title": title,
        "suggested_title": title,
        "okr_level": okr_level,
        "is_project": is_project and okr_level != WorkItem.OKR_KEY_RESULT,
        "questions": questions,
        "reasoning": questions[0],
        "needs_confirm": True,
    }
    llm = _maybe_llm_coach(title, okr_level, is_project, workspace=workspace)
    if llm:
        result.update(llm)
        result["needs_confirm"] = True
    return result


_FA_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def parse_metric_speech(text: str) -> float | None:
    t = (text or "").translate(_FA_DIGITS)
    m = re.search(r"(?:فعلی|current)?\s*([0-9]+(?:[.,][0-9]+)?)", t, re.I)
    if not m:
        return None
    return float(m.group(1).replace(",", "."))


def _maybe_llm_coach(title: str, okr_level, is_project, *, workspace=None) -> dict | None:
    if not getattr(settings, "OPENAI_API_KEY", ""):
        return None
    try:
        if workspace is not None:
            from ai.proposals import propose_json
            from .attach_llm import complete_json_result
            return propose_json(
                workspace=workspace, decision_key="coach_high_level",
                observed={"title": title, "okr_level": okr_level, "is_project": is_project},
                explicit={"title": title, "okr_level": okr_level},
                messages=[{"role": "system", "content": "You are a skeptical OKR coach. Reply with a JSON object containing suggested_title and reasoning in Persian. Preserve the user's intent; do not invent dates, actual progress, status or identifiers."}],
                validator=lambda data: {"suggested_title": str(data.get("suggested_title") or title)[:300], "reasoning": str(data.get("reasoning") or "")[:800]},
                llm=complete_json_result, effort="low",
            )
        prompt = (
            "You are a skeptical OKR/GTD coach. Reply JSON: "
            "{suggested_title, reasoning} in Persian. "
            f"Role: okr_level={okr_level} is_project={is_project} title={title}"
        )
        result = _llm_json(prompt)
        if not result:
            return None
        return json.loads(result["text"])
    except Exception:
        return None


def _llm_json(prompt: str) -> dict | None:
    from .attach_llm import AttachLLMError, complete_json

    try:
        result = complete_json(
            model=choose_model("easy").model,
            effort="low",
            messages=[{"role": "user", "content": prompt}],
            return_result=True,
        )
        if hasattr(result, "text"):
            usage = dict(result.usage or {})
            return {
                "text": result.text,
                "model": result.model,
                "request_id": result.request_id,
                "usage": usage,
            }
        return {"text": str(result), "model": choose_model("easy").model, "request_id": "", "usage": {}}
    except AttachLLMError:
        return None
