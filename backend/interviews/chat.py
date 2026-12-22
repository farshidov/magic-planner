"""Text chat with the assistant, without GPT-Live.

The same delegated model, instructions, context pack and tools as a live session; the server runs
the tool loop itself (execute_tool) and returns the model's reply. Writes still end in drafts the
user confirms. Conversation state lives at OpenAI (previous_response_id) plus our session checkpoint.
"""

from __future__ import annotations

import json
import re
import time

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from ai.quota import AI_UNAVAILABLE_CODE
from billing.ai_usage import record_usage_event

from . import history
from .models import InterviewSession
from .services import InterviewError

MAX_TOOL_ROUNDS = 6
# Only handle unmistakable requests here. A task *about* a film, a joke or a recipe is legitimate.
_DIVERSION = re.compile(
    r"(?:(?:لطفا|لطفاً|برام|یه|یک)\s+)*(?:جوک|لطیفه|داستان|شعر)(?:ی)?\s+(?:برام\s+)?(?:بگو|تعریف کن|بنویس|بخون)"
    r"|(?:tell me (?:a )?(?:joke|story)|write (?:me )?a poem|let.s just chat)"
    r"|(?:فقط )?(?:بیا )?(?:گپ بزنیم|چت کنیم)", re.IGNORECASE,
)
CHAT_NOTE = (
    "\nThis turn is a TEXT chat (no voice): write the reply the user will read, in natural Persian, "
    "at most three short sentences, no markdown lists. Tools work the same way."
)


def _usage(data: dict) -> dict:
    usage = data.get("usage") if isinstance(data, dict) else None
    if not isinstance(usage, dict):
        return {}
    out = {
        "input_tokens": usage.get("input_tokens"),
        "output_tokens": usage.get("output_tokens"),
        "cached_input_tokens": (usage.get("input_tokens_details") or {}).get("cached_tokens", 0),
        "reasoning_tokens": (usage.get("output_tokens_details") or {}).get("reasoning_tokens", 0),
        "cache_write_tokens": 0,
    }
    return {key: value for key, value in out.items() if isinstance(value, int) and value >= 0}


def _reply_text(data: dict) -> str:
    text = data.get("output_text")
    if isinstance(text, str) and text.strip():
        return text.strip()
    pieces = []
    for item in data.get("output") or []:
        if isinstance(item, dict) and item.get("type") == "message":
            for part in item.get("content") or []:
                if isinstance(part, dict) and isinstance(part.get("text"), str):
                    pieces.append(part["text"])
    return "\n".join(pieces).strip()


def chat_turn(session: InterviewSession, text: str, *, post=None) -> dict:
    """One user message → tool loop → reply. Returns reply, drafts and this turn's token totals."""
    from ai.personal_provider import PersonalProviderError, _post

    from .live import execute_tool, interview_live_context

    text = (text or "").strip()
    if not text or len(text) > 2000:
        raise InterviewError("invalid_chat_text")
    if session.state != InterviewSession.STATE_INTERVIEWING or session.expires_at <= timezone.now():
        raise InterviewError("invalid_interview_state", status=409)
    if _DIVERSION.fullmatch(text.rstrip(" !؟?.،")):
        return {"reply": "می‌تونم برای برنامه‌ریزی و پیگیری هدف‌هات کمکت کنم. چه کاری در نظر داری؟",
                "drafts": [], "usage": {"input_tokens": 0, "output_tokens": 0, "cost_microusd": 0}}
    api_key = getattr(settings, "OPENAI_API_KEY", "")
    if not api_key:
        raise InterviewError("assistant_unavailable", status=503)
    post = post or _post
    context = interview_live_context(session.workspace, session.pk)
    responses = context["delegation"]["responses"]
    previous = (session.checkpoint or {}).get("chat_previous_response_id")
    if time.time() - session.checkpoint.get("chat_previous_at", 0) > history.TTL_HOURS * 3600:
        previous = None
    chain_started = session.checkpoint["chat_previous_at"] if previous else time.time()
    payload = {
        "model": responses["model"],
        "instructions": responses["instructions"] + CHAT_NOTE,
        "tools": responses["tools"],
        "tool_choice": "auto",
        "parallel_tool_calls": False,
        "reasoning": responses["reasoning"],
        "input": [{"role": "user", "content": [{"type": "input_text", "text": text}]}],
    }
    if previous:
        payload["previous_response_id"] = previous
    drafts: list[dict] = []
    totals = {"input_tokens": 0, "output_tokens": 0, "cost_microusd": 0}
    reply = ""
    for _round in range(MAX_TOOL_ROUNDS):
        started = time.perf_counter()
        try:
            data = post(payload, api_key, 90)
        except PersonalProviderError as exc:
            record_usage_event(user=session.workspace.owner, workspace=session.workspace, provider="openai", service="llm",
                               model=payload["model"], requested_model=payload["model"], decision_key="assistant.chat",
                               status="failed", error_code=exc.code, call_duration_ms=round((time.perf_counter() - started) * 1000))
            if previous and exc.status == 400 and "previous_response_id" in payload:
                # Stored conversation expired at the provider: start a fresh thread once.
                payload.pop("previous_response_id")
                previous = None
                chain_started = time.time()
                continue
            if exc.code == AI_UNAVAILABLE_CODE:
                raise InterviewError(AI_UNAVAILABLE_CODE, status=503) from exc
            raise InterviewError("assistant_provider_error", status=502) from exc
        event = record_usage_event(
            user=session.workspace.owner, workspace=session.workspace, provider="openai", service="llm",
            model=payload["model"], requested_model=payload["model"], request_id=f"chat:{data.get('id', '')}" if data.get("id") else "",
            decision_key="assistant.chat", usage=_usage(data), usage_source="provider",
            call_duration_ms=round((time.perf_counter() - started) * 1000),
            metadata={"interview_session_id": str(session.pk)},
        )
        totals["input_tokens"] += event.input_tokens or 0
        totals["output_tokens"] += event.output_tokens or 0
        totals["cost_microusd"] += event.cost_microusd or 0
        calls = [item for item in data.get("output") or [] if isinstance(item, dict) and item.get("type") == "function_call"]
        if not calls:
            reply = _reply_text(data)
            previous = data.get("id") or previous
            break
        outputs = []
        for call in calls:
            try:
                result = execute_tool(session, name=call.get("name"), arguments=call.get("arguments") or "{}", call_id=call.get("call_id") or "")
            except InterviewError as error:
                result = {"ok": False, "error": error.code}
            if isinstance(result, dict) and isinstance(result.get("draft"), dict):
                drafts.append(result["draft"])
            outputs.append({"type": "function_call_output", "call_id": call.get("call_id"), "output": json.dumps(result, ensure_ascii=False, default=str)})
        payload = {**payload, "input": outputs, "previous_response_id": data.get("id")}
        previous = data.get("id")
    with transaction.atomic():
        current = InterviewSession.objects.select_for_update().get(pk=session.pk)
        checkpoint = dict(current.checkpoint or {})
        if (current.source_selection_revision != session.source_selection_revision
                or history.thread_id(current) != history.thread_id(session)):
            raise InterviewError("conversation_changed", status=409)
        checkpoint["chat_previous_response_id"] = previous
        checkpoint["chat_previous_at"] = chain_started
        if text not in {"پیش‌نویس را تأیید کردم و ذخیره شد.", "پیش‌نویس را رد کردم و بسته شد. چیزی ذخیره نشد."}:
            history.record(current, "user", text)
            history.record(current, "assistant", reply)
        # A choice belongs to the turn that showed it. Keep only a newly asked question.
        if current.current_question == session.current_question or drafts:
            current.current_question = None
        current.checkpoint = checkpoint
        current.save(update_fields=["checkpoint", "current_question", "updated_at"])
    fallback = "پیش‌نویس آماده است. بررسی‌اش می‌کنی؟" if drafts else "پاسخ کامل نشد. می‌تونی کوتاه‌تر بگی؟"
    return {"reply": reply or fallback, "drafts": drafts, "usage": totals}
