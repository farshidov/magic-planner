from collections import Counter
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from accounts.permissions import CanUsePlanner
from analytics.events import record_product_event
from graph.idempotency import remember_response, replay_or_lock
from graph.models import WorkItem, Workspace
from .models import StrategicCommitment, WeeklyReview
from .recommendations import eligible_strategic_tasks
from .recommendations import rank_must_win_candidates
from analytics.flags import is_feature_enabled
from .review_serializers import WeeklyReviewSubmitSerializer
from .services import PlanningMutationError, commitment_data, task_data
from .review_services import save_weekly_review
from .commitment_views import _check_flag, _error, _feature_off, _workspace

PERMISSIONS = [IsAuthenticated, CanUsePlanner]
COUNTED_COMMITMENT_STATUSES = (
    StrategicCommitment.STATUS_PLANNED,
    StrategicCommitment.STATUS_ACTIVE,
    StrategicCommitment.STATUS_COMPLETED,
    StrategicCommitment.STATUS_MISSED,
)
WEEKDAY_NAMES = ("شنبه", "یکشنبه", "دوشنبه", "سه‌شنبه", "چهارشنبه", "پنجشنبه", "جمعه")


def _saturday(day: date) -> date:
    return day - timedelta(days=(day.weekday() - 5) % 7)


def _zone(name: str | None = None):
    try:
        return ZoneInfo(name) if name else timezone.get_current_timezone()
    except (ValueError, ZoneInfoNotFoundError):
        return timezone.get_current_timezone()


def _effective_records(workspace, start: date, end: date):
    return list(
        workspace.execution_records.filter(
            reported_on__gte=start,
            reported_on__lte=end,
            kind__in=["checkin", "correction"],
            corrections__isnull=True,
            undo_record__isnull=True,
        )
        .select_related("task", "commitment")
        .distinct()
    )


def _summary(workspace, week_start: date, review: WeeklyReview | None):
    week_end = week_start + timedelta(days=6)
    next_start = week_start + timedelta(days=7)
    next_end = next_start + timedelta(days=6)
    zone_name = review.timezone_name if review else timezone.get_current_timezone_name()
    zone = _zone(zone_name)
    commitments = list(
        StrategicCommitment.objects.filter(
            workspace=workspace,
            date__gte=week_start,
            date__lte=week_end,
            status__in=COUNTED_COMMITMENT_STATUSES,
        ).select_related("task__parent__parent")
    )
    completed_commitments = sum(row.status == StrategicCommitment.STATUS_COMPLETED for row in commitments)
    planned_count = len(commitments)
    records = _effective_records(workspace, week_start, week_end)

    start_at = timezone.make_aware(datetime.combine(week_start, time.min), zone)
    end_at = timezone.make_aware(datetime.combine(next_start, time.min), zone)
    key_results_updated = WorkItem.objects.filter(
        workspace=workspace,
        okr_level=WorkItem.OKR_KEY_RESULT,
        metric_current_changed_at__gte=start_at,
        metric_current_changed_at__lt=end_at,
    ).count()

    continuity_start = week_start - timedelta(days=21)
    recent_completed_dates = set(
        StrategicCommitment.objects.filter(
            workspace=workspace,
            date__gte=continuity_start,
            date__lte=week_end,
            status=StrategicCommitment.STATUS_COMPLETED,
        ).values_list("date", flat=True)
    )
    active_weeks = sum(
        any(start <= committed_day <= start + timedelta(days=6) for committed_day in recent_completed_dates)
        for start in (continuity_start, continuity_start + timedelta(days=7), continuity_start + timedelta(days=14), week_start)
    )

    strategic_records = [row for row in records if row.commitment_id]
    patterns = Counter((row.reported_on.weekday() + 2) % 7 for row in strategic_records)
    pattern = None
    if len(strategic_records) >= 3 and patterns:
        top_day, count = patterns.most_common(1)[0]
        if count >= 2:
            pattern = {"code": "strategic_activity_day", "text": f"بیشترین گزارش اجرای راهبردی شما در {WEEKDAY_NAMES[top_day]} ثبت شد."}

    completed_strategic = [
        row for row in commitments
        if row.status == StrategicCommitment.STATUS_COMPLETED
    ]
    linked_kr_ids = set()
    for commitment in completed_strategic:
        initiative = commitment.task.parent
        key_result = initiative.parent if initiative else None
        if key_result and key_result.okr_level == WorkItem.OKR_KEY_RESULT:
            linked_kr_ids.add(key_result.pk)
    updated_linked_kr_ids = set(WorkItem.objects.filter(
        workspace=workspace,
        pk__in=linked_kr_ids,
        metric_current_changed_at__gte=start_at,
        metric_current_changed_at__lt=end_at,
    ).values_list("pk", flat=True))
    mismatch_detected = bool(linked_kr_ids and not updated_linked_kr_ids)
    reflection_needed = mismatch_detected
    summary_facts = []
    if planned_count:
        summary_facts.append(f"{completed_commitments} از {planned_count} تعهد راهبردی انجام شد.")
    else:
        summary_facts.append("این هفته تعهد راهبردی‌ای برنامه‌ریزی نشده بود.")
    if records:
        summary_facts.append(f"{len(records)} گزارش اجرای ثبت‌شده وجود دارد.")
    if key_results_updated:
        summary_facts.append(f"{key_results_updated} نتیجهٔ کلیدی به‌روز شد.")
    if any(row.duration_source == "user_reported" and row.actual_minutes for row in records):
        summary_facts.append(
            f"{sum(row.actual_minutes or 0 for row in records if row.duration_source == 'user_reported')} دقیقه زمانِ ثبت‌شدهٔ خودتان گزارش شد."
        )
    days = []
    active_by_date = {
        row.date: row
        for row in StrategicCommitment.objects.filter(
            workspace=workspace,
            date__gte=next_start,
            date__lte=next_end,
            status__in=[StrategicCommitment.STATUS_PLANNED, StrategicCommitment.STATUS_ACTIVE, StrategicCommitment.STATUS_COMPLETED],
        ).select_related("task")
    }
    for offset in range(7):
        day = next_start + timedelta(days=offset)
        eligible = eligible_strategic_tasks(workspace, day)
        ranked, _focus = rank_must_win_candidates(workspace, day)
        current_commitment = active_by_date.get(day)
        days.append({
            "date": day.isoformat(),
            "commitment": commitment_data(current_commitment) if current_commitment else None,
            "eligible_tasks": [task_data(row) for row in eligible[:40]],
            "suggested_task": task_data(ranked[0]) if ranked else None,
            "editable": day >= timezone.localdate() and (current_commitment is None or current_commitment.status != StrategicCommitment.STATUS_COMPLETED),
        })

    return {
        "week_start": week_start.isoformat(),
        "week_end": week_end.isoformat(),
        "timezone": zone_name,
        "momentum": {
            "completed": completed_commitments,
            "planned": planned_count,
            "percent": round(completed_commitments * 100 / planned_count) if planned_count else None,
        },
        "execution": {
            "done": sum(row.result == "done" for row in records),
            "partly": sum(row.result == "partly" for row in records),
            "did_not_start": sum(row.result == "did_not_start" for row in records),
            "confirmed_minutes": sum(
                row.actual_minutes or 0
                for row in records
                if row.duration_source == "user_reported"
            ),
        },
        "key_results_updated": key_results_updated,
        "summary": {"text": " ".join(summary_facts), "source": "computed_facts"},
        "continuity": {"active_weeks": active_weeks, "weeks": 4},
        "pattern": pattern,
        "reflection": {
            "useful": reflection_needed,
            "answer": review.reflection_answer if review else "",
            "prompt": "کار راهبردی انجام شد، اما فعلاً عدد نتیجهٔ کلیدی تغییر نکرده. کدام گزینه به تجربهٔ شما نزدیک‌تر است؟" if reflection_needed else "",
        },
        "execution_outcome_mismatch": {
            "detected": mismatch_detected,
            "completed_linked_commitments": len(completed_strategic),
            "linked_key_results": len(linked_kr_ids),
            "linked_key_results_updated": len(updated_linked_kr_ids),
            "statement": "هم‌زمانی اجرای کارها و ثابت‌ماندن عدد نتیجه، علت را مشخص نمی‌کند." if mismatch_detected else "",
            "possible_explanations": [
                "outcome_more_time", "actions_not_effective", "external_blocker", "metric_mismatch", "unclear"
            ] if mismatch_detected else [],
        },
        "strategy_experiments_enabled": is_feature_enabled(workspace, "strategy_experiments"),
        "review": {
            "id": str(review.pk) if review else None,
            "status": review.status if review else "open",
            "updated_at": review.updated_at.isoformat() if review else None,
        },
        "next_week": {"start": next_start.isoformat(), "end": next_end.isoformat(), "days": days},
    }


def _requested_week(raw, *, default):
    if raw is None:
        return default
    try:
        day = date.fromisoformat(raw)
    except (TypeError, ValueError):
        return None
    return day if day.weekday() == 5 else None


@api_view(["GET", "POST"])
@permission_classes(PERMISSIONS)
@transaction.atomic
def weekly_review_view(request):
    workspace = _workspace(request.user)
    if not _check_flag(workspace):
        return _feature_off()

    current_start = _saturday(timezone.localdate())
    default_week = current_start - timedelta(days=7)
    if request.method == "GET":
        week_start = _requested_week(request.query_params.get("week_start"), default=default_week)
        if week_start is None:
            return Response({"detail": "هفته باید از شنبه شروع شود.", "code": "week_start_invalid"}, status=400)
        review = WeeklyReview.objects.filter(workspace=workspace, week_start=week_start).first()
        record_product_event(
            workspace,
            "weekly_review_opened",
            event_key=f"weekly_review_opened:{week_start.isoformat()}",
            request=request,
        )
        return Response(_summary(workspace, week_start, review))

    serializer = WeeklyReviewSubmitSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    values = serializer.validated_data
    week_start = values["week_start"]
    if week_start.weekday() != 5:
        return Response({"detail": "هفته باید از شنبه شروع شود.", "code": "week_start_invalid"}, status=400)
    next_start = week_start + timedelta(days=7)
    next_end = next_start + timedelta(days=6)
    today = timezone.localdate()
    selections = values.get("selections", [])
    if selections:
        return Response(
            {"detail": "برنامهٔ هفته باید به‌صورت پیش‌نویس جداگانه بازبینی و تأیید شود.", "code": "weekly_adjustment_draft_required"},
            status=409,
        )
    if any(not next_start <= row["date"] <= next_end for row in selections):
        return Response({"detail": "انتخاب‌ها باید مربوط به هفتهٔ بعد باشند.", "code": "selection_date_out_of_week"}, status=400)
    if any(row["date"] < today for row in selections):
        return Response({"detail": "برای روز گذشته نمی‌توان برنامهٔ تازه ثبت کرد.", "code": "date_in_past"}, status=400)

    key = values["idempotency_key"]
    payload = {
        "week_start": week_start.isoformat(),
        "status": values["status"],
        "reflection_answer": values.get("reflection_answer", ""),
        "selections": [
            {"date": row["date"].isoformat(), "task_id": str(row["task_id"]), "expected_commitment_id": str(row["expected_commitment_id"]) if row["expected_commitment_id"] else None}
            for row in selections
        ],
        "expected_updated_at": values.get("expected_updated_at").isoformat() if values.get("expected_updated_at") else None,
    }
    Workspace.objects.select_for_update().get(pk=workspace.pk)
    fingerprint, replay = replay_or_lock(workspace, "planning.weekly_review", key, payload)
    if replay:
        return replay

    try:
        # The domain service wraps review state and every selected commitment in
        # one savepoint. A stale or invalid day rolls back the complete review.
        review = save_weekly_review(
            workspace,
            request.user,
            week_start=week_start,
            status=values["status"],
            reflection_answer=values.get("reflection_answer"),
            expected_updated_at=values.get("expected_updated_at"),
            selections=selections,
            request=request,
        )
    except PlanningMutationError as error:
        return _error(error)
    except IntegrityError:
        return Response({"detail": "برنامه در همان روز تغییر کرده است. تازه‌سازی کنید.", "code": "stale_revision"}, status=409)

    if review.status == WeeklyReview.STATUS_COMPLETED:
        record_product_event(
            workspace,
            "weekly_review_completed",
            event_key=f"weekly_review_completed:{review.pk}:{review.updated_at.isoformat()}",
            request=request,
        )
    else:
        record_product_event(
            workspace,
            "weekly_review_skipped",
            event_key=f"weekly_review_skipped:{review.pk}:{review.updated_at.isoformat()}",
            request=request,
        )
    if review.reflection_answer:
        record_product_event(
            workspace,
            "micro_reflection_answered",
            event_key=f"micro_reflection_answered:{review.pk}:{review.updated_at.isoformat()}",
            request=request,
        )
    response = Response(_summary(workspace, week_start, review))
    return remember_response(workspace, "planning.weekly_review", key, fingerprint, response)
