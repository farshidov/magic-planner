from __future__ import annotations

import json
import re

from ai.router import choose_model
from ai.proposals import decision_metadata, propose_json

from graph.attach import AttachError, _parse_json_object, _is_temp
from graph.attach_llm import AttachLLMError, ProviderResult, complete_json
from graph.hierarchy import can_attach
from graph.models import WorkItem, Workspace

from .models import OnboardingSession


def _number_literals(text: str) -> set[float]:
    normalized = (text or "").translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"))
    values = set()
    for raw in re.findall(r"\d+(?:[.,]\d+)?", normalized):
        try:
            values.add(float(raw.replace(",", ".")))
        except ValueError:
            continue
    return values


def sanitize_onboarding_ops(ops, *, workspace: Workspace, focus_id: str, brain_dump: str) -> list[dict]:
    if not isinstance(ops, list) or len(ops) > 32:
        raise AttachError("ساختار پیشنهادی کامل نبود.")
    focus = WorkItem.objects.filter(
        pk=focus_id, workspace=workspace, okr_level=WorkItem.OKR_OBJECTIVE
    ).first()
    if focus is None:
        raise AttachError("هدف آغاز پیدا نشد.", status=404)

    levels = {str(focus.pk): WorkItem.OKR_OBJECTIVE}
    temps: set[str] = set()
    clean: list[dict] = []
    counts = {WorkItem.OKR_KEY_RESULT: 0, WorkItem.OKR_INITIATIVE: 0, WorkItem.OKR_TASK: 0}
    explicit_numbers = _number_literals(f"{focus.title}\n{brain_dump}")
    for raw in ops:
        if not isinstance(raw, dict) or raw.get("op") != "create":
            raise AttachError("در آغاز کار فقط ساخت کارت تازه مجاز است.")
        temp_id = str(raw.get("temp_id") or "")
        level = raw.get("okr_level")
        title = str(raw.get("title") or "").strip()
        parent_id = str(raw.get("parent_id") or "")
        if not _is_temp(temp_id) or temp_id in temps:
            raise AttachError("شناسهٔ موقت در پیشنهاد معتبر نیست.")
        if level not in {WorkItem.OKR_KEY_RESULT, WorkItem.OKR_INITIATIVE, WorkItem.OKR_TASK}:
            raise AttachError("لایهٔ پیشنهادی نامعتبر است.")
        if not title or len(title) > 300:
            raise AttachError("عنوان پیشنهادی خالی یا بلند است.")
        parent_level = levels.get(parent_id)
        if parent_level is None or not can_attach(level, parent_level):
            raise AttachError("ارجاع والدها با ترتیب لایه‌ها سازگار نیست.")
        if "metric_current" in raw:
            raise AttachError("پیشرفت فعلی را نمی‌توان خودکار تعیین کرد.")

        row = {"op": "create", "temp_id": temp_id, "okr_level": level, "title": title, "parent_id": parent_id}
        if raw.get("body"):
            row["body"] = str(raw["body"])[:2000]
        if level == WorkItem.OKR_KEY_RESULT and raw.get("metric_target") is not None:
            try:
                target = float(raw["metric_target"])
            except (TypeError, ValueError):
                raise AttachError("هدف عددی پیشنهادی معتبر نیست.") from None
            if target not in explicit_numbers:
                raise AttachError("هدف عددی باید از گفتهٔ خودتان آمده باشد.")
            if target < 0:
                raise AttachError("هدف عددی نمی‌تواند منفی باشد.")
            row["metric_target"] = target
        if level == WorkItem.OKR_KEY_RESULT and raw.get("metric_unit"):
            row["metric_unit"] = str(raw["metric_unit"])[:32]
        temps.add(temp_id)
        levels[temp_id] = level
        counts[level] += 1
        clean.append(row)

    if not counts[WorkItem.OKR_KEY_RESULT] or not counts[WorkItem.OKR_INITIATIVE]:
        raise AttachError("برای رسیدن به کارهای روزانه، نتیجه و ابتکار عمل لازم است.")
    task_count = counts[WorkItem.OKR_TASK]
    if task_count < 3 or task_count > 5:
        raise AttachError("پیشنهاد باید سه تا پنج کار از فهرست شما داشته باشد.")
    return clean


def propose_onboarding_hierarchy(
    *, workspace: Workspace, focus: WorkItem, brain_dump: str, llm=None
) -> dict:
    system = (
        "You organize a user's work into the user's existing objective, key results, initiatives, and tasks. "
        "Return only one JSON object with keys reasoning and ops. Never make IDs. Do not invent numeric targets "
        "or current progress. Every task must represent one user-provided line. Use create ops only."
    )
    user = {
        "focus_objective": {"id": str(focus.pk), "title": focus.title},
        "brain_dump": brain_dump,
        "requirements": {
            "ops": "ordered list of create objects",
            "levels": ["key_result", "initiative", "task"],
            "parenting": "key_result under focus objective; initiative under key_result; task under initiative",
            "task_count": "exactly one task per non-empty brain_dump line (3 to 5)",
            "temp_id": "unique short ASCII identifier per new node",
            "metric_target": "include only if the user stated that exact number as a target; otherwise null or omit",
            "metric_current": "never include",
        },
    }
    parsed = propose_json(
            workspace=workspace, decision_key="proposal.onboarding_hierarchy",
            observed=user, explicit={"focus_id": str(focus.pk)}, subject_id=str(focus.pk),
            graph=[{"id": str(focus.pk), "title": focus.title[:300], "okr_level": focus.okr_level}],
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": json.dumps(user, ensure_ascii=False)},
            ],
            validator=lambda data: {
                "ops": sanitize_onboarding_ops(data.get("ops"), workspace=workspace, focus_id=str(focus.pk), brain_dump=brain_dump),
                "reasoning": str(data.get("reasoning") or "")[:800],
            }, llm=llm or (lambda **kwargs: complete_json(return_result=True, **kwargs)),
        )
    ops = parsed.get("ops") or []
    return {
        "action": "batch",
        "focus_id": str(focus.pk),
        "reject_count": 0,
        "model": parsed.get("_actual_model") or choose_model("easy").model,
        "reasoning_effort": "medium",
        "ops": ops,
        "reasoning": str(parsed.get("reasoning") or "").strip()[:800],
        **decision_metadata(parsed),
    }
