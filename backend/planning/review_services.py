"""Transactional operations for the basic weekly review and its next-week plan."""

from django.db import transaction
from django.utils import timezone

from .models import StrategicCommitment, WeeklyReview
from .services import PlanningMutationError


def save_weekly_review(
    workspace,
    user,
    *,
    week_start,
    status,
    reflection_answer=None,
    expected_updated_at=None,
        selections=(),
    request=None,
):
    """Save review evidence; next-week work is applied through a separate Draft."""
    if selections:
        raise PlanningMutationError(
            "weekly_adjustment_draft_required",
            "برنامهٔ هفته باید به‌صورت پیش‌نویس جداگانه بازبینی و تأیید شود.",
            status_code=409,
        )
    with transaction.atomic():
        review = WeeklyReview.objects.select_for_update().filter(
            workspace=workspace, week_start=week_start
        ).first()
        if review and (expected_updated_at is None or review.updated_at != expected_updated_at):
            raise PlanningMutationError("stale_revision", "این مرور هم‌زمان تغییر کرده است. تازه‌سازی کنید.")
        if not review:
            if expected_updated_at is not None:
                raise PlanningMutationError("stale_revision", "این مرور هنوز ذخیره نشده است. تازه‌سازی کنید.")
            review = WeeklyReview.objects.create(
                workspace=workspace,
                week_start=week_start,
                timezone_name=timezone.get_current_timezone_name(),
                status=status,
                reflection_answer=reflection_answer or "",
                reviewed_at=timezone.now(),
            )
        else:
            review.status = status
            if reflection_answer is not None:
                review.reflection_answer = reflection_answer
            review.reviewed_at = timezone.now()
            review.save(update_fields=["status", "reflection_answer", "reviewed_at", "updated_at"])

    return review
