from __future__ import annotations

import re
import json
from datetime import timedelta
from typing import Iterable

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from ai.router import choose_model
from billing.ai_usage import record_usage_event

from analytics.flags import is_feature_enabled
from graph.hierarchy import can_attach
from graph.models import Draft, WorkItem, Workspace

# Common Persian glue words are deliberately ignored so a generic task does not
# accidentally attach to the first similarly named initiative.
_STOP = {"از", "به", "برای", "با", "در", "را", "و", "که", "یک", "این", "آن", "کار", "انجام", "کردن"}
_PUNCT = re.compile(r"[\u200c\u200d\u0640\u200b\W_]+", re.UNICODE)
_TRANSLATE = str.maketrans({"ي": "ی", "ى": "ی", "ك": "ک", "ة": "ه"})


def normalize_title(value: str) -> str:
    value = (value or "").translate(_TRANSLATE).replace("ۀ", "ه")
    value = re.sub(r"\s+", " ", value.replace("\u200c", " ")).strip().lower()
    return value


def _tokens(value: str) -> set[str]:
    clean = _PUNCT.sub(" ", normalize_title(value))
    return {token for token in clean.split() if len(token) > 1 and token not in _STOP}


def _eligible_initiatives(workspace: Workspace) -> Iterable[WorkItem]:
    return WorkItem.objects.filter(
        workspace=workspace,
        okr_level=WorkItem.OKR_INITIATIVE,
        status__in=WorkItem.STATUS_ACTIVE,
    ).select_related("parent", "parent__parent")


def _has_active_ancestry(item: WorkItem) -> bool:
    seen: set = set()
    parent = item.parent
    while parent is not None:
        if parent.pk in seen or parent.status not in WorkItem.STATUS_ACTIVE:
            return False
        seen.add(parent.pk)
        parent = parent.parent
    return True


def choose_candidate(task: WorkItem) -> tuple[WorkItem | None, float, str]:
    """Return one conservative, legal initiative match or no match."""
    task_tokens = _tokens(task.title)
    if len(task_tokens) < 2:
        return None, 0.0, "متن کار برای پیشنهاد کافی نیست."
    scored: list[tuple[float, WorkItem, set[str]]] = []
    for initiative in _eligible_initiatives(task.workspace):
        if not _has_active_ancestry(initiative) or not can_attach(task.okr_level, initiative.okr_level):
            continue
        ancestry_titles = [initiative.title]
        ancestor = initiative.parent
        while ancestor is not None and len(ancestry_titles) < 4:
            if ancestor.status not in WorkItem.STATUS_ACTIVE:
                ancestry_titles = []
                break
            ancestry_titles.append(ancestor.title)
            ancestor = ancestor.parent
        if not ancestry_titles:
            continue
        candidate_tokens = set().union(*(_tokens(title) for title in ancestry_titles))
        overlap = task_tokens & candidate_tokens
        if not overlap:
            continue
        # Require meaningful overlap and reward specificity over generic words.
        score = len(overlap) / max(1, len(task_tokens))
        score += min(0.2, len(overlap) * 0.03)
        scored.append((score, initiative, overlap))
    scored.sort(key=lambda row: (-row[0], str(row[1].pk)))
    if not scored:
        return None, 0.0, "ابتکار عمل مرتبطی پیدا نشد."
    best = scored[0]
    second = scored[1][0] if len(scored) > 1 else 0.0
    if best[0] < 0.5 or (len(scored) > 1 and best[0] - second < 0.12):
        return None, round(best[0], 3), "چند مسیر نزدیک است؛ فعلاً پیشنهادی نداریم."
    return best[1], round(min(best[0], 0.99), 3), f"اشتراک واژه‌های کلیدی: {'، '.join(sorted(best[2]))}"


def propose_goal_suggestion(task: WorkItem, *, return_metadata=False):
    """Bounded provider fallback; returns only an existing initiative id."""
    from ai.proposals import decision_metadata, propose_json
    from graph.attach_llm import complete_json_result

    candidates = list(_eligible_initiatives(task.workspace)[:24])
    context = [{"id": str(item.pk), "title": normalize_title(item.title)[:160]} for item in candidates]
    messages = [{"role": "system", "content": "یک ابتکار عمل موجود را انتخاب کن یا candidate_id=none برگردان. فقط JSON با candidate_id, confidence, reason."}, {"role": "user", "content": json.dumps({"task": normalize_title(task.title)[:240], "candidates": context}, ensure_ascii=False)}]
    def validate(data):
        candidate_id = str(data.get("candidate_id") or "none")
        if candidate_id in {"no_match", "none"}:
            return {"candidate_id": "none", "confidence": 0.0, "reason": str(data.get("reason") or "")[:240]}
        if candidate_id not in {str(item.pk) for item in candidates}:
            raise ValueError("unknown_candidate_id")
        return {"candidate_id": candidate_id, "confidence": min(1.0, max(0.0, float(data.get("confidence") or 0))), "reason": str(data.get("reason") or "")[:240]}
    graph = [{"id": str(task.pk), "title": task.title[:240]}]
    for item in candidates:
        current = item
        while current is not None and len(graph) < 64:
            if not any(row["id"] == str(current.pk) for row in graph):
                graph.append({"id": str(current.pk), "title": current.title[:160], "okr_level": current.okr_level})
            current = current.parent
    data = propose_json(
        workspace=task.workspace, decision_key="goal_suggestion", subject_id=str(task.pk),
        observed={"task": task.title[:240], "candidate_list_complete": len(candidates) < 24},
        explicit={"child_id": str(task.pk)}, graph=graph, options={row["id"]: row["title"] for row in context},
        messages=messages, validator=validate, effort="low",
        llm=lambda **kwargs: complete_json_result(timeout=int(getattr(settings, "GOAL_SUGGESTION_TIMEOUT_SECONDS", 12)), **kwargs),
    )
    metadata = decision_metadata(data)
    def result(item, confidence, reason):
        value = (item, confidence, reason)
        return (*value, metadata) if return_metadata else value
    candidate_id = str(data.get("candidate_id") or "")
    candidate = next((item for item in candidates if str(item.pk) == candidate_id), None)
    if candidate is None or not _has_active_ancestry(candidate) or not can_attach(task.okr_level, candidate.okr_level):
        return result(None, 0.0, "مدل مسیر موجود و مجازی پیشنهاد نکرد.")
    confidence = float(data.get("confidence") or 0)
    if confidence < 0 or confidence > 1:
        return result(None, 0.0, "اعتماد مدل نامعتبر بود.")
    return result(candidate, round(confidence, 3), str(data.get("reason") or "پیشنهاد بر اساس متن کار")[:240])


def _draft_for_task(task: WorkItem) -> Draft | None:
    return Draft.objects.filter(
        workspace=task.workspace,
        kind=Draft.KIND_GOAL_SUGGESTION,
        payload__child_id=str(task.pk),
        applied_at__isnull=True,
        expires_at__gt=timezone.now(),
    ).order_by("-created_at").first()


@transaction.atomic
def request_goal_suggestion(*, workspace: Workspace, task: WorkItem, source: str = "capture") -> dict:
    """Create at most one quiet suggestion for an existing orphan task."""
    if not is_feature_enabled(workspace, "goal_suggestions"):
        return {"status": "none"}
    task = WorkItem.objects.select_for_update().get(pk=task.pk, workspace=workspace)
    if task.okr_level != WorkItem.OKR_TASK or task.parent_id or task.status not in WorkItem.STATUS_ACTIVE:
        return {"status": "none"}
    revision = task.updated_at.isoformat()
    if task.goal_suggestion_revision == revision:
        return {"status": "none"}
    existing = _draft_for_task(task)
    if existing:
        return public_suggestion(existing)
    candidate, confidence, reason = choose_candidate(task)
    revision_map = {str(task.pk): task.updated_at.isoformat()}
    ancestor = candidate.parent if candidate else None
    while ancestor is not None:
        revision_map[str(ancestor.pk)] = ancestor.updated_at.isoformat()
        ancestor = ancestor.parent
    if candidate:
        draft = Draft.objects.create(
            workspace=workspace,
            kind=Draft.KIND_GOAL_SUGGESTION,
            payload={
                "action": "reparent",
                "child_id": str(task.pk),
                "parent_id": str(candidate.pk),
                "confidence": confidence,
                "reason": reason[:240],
                "source": source[:24],
            },
            source="goal_suggestion",
            validation={"valid": True, "validator": "goal_suggestion_v1"},
            provenance={"source": source[:24]},
            source_revisions=revision_map | {str(candidate.pk): candidate.updated_at.isoformat()},
            expires_at=timezone.now() + timedelta(minutes=getattr(settings, "DRAFT_TTL_MINUTES", 30)),
        )
        task.goal_suggestion_revision = revision
        WorkItem.objects.filter(pk=task.pk).update(goal_suggestion_revision=revision)
        return public_suggestion(draft)
    # Optional asynchronous fallback is intentionally enqueue-only. Provider work
    # is performed by the existing proposal worker and never blocks capture.
    if getattr(settings, "ASYNC_PROPOSALS_ENABLED", False) and getattr(settings, "OPENAI_API_KEY", ""):
        from jobs.services import create_goal_suggestion_job
        return create_goal_suggestion_job(workspace=workspace, user=workspace.owner, task=task, source=source)
    task.goal_suggestion_revision = revision
    WorkItem.objects.filter(pk=task.pk).update(goal_suggestion_revision=revision)
    return {"status": "none"}


def public_suggestion(draft: Draft) -> dict:
    payload = draft.payload
    return {
        "status": "ready",
        "draft_id": str(draft.pk),
        "kind": draft.kind,
        "child_id": payload.get("child_id"),
        "parent_id": payload.get("parent_id"),
        "confidence": payload.get("confidence", 0),
        "reason": payload.get("reason", ""),
        "source": payload.get("source", ""),
        "expires_at": draft.expires_at.isoformat(),
        "needs_confirm": True,
        "decision": (draft.validation or {}).get("decision"),
    }
