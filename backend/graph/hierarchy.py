"""OKR parent rules. The only place that knows which layer may hang under which.

هدف ← نتیجه کلیدی ← ابتکار عمل ← وظیفه
Orphans (parent=None) are allowed so capture can write a task first and
the tree can fill upward. A set parent must be the exact previous layer.
"""

from __future__ import annotations

LEVELS = ("objective", "key_result", "initiative", "task")

PARENT_OF = {
    "objective": None,
    "key_result": "objective",
    "initiative": "key_result",
    "task": "initiative",
}

RULES_FA = (
    "لایه‌ها به این ترتیبند و هیچ لایه‌ای را نمی‌توان پرید: "
    "هدف ← نتیجه کلیدی ← ابتکار عمل ← وظیفه. "
    "هدف فقط ریشه است (بدون والد). "
    "نتیجه کلیدی فقط زیر هدف. "
    "ابتکار عمل فقط زیر نتیجه کلیدی. "
    "وظیفه فقط زیر ابتکار عمل. "
    "کارت بدون والد مجاز است تا بعداً وصل شود."
)


def normalize_level(level: str | None) -> str:
    if level in PARENT_OF:
        return level
    return "task"


def can_attach(child_level: str | None, parent_level: str | None) -> bool:
    """True when this child may hang directly under this parent (or be an orphan)."""
    child = normalize_level(child_level)
    if parent_level is None:
        return True
    if child == "objective":
        return False
    return PARENT_OF.get(child) == parent_level


def gap_levels(child_level: str | None, parent_level: str | None) -> list[str]:
    """Missing intermediate layers when dropping child onto parent.

    task onto objective → [key_result, initiative]
    Legal or reverse/same-level drops → []
    """
    child = normalize_level(child_level)
    if can_attach(child, parent_level):
        return []
    if parent_level is None or parent_level not in LEVELS:
        return []
    try:
        parent_i = LEVELS.index(parent_level)
        child_i = LEVELS.index(child)
    except ValueError:
        return []
    if child_i <= parent_i:
        return []
    return list(LEVELS[parent_i + 1 : child_i])
