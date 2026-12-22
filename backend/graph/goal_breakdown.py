from __future__ import annotations

import json
import math
import re
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from ai.router import choose_model
from ai.proposals import decision_metadata, decision_summary, link_draft_decisions, propose_json

from .attach_llm import AttachLLMError, ProviderResult, complete_json
from .defaults import DEFAULT_INITIATIVE_PRIORITY
from .models import Draft, WorkItem, Workspace


PARENT_CHILD_LEVEL = {
    WorkItem.OKR_OBJECTIVE: WorkItem.OKR_KEY_RESULT,
    WorkItem.OKR_KEY_RESULT: WorkItem.OKR_INITIATIVE,
    WorkItem.OKR_INITIATIVE: WorkItem.OKR_TASK,
}
MIN_CHILDREN = 2
MAX_CHILDREN = 8
TITLE_RE = re.compile(r"\s+")


class GoalBreakdownError(Exception):
    def __init__(self, detail: str, status: int = 400):
        self.detail = detail
        self.status = status
        super().__init__(detail)


def child_level(parent_level: str | None) -> str | None:
    return PARENT_CHILD_LEVEL.get(parent_level)


def _normal_title(value: object) -> str:
    return TITLE_RE.sub(" ", str(value or "").replace("\u200c", " ")).strip()


def _context(parent: WorkItem) -> list[dict]:
    return [
        {"title": child.title, "status": child.status}
        for child in parent.children.order_by("created_at")[:12]
    ]


def _messages(parent: WorkItem, level: str) -> list[dict]:
    rules = (
        "فقط JSON با کلید reasoning و children برگردان. "
        f"children باید بین {MIN_CHILDREN} تا {MAX_CHILDREN} مورد داشته باشد. "
        f"همهٔ بچه‌ها دقیقاً از نوع {level} و مستقیم زیر والد باشند. "
        "عنوان‌ها کوتاه، مشخص و فارسی باشند و شناسه نساز."
    )
    if level == WorkItem.OKR_KEY_RESULT:
        rules += " برای هر نتیجه کلیدی metric_target عددی مثبت و metric_unit کوتاه بده؛ metric_current را نده."
    elif level == WorkItem.OKR_INITIATIVE:
        rules += " برای هر ابتکار عمل priority را از critical/high/medium/low انتخاب کن یا خالی بگذار."
    else:
        rules += " برای هر وظیفه فقط title بده؛ اهمیت و فوریت را سرور با مقدار کم تنظیم می‌کند."
    return [
        {"role": "system", "content": "تو مربی برنامه‌ریزی هدف‌محور هستی. مدل فقط پیشنهاد می‌دهد و سرور بعد از تأیید می‌نویسد. " + rules},
        {
            "role": "user",
            "content": json.dumps(
                {
                    "parent": {"title": parent.title, "okr_level": parent.okr_level},
                    "existing_children": _context(parent),
                    "shape": (
                        [{"title": "...", "metric_target": 1, "metric_unit": "..."}]
                        if level == WorkItem.OKR_KEY_RESULT
                        else [{"title": "...", "priority": "medium"}]
                        if level == WorkItem.OKR_INITIATIVE
                        else [{"title": "..."}]
                    ),
                },
                ensure_ascii=False,
            ),
        },
    ]


def _parse(raw: str) -> dict:
    try:
        data = json.loads((raw or "").strip())
    except json.JSONDecodeError as exc:
        raise GoalBreakdownError("پاسخ پیشنهاد خوانا نبود.", 502) from exc
    if not isinstance(data, dict):
        raise GoalBreakdownError("پاسخ پیشنهاد شیء نبود.", 502)
    return data


def sanitize_children(data: object, *, level: str) -> list[dict]:
    if not isinstance(data, list) or not MIN_CHILDREN <= len(data) <= MAX_CHILDREN:
        raise GoalBreakdownError("پیشنهاد باید بین ۲ تا ۸ بچهٔ مشخص داشته باشد.", 502)
    clean: list[dict] = []
    seen: set[str] = set()
    for raw in data:
        if not isinstance(raw, dict):
            raise GoalBreakdownError("هر بچه باید یک شیء باشد.", 502)
        title = _normal_title(raw.get("title"))[:300]
        key = title.casefold()
        if not title or key in seen:
            raise GoalBreakdownError("عنوان بچه‌ها باید غیرخالی و یکتا باشد.", 502)
        seen.add(key)
        row = {"title": title}
        if level == WorkItem.OKR_KEY_RESULT:
            try:
                target = float(raw.get("metric_target"))
            except (TypeError, ValueError):
                raise GoalBreakdownError("نتیجهٔ کلیدی باید هدف عددی داشته باشد.", 502)
            if not math.isfinite(target) or target <= 0:
                raise GoalBreakdownError("هدف عددی نتیجهٔ کلیدی معتبر نیست.", 502)
            unit = _normal_title(raw.get("metric_unit"))[:32]
            if not unit:
                raise GoalBreakdownError("واحد نتیجهٔ کلیدی لازم است.", 502)
            row.update({"metric_target": target, "metric_unit": unit})
        elif level == WorkItem.OKR_INITIATIVE:
            priority = str(raw.get("priority") or "")
            if priority and priority not in {choice[0] for choice in WorkItem.PRIORITY_CHOICES}:
                raise GoalBreakdownError("اولویت ابتکار عمل معتبر نیست.", 502)
            row["priority"] = priority or DEFAULT_INITIATIVE_PRIORITY
        clean.append(row)
    return clean


def public_breakdown(draft: Draft) -> dict:
    return {
        "draft_id": str(draft.pk),
        "kind": draft.kind,
        "proposal": draft.payload,
        "expires_at": draft.expires_at.isoformat(),
        "needs_confirm": True,
        "decision": decision_summary(draft),
    }


def create_goal_breakdown_draft(*, workspace: Workspace, parent_id, idempotency_key: str = "") -> dict:
    """Propose one legal child layer for an opened goal/KR/initiative."""
    parent = WorkItem.objects.filter(workspace=workspace, pk=parent_id).first()
    if parent is None:
        raise GoalBreakdownError("این کارت پیدا نشد.", 404)
    level = child_level(parent.okr_level)
    if level is None:
        raise GoalBreakdownError("برای وظیفه، مسیر خرد کردن جداگانه است.", 400)
    if parent.status not in WorkItem.STATUS_ACTIVE:
        raise GoalBreakdownError("فقط کارت باز را می‌توان خرد کرد.", 409)
    revision = parent.updated_at.isoformat()
    existing = Draft.objects.filter(
        workspace=workspace,
        kind=Draft.KIND_GOAL_BREAKDOWN,
        applied_at__isnull=True,
        expires_at__gt=timezone.now(),
        source_revisions={str(parent.pk): revision},
    ).order_by("-created_at").first()
    if existing:
        return public_breakdown(existing)
    if not getattr(settings, "OPENAI_API_KEY", ""):
        raise GoalBreakdownError("کلید مدل روی سرور نیست.", 503)
    data = propose_json(
        workspace=workspace, decision_key="goal_breakdown", subject_id=str(parent.pk),
        observed={"parent": {"id": str(parent.pk), "title": parent.title[:300], "okr_level": parent.okr_level}, "existing_children": _context(parent)},
        explicit={"parent_id": str(parent.pk)}, graph=[{"id": str(parent.pk), "title": parent.title[:300], "okr_level": parent.okr_level}],
        messages=_messages(parent, level),
        validator=lambda row: {"children": sanitize_children(row.get("children"), level=level), "reasoning": _normal_title(row.get("reasoning"))[:800]},
        llm=lambda **kwargs: complete_json(return_result=True, **kwargs),
    )
    children = data.get("children") or []
    payload = {
        "action": "goal_breakdown",
        "parent_id": str(parent.pk),
        "parent_level": parent.okr_level,
        "child_level": level,
        "children": children,
        "reason": _normal_title(data.get("reasoning"))[:800],
        **decision_metadata(data),
    }
    with transaction.atomic():
        parent = WorkItem.objects.select_for_update().filter(workspace=workspace, pk=parent.pk).first()
        if parent is None or parent.updated_at.isoformat() != revision:
            raise GoalBreakdownError("کارت هنگام پیشنهاد تغییر کرد؛ دوباره تلاش کنید.", 409)
        existing = Draft.objects.filter(
            workspace=workspace,
            kind=Draft.KIND_GOAL_BREAKDOWN,
            applied_at__isnull=True,
            expires_at__gt=timezone.now(),
            source_revisions={str(parent.pk): revision},
        ).order_by("-created_at").first()
        if existing:
            return public_breakdown(existing)
        draft = Draft.objects.create(
            workspace=workspace,
            kind=Draft.KIND_GOAL_BREAKDOWN,
            payload=payload,
            source="goal_breakdown",
            validation={"valid": True, "validator": "goal_breakdown_v1"},
            provenance={"source": "goal_breakdown"},
            source_revisions={str(parent.pk): revision},
            idempotency_key=(idempotency_key or "")[:64],
            expires_at=timezone.now() + timedelta(minutes=getattr(settings, "DRAFT_TTL_MINUTES", 30)),
        )
        link_draft_decisions(draft)
    return public_breakdown(draft)
