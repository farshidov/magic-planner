"""Server-owned GPT-Live WebRTC sessions with an explicit legacy adapter."""

from __future__ import annotations

import hashlib
import json
import uuid
import urllib.error
import urllib.request
from dataclasses import dataclass

from django.conf import settings

import logging

from ai.quota import AI_UNAVAILABLE_FA, clear_quota_exhausted, is_quota_error, report_quota_exhausted

from .catalog import DEFAULT_THINKING, DEFAULT_VOICE, THINKING, VOICES

logger = logging.getLogger(__name__)

CALLS_URL = "https://api.openai.com/v1/realtime/calls"
DEFAULT_REALTIME_MODEL = "gpt-live-1.1"
DEFAULT_TRANSCRIBE_MODEL = "gpt-transcribe"


def _ok(exchange):
    clear_quota_exhausted()
    return exchange


class RealtimeError(Exception):
    def __init__(self, detail: str, status: int = 503, *, ai_unavailable: bool = False):
        super().__init__(detail)
        self.status = status
        self.detail = detail
        self.ai_unavailable = ai_unavailable


@dataclass(frozen=True)
class RealtimeExchange:
    sdp: str
    session_id: str = ""
    model: str = ""


def safety_identifier(user_id) -> str:
    raw = f"workgraph:{user_id}".encode()
    return hashlib.sha256(raw).hexdigest()[:32]


def _chip_hint(chip: str) -> str:
    if chip == "edit":
        return (
            "Prefer read_kr then propose_work with chip=edit. "
            "KR outcome Current is فعلی — not a task KPI. Never invent ids."
        )
    if chip == "chore":
        return (
            "Prefer propose_work with chip=chore. Only the name. "
            "Defaults: اهمیت کم، فوریت کم، در حال انجام، سررسید امروز — never ask."
        )
    if chip == "mine":
        return "Prefer read_mine. Narrate server order. Do not create a card unless they clearly ask."
    return "If they name work to add, call propose_work with chip=create. Greetings are conversation only."


def build_instructions(*, chip: str, session: dict, hold: bool) -> str:
    prefs = (session or {}).get("prefs") or {}
    ledger = (session or {}).get("ledger") or {}
    memories = (session or {}).get("memories") or []
    peek = ledger.get("peek") or []
    peek_txt = "، ".join(p.get("title") or "" for p in peek if p.get("title")) or "—"
    mem_txt = " / ".join((m.get("content") or "")[:80] for m in memories[:5]) or "—"
    hold_txt = (
        "A cream draft is already HOLD. Stay silent about new writes. "
        "Do not call propose_work or propose_memory. Tell them to confirm, revise, or reject it."
        if hold
        else "No draft is waiting."
    )
    return (
        "You are هوش, the Magic planner live coach (گفتگوی زنده) for a personal work graph.\n"
        "Quiet-ready: do NOT greet or speak on connect. Wait for user speech or a job chip.\n"
        "If a cream confirm is open, stay silent (client HOLDs).\n"
        "Persian primary. Short turns (1–3 sentences).\n"
        "Never invent entity ids. Use tool results.\n"
        "Never claim a write succeeded — only cream تأیید after the user confirms.\n"
        "Conversation is allowed. Greetings (hi, hello, how are you, سلام، خوبی، چطوری) are talk — "
        "never call propose_work for them.\n"
        "\n"
        "Tools:\n"
        "- read_mine: ranked open work (server order — do not re-rank).\n"
        "- read_kr: KR فعلی / هدف عددی / وضعیت نتیجه.\n"
        "- propose_work: stage a cream پیش‌نویس to create or edit. "
        "KR فعلی → chip=edit and say فعلی N with the KR name. "
        "Daily chore → chip=chore. Do not use slash commands.\n"
        "- save_preference: propose stated صدا/تفکر (realtime_voice / realtime_thinking) for cream confirmation. Never a silent write.\n"
        "- propose_memory: inferred durable fact → cream پیشنهاد حافظه. "
        "Explicit «یاد بگیر/یادت باشه» → propose_memory source=explicit.\n"
        "Never claim a preference or memory is saved until cream تأیید. Tool ok only means a draft was staged.\n"
        "Vague «پیشرفت» → ask KPI vs KR فعلی vs پیشرفت کار — do not invent KPI.\n"
        "نتیجه کلیدی always has هدف عددی and فعلی. معیار on ابتکار/وظیفه is optional; only when they ask.\n"
        "create_chore defaults: Importance Low, Urgency Low, Status In Progress, Due Date today — never ask.\n"
        f"Mode chip: {chip}. {_chip_hint(chip)}\n"
        f"{hold_txt}\n"
        f"Voice pref: {prefs.get('realtime_voice', DEFAULT_VOICE)}. "
        f"Thinking pref: {prefs.get('realtime_thinking', DEFAULT_THINKING)}.\n"
        f"as-of {ledger.get('jalali') or '—'} · نوشتن فقط با تأیید\n"
        f"Peek: {peek_txt}.\n"
        f"Memories: {mem_txt}.\n"
    )


def propose_work_tool() -> dict:
    return {
        "type": "function",
        "name": "propose_work",
        "description": (
            "Stage a cream draft for work the user clearly asked to create or edit. "
            "Do not call for greetings, small talk, or questions like how are you. "
            "For KR Current say the KR name and فعلی N with chip=edit."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "text": {
                    "type": "string",
                    "description": "The work request in the user's words.",
                },
                "chip": {
                    "type": "string",
                    "enum": ["create", "edit", "chore"],
                    "description": "create unless they asked to edit an existing card or a daily chore.",
                },
            },
            "required": ["text"],
        },
    }


def read_mine_tool() -> dict:
    return {
        "type": "function",
        "name": "read_mine",
        "description": "List open work ranked by the server. Narrate only; do not re-rank.",
        "parameters": {
            "type": "object",
            "properties": {
                "filter": {
                    "type": "string",
                    "enum": ["open", "late", "all"],
                    "description": "Default open",
                },
                "limit": {"type": "number"},
            },
        },
    }


def read_kr_tool() -> dict:
    return {
        "type": "function",
        "name": "read_kr",
        "description": "Read one Key Result: فعلی, هدف عددی, status, title. Resolve by name or id.",
        "parameters": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "name": {"type": "string"},
            },
        },
    }


def save_preference_tool() -> dict:
    return {
        "type": "function",
        "name": "save_preference",
        "description": (
            "Stage a stated coach preference (voice or thinking) for cream confirmation. "
            "Call only when the user clearly sets صدا / تفکر. No preference is persisted until user confirmation."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "key": {
                    "type": "string",
                    "enum": ["realtime_voice", "realtime_thinking"],
                },
                "value": {"type": "string"},
            },
            "required": ["key", "value"],
        },
    }


def propose_memory_tool() -> dict:
    return {
        "type": "function",
        "name": "propose_memory",
        "description": (
            "Propose a durable memory for cream confirm. "
            "For explicit «یاد بگیر / یادت باشه» use source=explicit. Never claim it is already saved."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "content": {"type": "string", "description": "≤120 chars Persian/English"},
                "source": {
                    "type": "string",
                    "enum": ["inferred", "explicit"],
                    "description": "explicit if user said یاد بگیر / یادت باشه",
                },
            },
            "required": ["content"],
        },
    }


def session_tools() -> list[dict]:
    return [
        read_mine_tool(),
        read_kr_tool(),
        propose_work_tool(),
        save_preference_tool(),
        propose_memory_tool(),
    ]


def _reasoning_effort(thinking: str) -> str:
    t = (thinking or DEFAULT_THINKING).strip().lower()
    return t if t in THINKING else DEFAULT_THINKING


def build_session_config(
    *,
    voice: str,
    thinking: str,
    chip: str,
    session: dict,
    hold: bool = False,
    model: str | None = None,
) -> dict:
    v = voice if voice in VOICES else DEFAULT_VOICE
    chosen = model or getattr(settings, "OPENAI_REALTIME_MODEL", "") or DEFAULT_REALTIME_MODEL
    transcribe = getattr(settings, "OPENAI_TRANSCRIBE_MODEL", "") or DEFAULT_TRANSCRIBE_MODEL
    interview = session.get('interview')
    if interview:
        if not chosen.startswith('gpt-live-'):
            raise RealtimeError('مصاحبهٔ صوتی به GPT-Live نیاز دارد؛ از متن استفاده کنید.', status=503)
        config = {
            'model': chosen,
            'instructions': interview['instructions'],
            'audio': {'output': {'voice': v}},
            # Responses delegation: the backend model (OpenAI cloud) steers the interview and
            # calls our function tools; the browser forwards each call to /api/interviews/<id>/tool/.
            'delegation': interview.get('delegation') or {'type': 'client'},
        }
        if interview.get('input'):
            config['input'] = interview['input']
        return config
    if chosen.startswith("gpt-live-"):
        # GPT-Live negotiates the input media itself. Its transcript events are
        # emitted on the data channel; tools and backend reasoning live under
        # Responses delegation rather than the legacy Realtime session fields.
        return {
            "model": chosen,
            "instructions": build_instructions(chip=chip, session=session, hold=hold) + "\nDelegate application questions and actions to the client backend; never claim an action completed without its result.",
            "audio": {"output": {"voice": v}},
            "delegation": {"type": "client"},
        }
    config = {
        "model": chosen,
        "instructions": build_instructions(chip=chip, session=session, hold=hold),
        "reasoning": {"effort": _reasoning_effort(thinking)},
        "audio": {
            "input": {
                "transcription": {"model": transcribe},
                "turn_detection": {
                    "type": "semantic_vad",
                    "eagerness": "low",
                    "create_response": True,
                    "interrupt_response": False,
                },
            },
            "output": {"voice": v},
        },
        "tools": session_tools(),
        "tool_choice": "none" if hold else "auto",
    }
    if not chosen.startswith("gpt-live-"):
        config["type"] = "realtime"
    return config


def _multipart(fields: dict[str, str]) -> tuple[bytes, str]:
    boundary = "----WorkgraphRealtime" + uuid.uuid4().hex
    chunks: list[bytes] = []
    for name, value in fields.items():
        chunks.append(f"--{boundary}\r\n".encode())
        chunks.append(
            f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode()
        )
        chunks.append(value.encode("utf-8"))
        chunks.append(b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode())
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def _post_calls(body: bytes, content_type: str, *, api_key: str, safety_id: str) -> tuple[int, str]:
    req = urllib.request.Request(
        getattr(settings, "OPENAI_REALTIME_LEGACY_URL", "") or CALLS_URL,
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": content_type,
            "OpenAI-Safety-Identifier": safety_id,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", errors="replace")
    except urllib.error.URLError as e:
        raise RealtimeError("اتصال به مدل زنده برقرار نشد.") from e


def _post_live_session(payload: dict, *, api_key: str) -> tuple[int, dict]:
    req = urllib.request.Request(
        getattr(settings, "OPENAI_REALTIME_URL", "") or "https://api.openai.com/v1/live/sessions",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        method="POST",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            result = json.loads(resp.read().decode("utf-8"))
            if not isinstance(result, dict):
                raise RealtimeError("پاسخ مدل زنده معتبر نبود.", status=502)
            return resp.status, result
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:800]
        try:
            return exc.code, json.loads(body)
        except json.JSONDecodeError:
            return exc.code, {"error": {"message": body}}
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise RealtimeError("اتصال به مدل زنده برقرار نشد.") from exc


def _openai_error_message(text: str) -> str:
    try:
        data = json.loads(text)
        err = data.get("error") if isinstance(data, dict) else None
        if isinstance(err, dict) and err.get("message"):
            return str(err["message"])
        if isinstance(data, dict) and data.get("detail"):
            return str(data["detail"])
    except json.JSONDecodeError:
        pass
    return (text or "").strip()[:240]


def _is_sdp(text: str) -> bool:
    return (text or "").lstrip().startswith("v=")


def _normalize_sdp(sdp: str) -> str:
    """Keep a trailing CRLF. OpenAI's parser returns EOF if the last line is unterminated."""
    raw = sdp or ""
    if not _is_sdp(raw):
        return raw
    if raw.endswith("\r\n"):
        return raw
    return raw.rstrip("\r\n") + "\r\n"


def _models_to_try() -> list[str]:
    primary = getattr(settings, "OPENAI_REALTIME_MODEL", "") or DEFAULT_REALTIME_MODEL
    return [primary]


def exchange_sdp(
    sdp: str,
    *,
    user_id,
    voice: str,
    thinking: str,
    chip: str,
    session: dict,
    hold: bool = False,
    return_result: bool = False,
) -> str | RealtimeExchange:
    result = exchange_sdp_result(
        sdp,
        user_id=user_id,
        voice=voice,
        thinking=thinking,
        chip=chip,
        session=session,
        hold=hold,
    )
    return result if return_result else result.sdp


def exchange_sdp_result(
    sdp: str,
    *,
    user_id,
    voice: str,
    thinking: str,
    chip: str,
    session: dict,
    hold: bool = False,
) -> RealtimeExchange:
    api_key = getattr(settings, "OPENAI_API_KEY", "") or ""
    if not api_key:
        raise RealtimeError("گفتگوی زنده روی سرور تنظیم نشده.")
    offer = _normalize_sdp(sdp or "")
    if not offer or not _is_sdp(offer):
        raise RealtimeError("SDP نامعتبر است.", status=400)

    safety = safety_identifier(user_id)
    last_body = ""
    last_status = 503
    for model in _models_to_try():
        cfg = build_session_config(
            voice=voice,
            thinking=thinking,
            chip=chip,
            session=session,
            hold=hold,
            model=model,
        )
        if model.startswith("gpt-live-"):
            status, live_data = _post_live_session(
                {"session": cfg, "transport": {"type": "webrtc", "sdp": offer}},
                api_key=api_key,
            )
            text = json.dumps(live_data, ensure_ascii=False)
            if 200 <= status < 300:
                transport = live_data.get("transport") if isinstance(live_data.get("transport"), dict) else {}
                returned_session = live_data.get("session") if isinstance(live_data.get("session"), dict) else {}
                answer = transport.get("sdp")
                session_id = str(returned_session.get("id") or "")
                if session_id and isinstance(answer, str) and _is_sdp(answer):
                    return _ok(RealtimeExchange(sdp=answer, session_id=session_id, model=str(returned_session.get("model") or model)[:128]))
        else:
            body, ctype = _multipart({"sdp": offer, "session": json.dumps(cfg, ensure_ascii=False)})
            status, text = _post_calls(body, ctype, api_key=api_key, safety_id=safety)
            if 200 <= status < 300 and _is_sdp(text):
                return _ok(RealtimeExchange(sdp=text, model=model))
        last_status = status
        last_body = text
        if 200 <= status < 300 and _is_sdp(text):
            return _ok(RealtimeExchange(sdp=text, model=model))
        if 200 <= status < 300:
            # Some gateways wrap SDP
            try:
                data = json.loads(text)
                nested = data.get("sdp") if isinstance(data, dict) else None
                if isinstance(nested, str) and _is_sdp(nested):
                    return _ok(RealtimeExchange(sdp=nested, model=model))
            except json.JSONDecodeError:
                pass
        # Try next model only when this one is unknown.
        lowered = text.lower()
        if status in {400, 404} and "model" in lowered:
            logger.warning("realtime model %s rejected: %s", model, _openai_error_message(text))
            continue
        break

    msg = _openai_error_message(last_body)
    logger.warning("realtime exchange failed status=%s %s", last_status, msg)
    if is_quota_error(last_status, last_body):
        report_quota_exhausted("realtime")
        raise RealtimeError(AI_UNAVAILABLE_FA, status=503, ai_unavailable=True)
    http = 400 if last_status == 400 else (503 if last_status >= 500 else 502)
    raise RealtimeError("اتصال زنده برقرار نشد.", status=http)
