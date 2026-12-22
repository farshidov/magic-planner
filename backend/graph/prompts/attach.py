"""Prompt layers for hierarchy attach. Model proposes; code writes."""

from __future__ import annotations

import json

from ..hierarchy import RULES_FA, gap_levels

GENERAL = (
    "تو مربی ساختار کار هستی. کاربر الان چه می‌کند را به آنچه می‌خواهد وصل کن. "
    "اگر نتیجه کلیدی یا ابتکار موجود مناسب است، همان را دوباره استفاده کن و گره تازه نساز. "
    "اگر این کار مال این هدف نیست، هدف و/یا نتیجه کلیدی و/یا ابتکار تازه پیشنهاد بده. "
    "شناسه موجود در گراف را از خودت نساز؛ برای گره تازه فقط temp_id مثل new_kr یا new_ini. "
    "هر یال باید قانون لایه‌ها را رعایت کند. فعلیِ نتیجه کلیدی را خودت پر نکن (سرور صفر می‌گذارد). "
    "خروجی فقط JSON با کلیدهای reasoning (فارسی کوتاه) و ops."
)

OPS_SHAPE = (
    "ops آرایه‌ای از دستورها به ترتیب اجرا: "
    '{"op":"create","temp_id":"new_kr","okr_level":"key_result","parent_id":"<uuid یا temp>","title":"..."} '
    'یا {"op":"reparent","item_id":"<uuid موجود>","parent_id":"<uuid یا temp>"}. '
    "آخرین دستور باید کارت کشیده‌شده را به والد نهایی وصل کند."
)


def rules_block() -> str:
    return RULES_FA + " " + OPS_SHAPE


def intent_block(*, child_title: str, child_level: str, parent_title: str, parent_level: str, gaps: list[str]) -> str:
    gap_txt = "، ".join(gaps) if gaps else "هیچ"
    return (
        f"کاربر «{child_title}» ({child_level}) را روی «{parent_title}» ({parent_level}) انداخت. "
        f"لایه‌های جاافتاده: {gap_txt}."
    )


def graph_block(rows: list[dict]) -> str:
    compact = [
        {
            "id": r["id"],
            "title": r["title"],
            "okr_level": r["okr_level"],
            "parent_id": r["parent_id"],
            "status": r["status"],
        }
        for r in rows
    ]
    tasks = [r["title"] for r in rows if (r.get("okr_level") or "task") == "task"]
    return (
        "گراف فعلی (فشرده):\n"
        + json.dumps(compact, ensure_ascii=False)
        + "\nعنوان همه وظایف:\n"
        + json.dumps(tasks, ensure_ascii=False)
    )


def reject_user_message() -> str:
    return (
        "کاربر این پیشنهاد را رد کرد. با همان نیت اتصال، پیشنهاد بهتری بده. "
        "گره‌های قبلی را تکرار نکن اگر ضعیف بودند؛ از گراف موجود بیشتر استفاده کن."
    )


def system_message() -> str:
    return f"{GENERAL}\n\nقوانین:\n{rules_block()}"


def first_user_message(
    *,
    child_title: str,
    child_level: str,
    parent_title: str,
    parent_level: str,
    rows: list[dict],
) -> str:
    gaps = gap_levels(child_level, parent_level)
    return (
        intent_block(
            child_title=child_title,
            child_level=child_level,
            parent_title=parent_title,
            parent_level=parent_level,
            gaps=gaps,
        )
        + "\n\n"
        + graph_block(rows)
    )
