from __future__ import annotations

import json
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from execution.models import ExecutionRecord
from graph.models import Draft, WorkItem

from .models import (
    ExperimentAction,
    StrategicCommitment,
    StrategyExperiment,
    StrategyExperimentEvaluation,
)
from .services import PlanningMutationError, commitment_data, set_commitment, task_data


def _source_snapshot(workspace, item_ids):
    unique_ids = {str(item_id) for item_id in item_ids}
    return {
        str(row["id"]): row["updated_at"].isoformat()
        for row in WorkItem.objects.filter(workspace=workspace, id__in=unique_ids).values("id", "updated_at")
    }


def _assert_source_current(workspace, revision_map, item_ids, *, lock=False):
    ids = {str(item_id) for item_id in item_ids}
    expected = {item_id: revision_map.get(item_id) for item_id in ids}
    rows = WorkItem.objects.filter(workspace=workspace, id__in=ids)
    if lock:
        rows = rows.select_for_update()
    current = {str(row["id"]): row["updated_at"].isoformat() for row in rows.values("id", "updated_at")}
    if any(value is None for value in expected.values()) or current != expected:
        raise PlanningMutationError("stale_revision", "کارها از زمان پیش‌نویس تغییر کرده‌اند. تغییرها را دوباره بررسی کنید.", status_code=409)


def _hierarchy_ids(items):
    ids = set()
    for item in items:
        current = item
        while current is not None:
            ids.add(current.pk)
            current = current.parent
    return ids


def _task_key_result(task, day=None):
    if task.okr_level != WorkItem.OKR_TASK or task.status not in WorkItem.STATUS_ACTIVE:
        return None
    if day is not None and task.defer_on and task.defer_on > day:
        return None
    initiative = task.parent
    key_result = initiative.parent if initiative else None
    objective = key_result.parent if key_result else None
    if not (
        initiative and initiative.okr_level == WorkItem.OKR_INITIATIVE
        and key_result and key_result.okr_level == WorkItem.OKR_KEY_RESULT
        and objective and objective.okr_level == WorkItem.OKR_OBJECTIVE
        and initiative.status in WorkItem.STATUS_ACTIVE
        and key_result.status in WorkItem.STATUS_ACTIVE
        and objective.status in WorkItem.STATUS_ACTIVE
    ):
        return None
    return key_result


def _validate_experiment_inputs(workspace, user, values, *, allowed_action_ids=None):
    key_result = WorkItem.objects.filter(
        workspace=workspace,
        pk=values["key_result_id"],
        okr_level=WorkItem.OKR_KEY_RESULT,
        status__in=WorkItem.STATUS_ACTIVE,
    ).select_related("parent").first()
    if key_result is None or not key_result.parent or key_result.parent.status not in WorkItem.STATUS_ACTIVE:
        raise PlanningMutationError("key_result_unavailable", "نتیجهٔ کلیدی فعال و معتبری انتخاب کنید.", status_code=400)
    if key_result.parent.okr_level != WorkItem.OKR_OBJECTIVE:
        raise PlanningMutationError("key_result_unavailable", "نتیجهٔ کلیدی باید زیر یک هدف فعال باشد.", status_code=400)
    actions = values.get("actions") or []
    if not 2 <= len(actions) <= 5:
        raise PlanningMutationError("experiment_action_count", "آزمایش باید دو تا پنج اقدام داشته باشد.", status_code=400)
    action_ids = [str(action["work_item_id"]) for action in actions]
    if len(set(action_ids)) != len(action_ids):
        raise PlanningMutationError("experiment_action_duplicate", "هر کار را فقط یک بار به آزمایش اضافه کنید.", status_code=400)
    if allowed_action_ids is not None and not set(action_ids).issubset(allowed_action_ids):
        raise PlanningMutationError("experiment_action_not_proposed", "پیش‌نویس فقط می‌تواند از میان کارهای اولیه استفاده کند.", status_code=409)
    tasks = list(
        WorkItem.objects.filter(workspace=workspace, pk__in=action_ids)
        .select_related("parent__parent__parent")
    )
    by_id = {str(task.pk): task for task in tasks}
    if len(by_id) != len(action_ids):
        raise PlanningMutationError("task_unavailable", "یکی از کارها دیگر در دسترس نیست.", status_code=400)
    for action in actions:
        task = by_id[str(action["work_item_id"])]
        task_key_result = _task_key_result(task)
        if task_key_result is None or task_key_result.pk != key_result.pk:
            raise PlanningMutationError("task_outside_key_result", "همهٔ اقدام‌ها باید کارهای فعال زیر همین نتیجهٔ کلیدی باشند.", status_code=400)
        if action.get("role") not in {value for value, _label in ExperimentAction.ROLE_CHOICES}:
            raise PlanningMutationError("experiment_action_role_invalid", "نقش یکی از اقدام‌ها معتبر نیست.", status_code=400)
    return key_result, by_id


def create_experiment_draft(workspace, user, values, request=None):
    if values["review_at"] <= timezone.now():
        raise PlanningMutationError("review_time_invalid", "زمان بازبینی باید در آینده باشد.", status_code=400)
    key_result, tasks = _validate_experiment_inputs(workspace, user, values)
    action_values = [
        {"work_item_id": str(action["work_item_id"]), "role": action["role"]}
        for action in values["actions"]
    ]
    payload = {
        "action": "create_strategy_experiment",
        "key_result_id": str(key_result.pk),
        "title": values["title"],
        "hypothesis": values["hypothesis"],
        "success_signal_text": values["success_signal_text"],
        "success_signal_schema": values.get("success_signal_schema"),
        "review_at": values["review_at"].isoformat(),
        "actions": action_values,
    }
    task_ids = _hierarchy_ids([key_result, *tasks.values()])
    draft = Draft.objects.create(
        workspace=workspace,
        kind=Draft.KIND_EXPERIMENT,
        payload=payload,
        source="weekly_review",
        provenance={"origin": "user_authored", "policy_version": "strategy-experiment-v1"},
        source_revisions=_source_snapshot(workspace, task_ids),
        expires_at=timezone.now() + timedelta(minutes=getattr(settings, "DRAFT_TTL_MINUTES", 30)),
    )
    return draft


def create_experiment_update_draft(workspace, user, experiment, values):
    if experiment.lifecycle != StrategyExperiment.LIFECYCLE_DRAFT or experiment.evaluation_history.exists():
        raise PlanningMutationError("experiment_not_editable", "فقط آزمایش پیش‌نویس و ارزیابی‌نشده قابل ویرایش است.", status_code=409)
    if experiment.updated_at != values["expected_updated_at"]:
        raise PlanningMutationError("stale_revision", "آزمایش هم‌زمان تغییر کرده است. تازه‌سازی کنید.", status_code=409)
    if values["review_at"] <= timezone.now():
        raise PlanningMutationError("review_time_invalid", "زمان بازبینی باید در آینده باشد.", status_code=400)
    candidate = {
        **values,
        "key_result_id": experiment.key_result_id,
    }
    key_result, tasks = _validate_experiment_inputs(workspace, user, candidate)
    payload = {
        "action": "update_strategy_experiment",
        "experiment_id": str(experiment.pk),
        "expected_updated_at": experiment.updated_at.isoformat(),
        "key_result_id": str(key_result.pk),
        "title": values["title"],
        "hypothesis": values["hypothesis"],
        "success_signal_text": values["success_signal_text"],
        "success_signal_schema": values.get("success_signal_schema"),
        "review_at": values["review_at"].isoformat(),
        "actions": [
            {"work_item_id": str(action["work_item_id"]), "role": action["role"]}
            for action in values["actions"]
        ],
    }
    revisions = _hierarchy_ids([key_result, *tasks.values()])
    return Draft.objects.create(
        workspace=workspace,
        kind=Draft.KIND_EXPERIMENT,
        payload=payload,
        source="weekly_review",
        provenance={"origin": "user_edited", "policy_version": "strategy-experiment-v1"},
        source_revisions=_source_snapshot(workspace, revisions),
        expires_at=timezone.now() + timedelta(minutes=getattr(settings, "DRAFT_TTL_MINUTES", 30)),
    )


def experiment_data(experiment):
    actions = list(experiment.actions.select_related("work_item").order_by("ordinal"))
    history = list(experiment.evaluation_history.order_by("-sequence")[:20])
    return {
        "id": str(experiment.pk),
        "key_result": {"id": str(experiment.key_result_id), "title": experiment.key_result.title},
        "title": experiment.title,
        "hypothesis": experiment.hypothesis,
        "success_signal_text": experiment.success_signal_text,
        "success_signal_schema": experiment.success_signal_schema,
        "lifecycle": experiment.lifecycle,
        "evaluation": experiment.evaluation,
        "started_at": experiment.started_at.isoformat() if experiment.started_at else None,
        "review_at": experiment.review_at.isoformat(),
        "ended_at": experiment.ended_at.isoformat() if experiment.ended_at else None,
        "evidence_summary": experiment.evidence_summary,
        "created_at": experiment.created_at.isoformat(),
        "updated_at": experiment.updated_at.isoformat(),
        "actions": [
            {"id": str(row.pk), "work_item": {"id": str(row.work_item_id), "title": row.work_item.title}, "ordinal": row.ordinal, "role": row.role}
            for row in actions
        ],
        "evaluation_history": [
            {
                "id": str(row.pk), "sequence": row.sequence, "evaluation": row.evaluation,
                "evidence_summary": row.evidence_summary,
                "evidence_snapshot": row.evidence_snapshot,
                "evaluated_at": row.evaluated_at.isoformat(),
            }
            for row in history
        ],
    }


def apply_experiment_draft(workspace, user, draft, accepted):
    from .advanced_serializers import ApplyExperimentDraftSerializer

    serializer = ApplyExperimentDraftSerializer(data=accepted)
    if not serializer.is_valid():
        raise PlanningMutationError("proposal_invalid", serializer.errors, status_code=400)
    accepted = serializer.validated_data
    if draft.kind != Draft.KIND_EXPERIMENT:
        raise PlanningMutationError("draft_kind_invalid", "این پیش‌نویس آزمایش راهبردی نیست.", status_code=409)
    if accepted.get("action") == "update_strategy_experiment":
        return _apply_experiment_update(workspace, user, draft, accepted)
    if accepted.get("action") != "create_strategy_experiment":
        raise PlanningMutationError("draft_kind_invalid", "این پیش‌نویس آزمایش راهبردی نیست.", status_code=409)
    original_action_ids = {str(row["work_item_id"]) for row in draft.payload.get("actions", [])}
    values = {
        **draft.payload,
        **accepted,
        "key_result_id": draft.payload["key_result_id"],
        "actions": accepted.get("actions", draft.payload["actions"]),
    }
    accepted_action_ids = [str(row.get("work_item_id")) for row in values["actions"]]
    for field_name, maximum in (("title", 200), ("hypothesis", 1200), ("success_signal_text", 500)):
        value = str(values.get(field_name) or "").strip()
        if not value or len(value) > maximum:
            raise PlanningMutationError("experiment_field_invalid", "یکی از فیلدهای آزمایش خالی یا بیش از اندازه بلند است.", status_code=400)
        values[field_name] = value
    signal_schema = values.get("success_signal_schema")
    if signal_schema is not None and (not isinstance(signal_schema, dict) or len(json.dumps(signal_schema, ensure_ascii=False)) > 2000):
        raise PlanningMutationError("success_signal_schema_invalid", "ساختار نشانهٔ نتیجه معتبر نیست.", status_code=400)
    key_result, tasks = _validate_experiment_inputs(
        workspace, user, values, allowed_action_ids=original_action_ids
    )
    _assert_source_current(
        workspace,
        draft.source_revisions,
        _hierarchy_ids([key_result, *tasks.values()]),
        lock=True,
    )
    review_at = values.get("review_at")
    if isinstance(review_at, str):
        from django.utils.dateparse import parse_datetime

        review_at = parse_datetime(review_at)
    if review_at is None or timezone.is_naive(review_at):
        raise PlanningMutationError("review_time_invalid", "زمان بازبینی باید شامل منطقهٔ زمانی باشد.", status_code=400)
    if review_at <= timezone.now():
        raise PlanningMutationError("review_time_invalid", "زمان بازبینی باید در آینده باشد.", status_code=400)
    with transaction.atomic():
        experiment = StrategyExperiment.objects.create(
            workspace=workspace,
            created_by=user,
            key_result=key_result,
            title=values["title"].strip()[:200],
            hypothesis=values["hypothesis"].strip()[:1200],
            success_signal_text=values["success_signal_text"].strip()[:500],
            success_signal_schema=values.get("success_signal_schema"),
            review_at=review_at,
        )
        action_rows = []
        for ordinal, action in enumerate(values["actions"], start=1):
            task = tasks[str(action["work_item_id"])]
            action_rows.append(ExperimentAction(
                workspace=workspace,
                experiment=experiment,
                work_item=task,
                ordinal=ordinal,
                role=action["role"],
            ))
        ExperimentAction.objects.bulk_create(action_rows)
    return experiment


def _apply_experiment_update(workspace, user, draft, accepted):
    from django.utils.dateparse import parse_datetime

    experiment_id = draft.payload.get("experiment_id")
    if not experiment_id or str(accepted.get("experiment_id")) != str(experiment_id):
        raise PlanningMutationError("draft_kind_invalid", "شناسهٔ آزمایش با پیش‌نویس هم‌خوان نیست.", status_code=409)
    expected_revision = accepted.get("expected_updated_at")
    proposal_revision = parse_datetime(draft.payload.get("expected_updated_at", ""))
    if expected_revision != proposal_revision:
        raise PlanningMutationError("proposal_invalid", "نسخهٔ مورد انتظار با پیش‌نویس هم‌خوان نیست.", status_code=409)
    original_action_ids = {str(row["work_item_id"]) for row in draft.payload.get("actions", [])}
    values = {
        **draft.payload,
        **accepted,
        "key_result_id": draft.payload["key_result_id"],
        "actions": accepted.get("actions", draft.payload["actions"]),
    }
    action_ids = [str(row["work_item_id"]) for row in values["actions"]]
    for field_name, maximum in (("title", 200), ("hypothesis", 1200), ("success_signal_text", 500)):
        value = str(values.get(field_name) or "").strip()
        if not value or len(value) > maximum:
            raise PlanningMutationError("experiment_field_invalid", "یکی از فیلدهای آزمایش خالی یا بیش از اندازه بلند است.", status_code=400)
        values[field_name] = value
    signal_schema = values.get("success_signal_schema")
    if signal_schema is not None and (not isinstance(signal_schema, dict) or len(json.dumps(signal_schema, ensure_ascii=False)) > 2000):
        raise PlanningMutationError("success_signal_schema_invalid", "ساختار نشانهٔ نتیجه معتبر نیست.", status_code=400)
    key_result, tasks = _validate_experiment_inputs(
        workspace, user, values, allowed_action_ids=original_action_ids
    )
    _assert_source_current(
        workspace,
        draft.source_revisions,
        _hierarchy_ids([key_result, *tasks.values()]),
        lock=True,
    )
    review_at = values.get("review_at")
    if isinstance(review_at, str):
        from django.utils.dateparse import parse_datetime

        review_at = parse_datetime(review_at)
    if review_at is None or timezone.is_naive(review_at) or review_at <= timezone.now():
        raise PlanningMutationError("review_time_invalid", "زمان بازبینی باید در آینده و همراه منطقهٔ زمانی باشد.", status_code=400)
    with transaction.atomic():
        row = StrategyExperiment.objects.select_for_update().filter(workspace=workspace, pk=experiment_id).first()
        if row is None:
            raise PlanningMutationError("experiment_unavailable", "آزمایش پیدا نشد.", status_code=404)
        if row.updated_at != expected_revision:
            raise PlanningMutationError("stale_revision", "آزمایش هم‌زمان تغییر کرده است. تازه‌سازی کنید.", status_code=409)
        if row.lifecycle != StrategyExperiment.LIFECYCLE_DRAFT or row.evaluation_history.exists():
            raise PlanningMutationError("experiment_not_editable", "فقط آزمایش پیش‌نویس و ارزیابی‌نشده قابل ویرایش است.", status_code=409)
        row.title = values["title"]
        row.hypothesis = values["hypothesis"]
        row.success_signal_text = values["success_signal_text"]
        row.success_signal_schema = values.get("success_signal_schema")
        row.review_at = review_at
        row.save(update_fields=["title", "hypothesis", "success_signal_text", "success_signal_schema", "review_at", "updated_at"])
        row.actions.all().delete()
        ExperimentAction.objects.bulk_create([
            ExperimentAction(
                workspace=workspace,
                experiment=row,
                work_item=tasks[str(action["work_item_id"])],
                ordinal=ordinal,
                role=action["role"],
            )
            for ordinal, action in enumerate(values["actions"], start=1)
        ])
    return row


def transition_experiment(workspace, experiment, *, lifecycle, expected_updated_at):
    with transaction.atomic():
        row = StrategyExperiment.objects.select_for_update().filter(workspace=workspace, pk=experiment.pk).first()
        if row is None:
            raise PlanningMutationError("experiment_unavailable", "آزمایش پیدا نشد.", status_code=404)
        if row.updated_at != expected_updated_at:
            raise PlanningMutationError("stale_revision", "آزمایش هم‌زمان تغییر کرده است. تازه‌سازی کنید.", status_code=409)
        allowed = {
            StrategyExperiment.LIFECYCLE_DRAFT: {StrategyExperiment.LIFECYCLE_ACTIVE, StrategyExperiment.LIFECYCLE_ABANDONED},
            StrategyExperiment.LIFECYCLE_ACTIVE: {StrategyExperiment.LIFECYCLE_COMPLETED, StrategyExperiment.LIFECYCLE_ABANDONED},
            StrategyExperiment.LIFECYCLE_COMPLETED: set(),
            StrategyExperiment.LIFECYCLE_ABANDONED: set(),
        }
        if lifecycle not in allowed[row.lifecycle]:
            raise PlanningMutationError("experiment_transition_invalid", "این تغییر وضعیت برای آزمایش مجاز نیست.", status_code=409)
        now = timezone.now()
        row.lifecycle = lifecycle
        if lifecycle == StrategyExperiment.LIFECYCLE_ACTIVE:
            row.started_at = now
            row.key_result_current_at_start = row.key_result.metric_current
            row.key_result_target_at_start = row.key_result.metric_target
        else:
            row.ended_at = now
        row.save(update_fields=[
            "lifecycle", "started_at", "ended_at", "key_result_current_at_start",
            "key_result_target_at_start", "updated_at",
        ])
        return row


def _evaluation_evidence_snapshot(experiment):
    action_ids = list(experiment.actions.values_list("work_item_id", flat=True))
    now = timezone.now()
    start = experiment.started_at or experiment.created_at
    start_day = timezone.localtime(start).date()
    end_day = timezone.localtime(now).date()
    commitments = list(StrategicCommitment.objects.filter(
        workspace=experiment.workspace,
        task_id__in=action_ids,
        date__gte=start_day,
        date__lte=end_day,
    ).values_list("status", flat=True))
    records = list(ExecutionRecord.objects.filter(
        workspace=experiment.workspace,
        task_id__in=action_ids,
        reported_on__gte=start_day,
        reported_on__lte=end_day,
        kind__in=["checkin", "correction"],
        corrections__isnull=True,
        undo_record__isnull=True,
    ).distinct().values_list("result", flat=True))
    return {
        "window_start": start_day.isoformat(),
        "window_end": end_day.isoformat(),
        "action_count": len(action_ids),
        "commitments": {
            "planned": commitments.count(StrategicCommitment.STATUS_PLANNED),
            "active": commitments.count(StrategicCommitment.STATUS_ACTIVE),
            "completed": commitments.count(StrategicCommitment.STATUS_COMPLETED),
            "missed": commitments.count(StrategicCommitment.STATUS_MISSED),
        },
        "execution_reports": {
            "done": records.count(ExecutionRecord.RESULT_DONE),
            "partly": records.count(ExecutionRecord.RESULT_PARTLY),
            "did_not_start": records.count(ExecutionRecord.RESULT_DID_NOT_START),
        },
        "key_result_current_at_review": experiment.key_result.metric_current,
        "key_result_target_at_review": experiment.key_result.metric_target,
        "key_result_current_at_start": experiment.key_result_current_at_start,
        "key_result_change_since_start": (
            experiment.key_result.metric_current - experiment.key_result_current_at_start
            if experiment.key_result.metric_current is not None and experiment.key_result_current_at_start is not None
            else None
        ),
        "note": "Counts are observations only and do not establish that the experiment caused an outcome.",
    }


def evaluate_experiment(workspace, user, experiment, *, evaluation, evidence_summary, expected_updated_at):
    with transaction.atomic():
        row = StrategyExperiment.objects.select_for_update().filter(workspace=workspace, pk=experiment.pk).first()
        if row is None:
            raise PlanningMutationError("experiment_unavailable", "آزمایش پیدا نشد.", status_code=404)
        if row.updated_at != expected_updated_at:
            raise PlanningMutationError("stale_revision", "آزمایش هم‌زمان تغییر کرده است. تازه‌سازی کنید.", status_code=409)
        if row.lifecycle == StrategyExperiment.LIFECYCLE_DRAFT:
            raise PlanningMutationError("experiment_not_started", "ابتدا آزمایش را شروع کنید.", status_code=409)
        if row.lifecycle == StrategyExperiment.LIFECYCLE_ACTIVE and timezone.now() < row.review_at:
            raise PlanningMutationError("experiment_review_not_due", "زمان بازبینی هنوز نرسیده است.", status_code=409)
        if row.lifecycle == StrategyExperiment.LIFECYCLE_ABANDONED:
            raise PlanningMutationError("experiment_abandoned", "آزمایش متوقف شده و قابل ارزیابی نیست.", status_code=409)
        history = row.evaluation_history.select_for_update().order_by("-sequence").first()
        sequence = (history.sequence if history else 0) + 1
        evidence = _evaluation_evidence_snapshot(row)
        StrategyExperimentEvaluation.objects.create(
            workspace=workspace,
            experiment=row,
            actor=user,
            sequence=sequence,
            evaluation=evaluation,
            evidence_summary=evidence_summary,
            evidence_snapshot=evidence,
            evaluated_at=timezone.now(),
        )
        row.evaluation = evaluation
        row.evidence_summary = evidence_summary
        row.save(update_fields=["evaluation", "evidence_summary", "updated_at"])
        return row


def create_weekly_adjustments_draft(workspace, user, *, week_start, adjustments):
    next_start = week_start + timedelta(days=7)
    next_end = next_start + timedelta(days=6)
    today = timezone.localdate()
    ops = []
    revisions_ids = set()
    for value in adjustments:
        day = value["date"]
        task_id = value.get("task_id")
        expected_id = value.get("expected_commitment_id")
        if not next_start <= day <= next_end or day < today:
            raise PlanningMutationError("selection_date_out_of_week", "تغییرها باید برای روزهای آیندهٔ همان هفته باشند.", status_code=400)
        current = StrategicCommitment.objects.filter(
            workspace=workspace,
            date=day,
            status__in=[StrategicCommitment.STATUS_PLANNED, StrategicCommitment.STATUS_ACTIVE],
        ).first()
        if current is None:
            current = StrategicCommitment.objects.filter(
                workspace=workspace,
                date=day,
                status__in=[StrategicCommitment.STATUS_COMPLETED, StrategicCommitment.STATUS_MISSED],
            ).order_by("-updated_at").first()
        current_id = current.pk if current else None
        actual_id = str(current_id) if current_id else None
        if actual_id != (str(expected_id) if expected_id else None):
            # Parentheses keep UUID-vs-string identity comparison explicit.
            raise PlanningMutationError("stale_revision", "تعهد آن روز تغییر کرده است. هفته را تازه‌سازی کنید.", status_code=409)
        if task_id is None:
            if current is None:
                continue
            if current.status in [StrategicCommitment.STATUS_COMPLETED, StrategicCommitment.STATUS_MISSED]:
                raise PlanningMutationError("commitment_not_editable", "تعهد انجام‌شده را نمی‌توان از این مرور تغییر داد.", status_code=409)
            ops.append({"date": day.isoformat(), "task_id": None, "expected_commitment_id": str(current.pk)})
            continue
        if current and current.status in [StrategicCommitment.STATUS_COMPLETED, StrategicCommitment.STATUS_MISSED]:
            raise PlanningMutationError("commitment_not_editable", "تعهد انجام‌شده را نمی‌توان از این مرور تغییر داد.", status_code=409)
        if current and str(current.task_id) == str(task_id):
            continue
        task = WorkItem.objects.filter(workspace=workspace, pk=task_id).select_related("parent__parent__parent").first()
        if task is None or _task_key_result(task, day) is None:
            raise PlanningMutationError("task_unavailable", "یکی از کارهای انتخاب‌شده دیگر آمادهٔ برنامه‌ریزی نیست.", status_code=409)
        revisions_ids.update(_hierarchy_ids([task]))
        ops.append({"date": day.isoformat(), "task_id": str(task.pk), "expected_commitment_id": str(current.pk) if current else None})
    if not ops:
        raise PlanningMutationError("no_weekly_changes", "تغییری برای تأیید انتخاب نشده است.", status_code=400)
    payload = {"action": "apply_weekly_adjustments", "week_start": week_start.isoformat(), "adjustments": ops}
    return Draft.objects.create(
        workspace=workspace,
        kind=Draft.KIND_WEEKLY_ADJUSTMENT,
        payload=payload,
        source="weekly_review",
        provenance={"origin": "user_edited", "policy_version": "weekly-adjustments-v1"},
        source_revisions=_source_snapshot(workspace, revisions_ids),
        expires_at=timezone.now() + timedelta(minutes=getattr(settings, "DRAFT_TTL_MINUTES", 30)),
    )


def apply_weekly_adjustments_draft(workspace, user, draft, accepted, request=None):
    from datetime import date
    from .advanced_serializers import ApplyWeeklyAdjustmentSerializer

    serializer = ApplyWeeklyAdjustmentSerializer(data=accepted)
    if not serializer.is_valid():
        raise PlanningMutationError("proposal_invalid", serializer.errors, status_code=400)
    accepted = serializer.validated_data

    if draft.kind != Draft.KIND_WEEKLY_ADJUSTMENT or accepted.get("action") != "apply_weekly_adjustments":
        raise PlanningMutationError("draft_kind_invalid", "این پیش‌نویس تغییر هفتگی نیست.", status_code=409)
    week_start = date.fromisoformat(draft.payload["week_start"])
    next_start = week_start + timedelta(days=7)
    next_end = next_start + timedelta(days=6)
    adjustments = accepted.get("adjustments", draft.payload.get("adjustments", []))
    if not adjustments:
        raise PlanningMutationError("no_weekly_changes", "همهٔ تغییرها رد شده‌اند؛ پیش‌نویس را ببندید.", status_code=400)
    days = [row["date"] for row in adjustments]
    if len(days) != len(set(days)):
        raise PlanningMutationError("duplicate_adjustment_day", "برای هر روز فقط یک تغییر اعمال کنید.", status_code=400)
    for row in adjustments:
        if not next_start <= row["date"] <= next_end or row["date"] < timezone.localdate():
            raise PlanningMutationError("selection_date_out_of_week", "تغییرها باید برای روزهای آیندهٔ همان هفته باشند.", status_code=400)
        if row.get("task_id") is None and row.get("expected_commitment_id") is None:
            raise PlanningMutationError("proposal_invalid", "تغییر روزانه باید کار یا تعهد مشخصی داشته باشد.", status_code=400)
    item_ids = [row["task_id"] for row in adjustments if row.get("task_id")]
    _assert_source_current(workspace, draft.source_revisions, item_ids)
    results = []
    for value in adjustments:
        day = value["date"]
        expected_id = value.get("expected_commitment_id")
        current = StrategicCommitment.objects.select_for_update().filter(
            workspace=workspace, date=day, status__in=[StrategicCommitment.STATUS_PLANNED, StrategicCommitment.STATUS_ACTIVE]
        ).first()
        actual_id = str(current.pk) if current else None
        if actual_id != (str(expected_id) if expected_id else None):
            raise PlanningMutationError("stale_revision", "تعهد آن روز پس از پیش‌نویس تغییر کرده است.", status_code=409)
        task_id = value.get("task_id")
        if task_id is None:
            if current is None:
                raise PlanningMutationError("stale_revision", "تعهدی برای لغو باقی نمانده است.", status_code=409)
            current.status = StrategicCommitment.STATUS_CANCELLED
            current.save(update_fields=["status", "updated_at"])
            results.append({"date": day.isoformat(), "cancelled_commitment_id": str(current.pk)})
            continue
        task = WorkItem.objects.filter(workspace=workspace, pk=task_id).select_related("parent__parent__parent").first()
        if task is None or _task_key_result(task, day) is None:
            raise PlanningMutationError("task_unavailable", "یکی از کارها دیگر آمادهٔ برنامه‌ریزی نیست.", status_code=409)
        _assert_source_current(workspace, draft.source_revisions, _hierarchy_ids([task]), lock=True)
        commitment, changed = set_commitment(
            workspace,
            user,
            task_id=task.pk,
            day=day,
            expected_id=current.pk if current else None,
            source=StrategicCommitment.SOURCE_WEEKLY_PLAN,
            request=request,
        )
        results.append({"date": day.isoformat(), "changed": changed, "commitment": commitment_data(commitment)})
    return results
