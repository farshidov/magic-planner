"""Propose and apply hierarchy attach batches. AI proposes; code authorizes."""

from __future__ import annotations

import json
import re
from typing import Any

from django.db import transaction

from ai.router import choose_model
from ai.proposals import decision_metadata, propose_json

from .attach_llm import AttachLLMError, ProviderResult, complete_json_result
from .hierarchy import LEVELS, can_attach
from .models import Draft, WorkItem, Workspace
from .prompts.attach import first_user_message, reject_user_message, system_message

UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
TEMP_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,40}$")

MODEL_LUNA = "gpt-6-luna"
MODEL_TERRA = "gpt-6.1-terra"


class AttachError(Exception):
    def __init__(self, detail: str, status: int = 400):
        super().__init__(detail)
        self.detail = detail
        self.status = status


def pick_model(reject_count: int) -> tuple[str, str]:
    """Default luna; the second rejection escalates to the capped medium tier."""
    choice = choose_model("easy", attempt=2 if reject_count >= 2 else 1)
    return choice.model, "high" if reject_count else "medium"


def _is_uuid(value: str) -> bool:
    return bool(UUID_RE.match(value or ""))


def _is_temp(value: str) -> bool:
    return bool(TEMP_RE.match(value or "")) and not _is_uuid(value)


def compact_graph(ws: Workspace, *, seeds=(), limit=32) -> list[dict]:
    selected = {}
    for seed in seeds:
        current = seed
        while current is not None and current.pk not in selected and len(selected) < limit:
            selected[current.pk] = current
            current = current.parent
    remaining = max(0, limit - len(selected))
    candidates = ws.items.filter(parent_id__in=list(selected)).select_related("parent").order_by("created_at")[:remaining] if selected else ws.items.filter(parent__isnull=True).order_by("created_at")[:remaining]
    for item in candidates:
        selected[item.pk] = item
    rows = []
    for item in selected.values():
        rows.append(
            {
                "id": str(item.id),
                "title": item.title[:180],
                "okr_level": item.okr_level,
                "parent_id": str(item.parent_id) if item.parent_id else None,
                "status": item.status,
            }
        )
    return rows


def _parse_json_object(raw: str) -> dict:
    text = (raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    data = json.loads(text)
    if not isinstance(data, dict):
        raise AttachError("پاسخ مدل JSON شیء نبود.")
    return data


def _known_ids(ws: Workspace) -> set[str]:
    return {str(pk) for pk in ws.items.values_list("pk", flat=True)}


def sanitize_ops(ops: Any, *, ws: Workspace, child_id: str, target_parent_id=None) -> list[dict]:
    if not isinstance(ops, list) or not ops or len(ops) > 4:
        raise AttachError("پیشنهاد باید ops داشته باشد.")
    known = _known_ids(ws)
    levels = {str(item.pk): item.okr_level for item in ws.items.only("pk", "okr_level")}
    parents = {str(item.pk): str(item.parent_id) if item.parent_id else None for item in ws.items.only("pk", "parent_id")}
    temps: set[str] = set()
    clean: list[dict] = []
    saw_child = False
    for raw in ops:
        if not isinstance(raw, dict):
            raise AttachError("هر دستور باید شیء باشد.")
        op = raw.get("op")
        if op == "create":
            temp_id = str(raw.get("temp_id") or "")
            level = raw.get("okr_level")
            title = str(raw.get("title") or "").strip()
            parent_id = raw.get("parent_id")
            if parent_id is not None:
                parent_id = str(parent_id)
            if not _is_temp(temp_id):
                raise AttachError("temp_id باید شناسه موقت باشد، نه UUID.")
            if temp_id in temps:
                raise AttachError("temp_id تکراری است.")
            if level not in LEVELS:
                raise AttachError("okr_level نامعتبر است.")
            if not title:
                raise AttachError("عنوان گره تازه خالی است.")
            if parent_id in (None, ""):
                if level != "objective":
                    raise AttachError("فقط هدف می‌تواند بدون والد ساخته شود.")
                parent_id = None
            elif _is_uuid(parent_id):
                if parent_id not in known:
                    raise AttachError("والد تازه‌ساز در گراف نیست.")
            elif _is_temp(parent_id):
                if parent_id not in temps:
                    raise AttachError("والد موقت هنوز تعریف نشده.")
            else:
                raise AttachError("parent_id نامعتبر است.")
            if not can_attach(level, levels.get(parent_id)):
                raise AttachError("این لایه زیر والد پیشنهادی مجاز نیست.")
            if "metric_current" in raw or "status" in raw:
                raise AttachError("وضعیت اجرا و فعلی را مدل تعیین نمی‌کند.")
            temps.add(temp_id)
            levels[temp_id] = level
            parents[temp_id] = parent_id
            row = {
                "op": "create",
                "temp_id": temp_id,
                "okr_level": level,
                "title": title[:300],
                "parent_id": parent_id,
            }
            if raw.get("body"):
                row["body"] = str(raw["body"])[:2000]
            if raw.get("theme"):
                row["theme"] = str(raw["theme"])[:64]
            if raw.get("metric_target") is not None:
                try:
                    row["metric_target"] = float(raw["metric_target"])
                except (TypeError, ValueError):
                    pass
            if raw.get("metric_unit"):
                row["metric_unit"] = str(raw["metric_unit"])[:32]
            # KPI Current is never unsupervised — omit metric_current.
            clean.append(row)
        elif op == "reparent":
            item_id = str(raw.get("item_id") or "")
            parent_id = str(raw.get("parent_id") or "")
            if not _is_uuid(item_id) or item_id not in known:
                raise AttachError("item_id باید کارت موجود باشد.")
            if item_id != child_id or saw_child:
                raise AttachError("فقط کارت انتخاب‌شده یک‌بار جابه‌جا می‌شود.")
            if _is_uuid(parent_id):
                if parent_id not in known:
                    raise AttachError("والد جابه‌جایی در گراف نیست.")
            elif not (_is_temp(parent_id) and parent_id in temps):
                raise AttachError("parent_id جابه‌جایی نامعتبر است.")
            if not can_attach(levels.get(item_id), levels.get(parent_id)):
                raise AttachError("این لایه زیر والد پیشنهادی مجاز نیست.")
            parents[item_id] = parent_id
            if item_id == child_id:
                saw_child = True
            clean.append({"op": "reparent", "item_id": item_id, "parent_id": parent_id})
        else:
            raise AttachError("دستور ناشناخته در ops.")
    if not saw_child:
        raise AttachError("پیشنهاد باید کارت کشیده‌شده را وصل کند.")
    path = set()
    current = child_id
    while current is not None:
        if current in path:
            raise AttachError("پیشنهاد حلقه می‌سازد.")
        path.add(current)
        current = parents.get(current)
    if not temps <= path or (target_parent_id is not None and str(target_parent_id) not in path):
        raise AttachError("پیشنهاد باید فقط مسیر والد انتخاب‌شده را کامل کند.")
    return clean


def apply_batch(ws: Workspace, ops: list[dict]) -> WorkItem | None:
    from .serializers import WorkItemSerializer

    context = {"workspace": ws}
    last: WorkItem | None = None
    with transaction.atomic():
        temps: dict[str, str] = {}
        for op in ops:
            if op["op"] == "create":
                parent_ref = op.get("parent_id")
                if parent_ref is None:
                    parent_id = None
                elif parent_ref in temps:
                    parent_id = temps[parent_ref]
                else:
                    parent_id = parent_ref
                data = {
                    "title": op["title"],
                    "okr_level": op["okr_level"],
                    "parent_id": parent_id,
                }
                for key in ("body", "theme", "metric_target", "metric_unit"):
                    if key in op:
                        data[key] = op[key]
                ser = WorkItemSerializer(data=data, context=context)
                if not ser.is_valid():
                    raise AttachError(_first_error(ser.errors))
                item = ser.save()
                temps[op["temp_id"]] = str(item.id)
                last = item
            elif op["op"] == "reparent":
                parent_ref = op["parent_id"]
                parent_id = temps.get(parent_ref, parent_ref)
                item = WorkItem.objects.filter(workspace=ws, pk=op["item_id"]).first()
                if item is None:
                    raise AttachError("کارت جابه‌جایی پیدا نشد.")
                parent = WorkItem.objects.filter(workspace=ws, pk=parent_id).first()
                if parent is None:
                    raise AttachError("والد جابه‌جایی پیدا نشد.")
                if item.would_cycle(parent):
                    raise AttachError("این والد یک حلقه در درخت می‌سازد.")
                if not can_attach(item.okr_level, parent.okr_level):
                    raise AttachError("این لایه زیر آن والد مجاز نیست.")
                ser = WorkItemSerializer(
                    item,
                    data={"parent_id": str(parent.id)},
                    partial=True,
                    context=context,
                )
                if not ser.is_valid():
                    raise AttachError(_first_error(ser.errors))
                last = ser.save()
    return last


def _first_error(errors) -> str:
    if isinstance(errors, dict):
        for val in errors.values():
            return _first_error(val)
    if isinstance(errors, list) and errors:
        return _first_error(errors[0])
    return str(errors)


def _messages_for_attempt(
    *,
    ws: Workspace,
    child: WorkItem,
    parent: WorkItem,
    previous: Draft | None,
) -> tuple[list[dict], int]:
    if previous is None:
        rows = compact_graph(ws, seeds=(child, parent))
        messages = [
            {"role": "system", "content": system_message()},
            {
                "role": "user",
                "content": first_user_message(
                    child_title=child.title,
                    child_level=child.okr_level or "task",
                    parent_title=parent.title,
                    parent_level=parent.okr_level or "objective",
                    rows=rows,
                ),
            },
        ]
        return messages, 0

    payload = previous.payload if isinstance(previous.payload, dict) else {}
    reject_count = int(payload.get("reject_count") or 0) + 1
    messages = list(payload.get("messages") or [])[:2] + list(payload.get("messages") or [])[2:][-6:]
    if not messages:
        rows = compact_graph(ws, seeds=(child, parent))
        messages = [
            {"role": "system", "content": system_message()},
            {
                "role": "user",
                "content": first_user_message(
                    child_title=child.title,
                    child_level=child.okr_level or "task",
                    parent_title=parent.title,
                    parent_level=parent.okr_level or "objective",
                    rows=rows,
                ),
            },
        ]
    assistant = payload.get("assistant_content")
    if not assistant:
        assistant = json.dumps(
            {"reasoning": payload.get("reasoning") or "", "ops": payload.get("ops") or []},
            ensure_ascii=False,
        )
    if not messages or messages[-1].get("role") != "assistant":
        messages.append({"role": "assistant", "content": assistant})
    messages.append({"role": "user", "content": reject_user_message()})
    return messages, reject_count


def propose_attach(
    ws: Workspace,
    *,
    child: WorkItem,
    parent: WorkItem,
    previous: Draft | None = None,
    llm=None,
) -> dict:
    messages, reject_count = _messages_for_attempt(
        ws=ws, child=child, parent=parent, previous=previous
    )
    model, effort = pick_model(reject_count)
    if llm is None:
        from django.conf import settings
        if not settings.OPENAI_API_KEY:
            raise AttachError("کلید مدل روی سرور نیست.", status=503)
    def validate(data):
        return {"ops": sanitize_ops(data.get("ops"), ws=ws, child_id=str(child.id), target_parent_id=str(parent.pk)), "reasoning": str(data.get("reasoning") or "")[:800]}
    parsed = propose_json(
        workspace=ws, decision_key="proposal.hierarchy_attach", observed={"child_id": str(child.pk), "parent_id": str(parent.pk)},
        explicit={"child_id": str(child.pk), "parent_id": str(parent.pk)},
        graph=compact_graph(ws, seeds=(child, parent)), subject_id=str(child.pk), messages=messages,
        validator=validate, llm=llm or complete_json_result, effort=effort, tier="medium" if reject_count >= 2 else "easy",
    )
    ops = parsed.get("ops") or []
    reasoning = str(parsed.get("reasoning") or "").strip()[:800]
    assistant_content = json.dumps({"reasoning": reasoning, "ops": ops}, ensure_ascii=False)
    stored_messages = list(messages) + [{"role": "assistant", "content": assistant_content}]
    return {
        "action": "batch",
        "child_id": str(child.id),
        "parent_id": str(parent.id),
        "reject_count": reject_count,
        "model": parsed.get("_actual_model") or model,
        "reasoning_effort": effort,
        "messages": stored_messages,
        "assistant_content": assistant_content,
        "ops": ops,
        "reasoning": reasoning,
        **decision_metadata(parsed),
    }
