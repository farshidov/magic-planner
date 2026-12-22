"""Live coach: utterance → cream draft. Prefs silent. Memory cream. Never writes items."""

from __future__ import annotations

import re

from uuid import UUID

from django.utils import timezone
from django.db import transaction
from django.db.models import Q

from .catalog import (
    assistant_models,
    default_assistant_model,
    DEFAULT_THINKING,
    DEFAULT_VOICE,
    MEMORY_CONTENT_MAX,
    THEMES,
    THINKING,
    VOICES,
)
from .dates import jalali_pretty, local_clock_context, parse_persian_dates, local_today
from .defaults import apply_level_defaults, proposal_defaults_for_task
from .models import Draft, Memory, Preference, WorkItem, Workspace
from .ranker import rank_today, score_item

CHIPS = ("mine", "create", "edit", "chore")

_FA_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
_CURRENT = re.compile(r"(?:فعلی|current)\s*([0-9]+(?:[.,][0-9]+)?)", re.I)
_LEARN = re.compile(r"یاد\s*بگیر|یادت\s*باشه")
_ALWAYS = re.compile(r"همیشه|ترجیح")
_VAGUE_PROGRESS = re.compile(r"پیشرفت")

# Whole-utterance greetings. Extra work words (بخر، زنگ، هدف) must still create.
_SMALLTALK_PHRASE = re.compile(
    r"^(?:"
    r"hi(?:\s+there)?|hey+|hello|yo|sup|howdy|"
    r"how\s*(?:are|'?re)\s+you(?:\s+doing)?|"
    r"how'?s\s+it\s+going|what'?s\s+up|whats\s+up|"
    r"good\s+(?:morning|afternoon|evening|night)|"
    r"thanks?(?:\s+you)?|thank\s+you|bye|goodbye|ok(?:ay)?|"
    r"سلام(?:\s*(?:علیکم|خوبی|خوبید|چطوری|چطورید))?|"
    r"درود|خوبی|خوبید|چطوری|چطورید|حالت\s*چطوره|چه\s*خبر|"
    r"صبح\s*بخیر|عصر\s*بخیر|شب\s*بخیر|ممنون|مرسی|خداحافظ"
    r")[\s!?.،؟~]*$",
    re.I,
)
_SMALLTALK_GREET = {
    "hi",
    "hey",
    "hello",
    "yo",
    "sup",
    "howdy",
    "salam",
    "thanks",
    "thank",
    "bye",
    "goodbye",
    "okay",
    "ok",
    "سلام",
    "درود",
    "خوبی",
    "خوبید",
    "چطوری",
    "چطورید",
    "ممنون",
    "مرسی",
    "خداحافظ",
}
_SMALLTALK_FILLER = {
    "how",
    "are",
    "you",
    "doing",
    "it",
    "going",
    "there",
    "whats",
    "what's",
    "what",
    "is",
    "up",
    "your",
    "day",
    "good",
    "morning",
    "afternoon",
    "evening",
    "night",
    "please",
    "pls",
    "a",
    "the",
    "me",
    "just",
    "hi",
    "hey",
    "hello",
    "حالت",
    "چطوره",
    "چه",
    "خبر",
    "حال",
    "شما",
    "تو",
    "علیکم",
}


def is_smalltalk(text: str) -> bool:
    """True when the utterance is only a greeting — never a work title."""
    raw = (text or "").strip()
    if not raw:
        return False
    folded = re.sub(r"[\s!?.،؟~]+", " ", raw).strip()
    if _SMALLTALK_PHRASE.match(folded):
        return True
    tokens = [t for t in re.split(r"[\s,!?.،؟~]+", folded) if t]
    if not tokens:
        return False
    lower = [t.lower() for t in tokens]
    allowed = _SMALLTALK_GREET | _SMALLTALK_FILLER
    if not all(t in allowed or t.lower() in allowed for t in tokens):
        return False
    return any(t in _SMALLTALK_GREET or t.lower() in _SMALLTALK_GREET for t in tokens)


def _smalltalk_reply(text: str) -> str:
    if re.search(r"[A-Za-z]", text) and not re.search(r"[\u0600-\u06FF]", text):
        return "Hi — I'm here. Tell me a task to draft, or just talk. A greeting will not create a card."
    return "سلام، خوبم. بگو چه کاری ثبت کنیم یا همین‌طور حرف بزنیم — از سلام پیش‌نویس نمی‌سازم."


def _prefs_map(ws: Workspace) -> dict[str, str]:
    rows = Preference.objects.filter(workspace=ws)
    data = {r.key: r.value for r in rows}
    data.setdefault("realtime_voice", DEFAULT_VOICE)
    data.setdefault("realtime_thinking", DEFAULT_THINKING)
    if data.get("realtime_thinking") not in THINKING:
        data["realtime_thinking"] = DEFAULT_THINKING
    allowed_models = {row["model"] for row in assistant_models() if row["enabled"]}
    if data.get("assistant_model") not in allowed_models:
        data["assistant_model"] = default_assistant_model()
    return data


def validate_pref(key: str, value: str) -> tuple[str, str]:
    key = (key or "").strip()
    value = (value or "").strip()
    if key == "realtime_voice" and value not in VOICES:
        raise ValueError("صدای نامعتبر")
    if key == "realtime_thinking" and value not in THINKING:
        raise ValueError("میزان فکر کردن نامعتبر است")
    if key == "assistant_model" and value not in {row["model"] for row in assistant_models() if row["enabled"]}:
        raise ValueError("مدل نامعتبر است")
    if key not in {"realtime_voice", "realtime_thinking", "assistant_model"}:
        raise ValueError("کلید تنظیمات نامعتبر")
    return key, value


@transaction.atomic
def set_pref(ws: Workspace, key: str, value: str) -> Preference:
    key, value = validate_pref(key, value)
    Workspace.objects.select_for_update().get(pk=ws.pk)
    obj, _ = Preference.objects.update_or_create(
        workspace=ws, key=key, defaults={"value": value}
    )
    from semantic_judgments.registry import upsert_decision_signal

    upsert_decision_signal(
        workspace=ws, user=ws.owner, decision_key="coach.preference", value={key: value},
        source="explicit", status="active", confidence=1.0, kind="preference", scope_key=key,
    )
    return obj


def _peek(ws: Workspace) -> list[dict]:
    ranked = rank_today(list(ws.items.select_related("parent__parent__parent")))[:3]
    return [{"id": str(i.id), "title": i.title} for i in ranked]


def session_payload(ws: Workspace, pending: Draft | None = None) -> dict:
    prefs = _prefs_map(ws)
    memories = list(
        Memory.objects.filter(workspace=ws, status=Memory.STATUS_ACTIVE).filter(Q(memory_class=Memory.CLASS_STATED) | Q(source="confirmed_draft")).order_by(
            "-updated_at"
        )[:8]
    )
    today = local_today()
    return {
        "prefs": {
            "realtime_voice": prefs.get("realtime_voice", DEFAULT_VOICE),
            "realtime_thinking": prefs.get("realtime_thinking", DEFAULT_THINKING),
            "assistant_model": prefs.get("assistant_model") or default_assistant_model(),
            "voices": list(VOICES),
            "thinking_levels": list(THINKING),
            "models": assistant_models(),
        },
        "memories": [
            {
                "id": str(m.id),
                "content": m.content,
                "memory_class": m.memory_class,
                "source": m.source,
            }
            for m in memories
        ],
        "pending_draft": _draft_public(pending) if pending else None,
        "ledger": {
            "jalali": jalali_pretty(today),
            "gregorian": today.isoformat(),
            "as_of": timezone.now().isoformat(),
            "clock": local_clock_context(),
            "peek": _peek(ws),
        },
    }


def _draft_public(draft: Draft) -> dict:
    from ai.proposals import decision_summary
    return {
        "draft_id": str(draft.id),
        "kind": draft.kind,
        "proposal": draft.payload,
        "expires_at": draft.expires_at.isoformat(),
        "needs_confirm": True,
        "decision": decision_summary(draft),
    }


def pending_draft(ws: Workspace) -> Draft | None:
    now = timezone.now()
    return (
        Draft.objects.filter(workspace=ws, applied_at__isnull=True, expires_at__gt=now)
        .exclude(kind=Draft.KIND_PRIORITIZE)
        .exclude(kind=Draft.KIND_GOAL_SUGGESTION)
        .exclude(kind=Draft.KIND_GOAL_BREAKDOWN)
        .order_by("-created_at")
        .first()
    )


def _match_item(ws: Workspace, needle: str) -> WorkItem | None:
    needle = (needle or "").strip()
    if not needle:
        return None
    items = list(ws.items.all())
    exact = [i for i in items if i.title == needle]
    if len(exact) == 1:
        return exact[0]
    contains = [i for i in items if needle in i.title]
    if len(contains) == 1:
        return contains[0]
    return None


def _match_kr(ws: Workspace, needle: str) -> WorkItem | None:
    needle = (needle or "").strip()
    if not needle:
        return None
    krs = list(ws.items.filter(okr_level=WorkItem.OKR_KEY_RESULT))
    exact = [i for i in krs if i.title == needle]
    if len(exact) == 1:
        return exact[0]
    contains = [i for i in krs if needle in i.title]
    if len(contains) == 1:
        return contains[0]
    return None


def format_mine(ws: Workspace, *, filt: str = "open", limit: int = 8) -> dict:
    items = list(ws.items.all())
    active = set(WorkItem.STATUS_ACTIVE)
    today = local_today()
    if filt == "late":
        pool = [i for i in items if i.due_on and i.due_on < today and i.status in active]
    elif filt == "all":
        pool = items
    else:
        pool = [i for i in items if i.status in active]
    pool.sort(key=lambda i: (-score_item(i, today), str(i.id)))
    cap = max(1, min(int(limit or 8), 12))
    rows = []
    for i in pool[:cap]:
        row = {
            "id": str(i.id),
            "title": i.title,
            "level": i.okr_level,
            "status": i.status,
            "due_on": i.due_on.isoformat() if i.due_on else None,
        }
        if i.okr_level == WorkItem.OKR_KEY_RESULT:
            row["metric_current"] = i.metric_current
            row["metric_target"] = i.metric_target
            row["metric_unit"] = i.metric_unit
        rows.append(row)
    return {"ok": True, "items": rows, "count": len(rows)}


def format_kr(ws: Workspace, *, item_id: str = "", name: str = "") -> dict:
    item = None
    if item_id:
        try:
            UUID(str(item_id))
            item = ws.items.filter(pk=item_id, okr_level=WorkItem.OKR_KEY_RESULT).first()
        except (ValueError, TypeError):
            item = None
    if not item and name:
        item = _match_kr(ws, name)
    if not item:
        krs = list(ws.items.filter(okr_level=WorkItem.OKR_KEY_RESULT)[:12])
        return {
            "ok": False,
            "error": "kr_not_found",
            "krs": [{"id": str(k.id), "title": k.title} for k in krs],
        }
    return {
        "ok": True,
        "id": str(item.id),
        "title": item.title,
        "metric_current": item.metric_current,
        "metric_target": item.metric_target,
        "metric_unit": item.metric_unit,
        "okr_status": item.okr_status,
    }


def create_stated_memory(ws: Workspace, content: str) -> Memory:
    text = (content or "").strip()[:MEMORY_CONTENT_MAX]
    if not text:
        raise ValueError("متن حافظه خالی است.")
    return Memory.objects.create(
        workspace=ws,
        content=text,
        memory_class=Memory.CLASS_STATED,
        status=Memory.STATUS_ACTIVE,
        source="settings",
    )


def archive_memory(ws: Workspace, pk) -> Memory | None:
    row = Memory.objects.filter(workspace=ws, pk=pk).exclude(status=Memory.STATUS_ARCHIVED).first()
    if not row:
        return None
    row.status = Memory.STATUS_ARCHIVED
    row.save(update_fields=["status", "updated_at"])
    return row


def execute_coach_tool(ws: Workspace, name: str, args: dict, *, make_draft) -> dict:
    name = (name or "").strip()
    args = args if isinstance(args, dict) else {}
    if name == "read_mine":
        return format_mine(ws, filt=str(args.get("filter") or "open"), limit=args.get("limit") or 8)
    if name == "read_kr":
        return format_kr(ws, item_id=str(args.get("id") or ""), name=str(args.get("name") or ""))
    if name == "save_preference":
        key, value = validate_pref(str(args.get("key") or ""), str(args.get("value") or ""))
        waiting = pending_draft(ws)
        if waiting:
            return {"ok": False, "error": "hold", "draft": _draft_public(waiting)}
        draft = make_draft(ws, Draft.KIND_COACH, {"action": "set_preference", "key": key, "value": value,
                            "title": "تغییر صدای گفتگو" if key == "realtime_voice" else "تغییر تفکر گفتگو", "needs_confirm": True})
        return {"ok": True, "draft": _draft_public(draft), "bubbles": [{"role": "assistant", "text": "تغییر تنظیمات را تأیید کنید تا ذخیره شود."}]}
    if name == "propose_memory":
        content = str(args.get("content") or "").strip()
        prefix = "یاد بگیر " if str(args.get("source") or "") == "explicit" else "همیشه "
        return handle_say(ws, text=f"{prefix}{content}", chip="create", make_draft=make_draft, allow_explicit_prefs=False)
    if name == "propose_work":
        text = str(args.get("text") or "").strip()
        chip = str(args.get("chip") or "create")
        return handle_say(ws, text=text, chip=chip, make_draft=make_draft, allow_explicit_prefs=False)
    return {"ok": False, "error": "unknown_tool"}


def _is_vague_progress(text: str) -> bool:
    raw = (text or "").strip()
    if not raw or not _VAGUE_PROGRESS.search(raw):
        return False
    t = raw.translate(_FA_DIGITS)
    if _CURRENT.search(t):
        return False
    if re.search(r"(?:kpi|معیار|فعلی)", raw, re.I):
        return False
    if re.search(r"[0-9]", t):
        return False
    return len(raw) < 48


def _detect_level(text: str) -> str:
    if re.search(r"نتیجه\s*کلیدی|\bkr\b", text, re.I):
        return WorkItem.OKR_KEY_RESULT
    if re.search(r"\bهدف\b", text):
        return WorkItem.OKR_OBJECTIVE
    if re.search(r"ابتکار", text):
        return WorkItem.OKR_INITIATIVE
    return WorkItem.OKR_TASK


def _detect_theme(text: str) -> str:
    for t in THEMES:
        if t in text:
            return t
    return ""


def _detect_priority(text: str) -> str:
    if re.search(r"بحرانی|خیلی\s*زیاد|critical", text, re.I):
        return "critical"
    if re.search(r"فوری|زیاد|بالا|high", text, re.I):
        return "high"
    if re.search(r"متوسط|medium", text, re.I):
        return "medium"
    if re.search(r"کم|پایین|low", text, re.I):
        return "low"
    return ""


def _detect_hi_lo(text: str, kind: str) -> int | None:
    # kind importance|urgency — look near the word
    if kind == "importance":
        window = text
        if re.search(r"اهمیت\s*(زیاد|بالا|high)", text, re.I):
            return 3
        if re.search(r"اهمیت\s*(کم|پایین|low)", text, re.I):
            return 1
    if kind == "urgency":
        if re.search(r"فوریت\s*(زیاد|بالا|فوری|high)", text, re.I):
            return 3
        if re.search(r"فوریت\s*(کم|پایین|low)", text, re.I):
            return 1
    return None


def _strip_level_words(text: str) -> str:
    t = re.sub(
        r"^(یک\s+|یه\s+)?(هدف|نتیجه\s*کلیدی|ابتکار(?:\s*عمل)?|وظیفه|کار\s*روزانه|کار)\s*[:：]?\s*",
        "",
        text.strip(),
    )
    return t.strip(" .-")


def _extract_prefs_silent(ws: Workspace, text: str) -> list[str]:
    saved = []
    lower = text
    m = re.search(r"صدا(?:ی)?\s+([A-Za-z]+)", lower)
    if m:
        v = m.group(1).lower()
        if v in VOICES:
            set_pref(ws, "realtime_voice", v)
            saved.append("voice")
    if re.search(r"تفکر|thinking", lower, re.I):
        if re.search(r"خیلی\s*زیاد|xhigh", lower, re.I):
            set_pref(ws, "realtime_thinking", "xhigh")
            saved.append("thinking")
        elif re.search(r"زیاد|high", lower, re.I):
            set_pref(ws, "realtime_thinking", "high")
            saved.append("thinking")
        elif re.search(r"متوسط|medium", lower, re.I):
            set_pref(ws, "realtime_thinking", "medium")
            saved.append("thinking")
    return saved


def _memory_content(text: str) -> str:
    t = _LEARN.sub("", text)
    t = re.sub(r"^که\s+", "", t.strip())
    return t.strip()[:MEMORY_CONTENT_MAX]


def handle_say(ws: Workspace, *, text: str, chip: str, make_draft, allow_explicit_prefs=True) -> dict:
    raw = (text or "").strip()
    chip = chip if chip in CHIPS else "create"
    bubbles = []
    if raw:
        bubbles.append({"role": "user", "text": raw})

    silent = _extract_prefs_silent(ws, raw) if raw and allow_explicit_prefs else []

    if raw and is_smalltalk(raw):
        bubbles.append({"role": "assistant", "text": _smalltalk_reply(raw)})
        return {"bubbles": bubbles, "draft": None, "prefs_saved": silent}

    if raw and _is_vague_progress(raw):
        bubbles.append(
            {
                "role": "assistant",
                "text": "منظورتان معیار (KPI) است، فعلی نتیجه کلیدی، یا پیشرفت کار؟",
            }
        )
        return {"bubbles": bubbles, "draft": None, "prefs_saved": silent}

    if raw and (_LEARN.search(raw) or (_ALWAYS.search(raw) and len(raw) > 10)):
        content = _memory_content(raw)
        if not content:
            bubbles.append({"role": "assistant", "text": "چه چیزی را به خاطر بسپارم؟"})
            return {"bubbles": bubbles, "draft": None, "prefs_saved": silent}
        klass = Memory.CLASS_STATED if _LEARN.search(raw) else Memory.CLASS_INFERRED
        payload = {
            "action": "memory",
            "content": content,
            "memory_class": klass,
            "source": "utterance",
            "needs_confirm": True,
            "title": content[:80],
        }
        draft = make_draft(ws, Draft.KIND_MEMORY, payload)
        bubbles.append(
            {
                "role": "assistant",
                "text": "پیشنهاد حافظه — تأیید کنید تا ذخیره شود.",
            }
        )
        return {
            "bubbles": bubbles,
            "draft": _draft_public(draft),
            "prefs_saved": silent,
        }

    if chip == "mine" or (not raw and chip == "mine"):
        ranked = rank_today(list(ws.items.select_related("parent__parent__parent")))
        if not ranked:
            msg = "برای امروز کاری در فهرست نیست. ایجاد یا کار روزانه را بزنید."
        else:
            lines = "\n".join(f"• {i.title}" for i in ranked[:8])
            msg = f"کارهای باز امروز:\n{lines}"
        bubbles.append({"role": "assistant", "text": msg})
        return {"bubbles": bubbles, "draft": None, "prefs_saved": silent, "mine_count": len(ranked)}

    if chip == "chore":
        if not raw:
            bubbles.append(
                {
                    "role": "assistant",
                    "text": "نام کار روزانه را بگو. اهمیت و فوریت را نمی‌پرسم — پیش‌فرض کم است.",
                }
            )
            return {"bubbles": bubbles, "draft": None, "prefs_saved": silent}
        cleaned, due = parse_persian_dates(raw, local_today())
        payload = {
            **proposal_defaults_for_task(chore=True),
            "title": _strip_level_words(cleaned or raw),
            "body": "",
            "reason": "کار روزانه با اهمیت و فوریت کم، سررسید امروز، در حال انجام. هر روز تکرار می‌شود.",
            "recurrence": "daily",
        }
        if due:
            payload["due_on"] = due.isoformat()
        payload = apply_level_defaults(payload)
        payload["due_on"] = (
            payload["due_on"].isoformat()
            if hasattr(payload.get("due_on"), "isoformat")
            else payload.get("due_on")
        )
        draft = make_draft(ws, Draft.KIND_CAPTURE, payload)
        bubbles.append({"role": "assistant", "text": "پیش‌نویس کار روزانه آماده است."})
        return {"bubbles": bubbles, "draft": _draft_public(draft), "prefs_saved": silent}

    if chip == "edit":
        if not raw:
            bubbles.append({"role": "assistant", "text": "چه چیزی را اصلاح کنیم؟ نام را بگو."})
            return {"bubbles": bubbles, "draft": None, "prefs_saved": silent}
        t = raw.translate(_FA_DIGITS)
        cur = _CURRENT.search(t)
        rest = _CURRENT.sub("", t).strip()
        item = _match_item(ws, rest) or _match_item(ws, raw)
        if cur and not item:
            bubbles.append(
                {
                    "role": "assistant",
                    "text": "عدد را گرفتم اما مورد مشخص نشد. نام نتیجه یا کار را بگو.",
                }
            )
            return {"bubbles": bubbles, "draft": None, "prefs_saved": silent}
        if cur and item:
            value = float(cur.group(1).replace(",", "."))
            payload = {
                "action": "set_current",
                "item_id": str(item.id),
                "title": item.title,
                "metric_current": value,
                "needs_confirm": True,
                "reason": f"فعلی «{item.title}» می‌شود {value}. بدون تأیید نوشته نمی‌شود.",
            }
            draft = make_draft(ws, Draft.KIND_COACH, payload)
            bubbles.append({"role": "assistant", "text": "پیش‌نویس به‌روزرسانی عدد."})
            return {"bubbles": bubbles, "draft": _draft_public(draft), "prefs_saved": silent}
        if not item:
            bubbles.append(
                {
                    "role": "assistant",
                    "text": "مورد را پیدا نکردم. نام دقیق را بگو — شناسه را از خودم نمی‌سازم.",
                }
            )
            return {"bubbles": bubbles, "draft": None, "prefs_saved": silent}
        payload = {
            "action": "patch",
            "item_id": str(item.id),
            "title": item.title,
            "fields": {"title": item.title},
            "needs_confirm": True,
            "reason": f"اصلاح «{item.title}». فیلدها را در پیش‌نویس عوض کنید.",
        }
        draft = make_draft(ws, Draft.KIND_COACH, payload)
        bubbles.append({"role": "assistant", "text": "پیش‌نویس اصلاح."})
        return {"bubbles": bubbles, "draft": _draft_public(draft), "prefs_saved": silent}

    # create
    if not raw:
        bubbles.append({"role": "assistant", "text": "چه چیزی ایجاد شود؟ هدف، نتیجه کلیدی، ابتکار یا کار."})
        return {"bubbles": bubbles, "draft": None, "prefs_saved": silent}

    cleaned, due = parse_persian_dates(raw, local_today())
    title = _strip_level_words(cleaned or raw)
    level = _detect_level(raw)
    payload: dict = {
        "action": "create",
        "title": title or raw,
        "okr_level": level,
        "body": "",
        "needs_confirm": True,
        "parent_id": None,
        "reason": "",
    }
    if level == WorkItem.OKR_TASK:
        payload.update(proposal_defaults_for_task(chore=False))
        payload["title"] = title or raw
        imp = _detect_hi_lo(raw, "importance")
        urg = _detect_hi_lo(raw, "urgency")
        if imp is not None:
            payload["importance"] = imp
        if urg is not None:
            payload["urgency"] = urg
    elif level == WorkItem.OKR_INITIATIVE:
        payload["priority"] = _detect_priority(raw) or ""
        payload["importance"] = None
        payload["urgency"] = None
    elif level == WorkItem.OKR_KEY_RESULT:
        payload["theme"] = _detect_theme(raw)
        payload["metric_current"] = 0
        payload["importance"] = None
        payload["urgency"] = None
        t = raw.translate(_FA_DIGITS)
        tgt = re.search(r"(?:هدف\s*عددی|target)\s*([0-9]+(?:[.,][0-9]+)?)", t, re.I)
        if tgt:
            payload["metric_target"] = float(tgt.group(1).replace(",", "."))
        cur = _CURRENT.search(t)
        if cur:
            payload["metric_current"] = float(cur.group(1).replace(",", "."))
    else:
        payload["importance"] = None
        payload["urgency"] = None

    if due:
        payload["due_on"] = due.isoformat()
    payload = apply_level_defaults(payload)
    for k in ("due_on", "start_on", "end_on"):
        if hasattr(payload.get(k), "isoformat"):
            payload[k] = payload[k].isoformat()
    kind = Draft.KIND_COACH if level != WorkItem.OKR_TASK else Draft.KIND_CAPTURE
    draft = make_draft(ws, kind, payload)
    labels = {
        WorkItem.OKR_OBJECTIVE: "هدف",
        WorkItem.OKR_KEY_RESULT: "نتیجه کلیدی",
        WorkItem.OKR_INITIATIVE: "ابتکار عمل",
        WorkItem.OKR_TASK: "وظیفه",
    }
    bubbles.append(
        {
            "role": "assistant",
            "text": f"پیش‌نویس {labels.get(level, 'کار')} آماده است. بدون تأیید ثبت نمی‌شود.",
        }
    )
    return {"bubbles": bubbles, "draft": _draft_public(draft), "prefs_saved": silent}
