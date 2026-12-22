from __future__ import annotations

import json
import hashlib
import logging
import re
import uuid
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from analytics.models import WorkspaceFeatureFlag

from accounts.models import Profile
from analytics.flags import is_feature_enabled
from graph.models import WorkItem, Workspace
from graph.ranker import rank_today
from planning.models import PrimaryFocusAssignment
from planning.recommendations import choose_must_win

from .config import vapid_configuration_ready
from .models import DailyPushDelivery, ItemPushDelivery, ReleasePushDelivery, WebPushSubscription
from .policy import (
    is_quiet_wall_time,
    is_within_allowed_window,
    plan_daily_delivery_at,
    plan_item_push_at,
    plan_push_at,
)
from .summaries import SUMMARY_POLICY_VERSION, build_morning_summary, build_night_summary

logger = logging.getLogger(__name__)
SENDING_LEASE_SECONDS = 600
ITEM_PUSH_CATCHUP_MINUTES = 60
# v3: a picked reminder time is no longer moved out of quiet hours (re-plans open rows).
ITEM_SCHEDULE_POLICY_VERSION = "item-schedule-v3"
# How long Google/Apple keep a reminder for a phone that is asleep or offline. With 0 they
# drop it unless the phone is reachable at that very moment.
ITEM_PUSH_TTL_SECONDS = 3600
DAILY_PUSH_TTL_SECONDS = 3600
# Waits before the 1st, 2nd and 3rd retry of a reminder the push service did not accept
# (timeout, 429, 5xx). A duplicate is harmless: it carries the same tag and replaces the banner.
ITEM_RETRY_BACKOFF_SECONDS = (60, 180, 600)
# Rows that already went to the push service: they consume their planned instant.
_ITEM_ATTEMPTED = (
    ItemPushDelivery.STATUS_SENT, ItemPushDelivery.STATUS_SENDING,
    ItemPushDelivery.STATUS_UNKNOWN, ItemPushDelivery.STATUS_FAILED,
)
# A skip that no longer holds once the item qualifies again (undeferred, moved back, re-timed).
# "ancestor_closed" / "initiative_completed" revive only when the item is live again
# (an undo, or the parent reopened): the materializer never considers closed work.
_ITEM_REVIVABLE_SKIPS = {"source_changed", "superseded_schedule", "channel_unavailable", "ancestor_closed", "initiative_completed"}
RELEASE_VERSION_PATTERN = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$")


def current_release_version() -> str:
    value = str(getattr(settings, "WORKGRAPH_RELEASE_VERSION", "") or "").strip()
    return value if RELEASE_VERSION_PATTERN.fullmatch(value) else ""


def _notification(workspace, day: date) -> dict | None:
    selection = choose_must_win(workspace, day)
    task = selection.get("task")
    if task is None:
        task = next(iter(rank_today(list(workspace.items.select_related("parent__parent__parent").filter(status__in=WorkItem.STATUS_ACTIVE)), day)), None)
    if task is None:
        return None
    focus = (
        PrimaryFocusAssignment.objects.filter(workspace=workspace, ended_at__isnull=True)
        .select_related("objective")
        .first()
    )
    if focus and focus.objective.status not in WorkItem.STATUS_ACTIVE:
        focus = None
    if focus:
        body = f"برای تمرکز اصلی «{focus.objective.title}»، امروز: «{task.title}»"
    else:
        body = f"تعهد اصلی امروز: «{task.title}»"
    return {
        "title": "تعهد اصلی امروز آماده است",
        "body": body[:280],
        "tag": f"must-win:{day.isoformat()}",
        "url": f"/?tab=today&focus=must-win&day={day.isoformat()}",
    }


def _daily_signature(profile, kind: str) -> str:
    return "|".join([
        kind,
        profile.timezone,
        profile.quiet_start.isoformat(),
        profile.quiet_end.isoformat(),
        profile.morning_start.isoformat(),
        profile.morning_end.isoformat(),
        profile.morning_digest_time.isoformat(),
        profile.night_summary_time.isoformat(),
        SUMMARY_POLICY_VERSION,
    ])


def _daily_message(workspace, profile, delivery: DailyPushDelivery, subscription) -> dict | None:
    message = build_morning_summary(workspace, profile, delivery.local_date, subscription) if delivery.delivery_kind == DailyPushDelivery.KIND_MORNING_DIGEST else build_night_summary(workspace, profile, delivery.local_date)
    if message is None:
        return None
    message = {**message, "delivery_id": str(delivery.pk), "delivery_kind": delivery.delivery_kind, "local_date": delivery.local_date.isoformat()}
    return message


def _disable_subscription(subscription, now):
    revoked = WebPushSubscription.objects.filter(
        pk=subscription.pk, registration_id=subscription.registration_id, enabled=True,
    ).update(
        enabled=False, revoked_at=now, endpoint="",
        endpoint_hash=hashlib.sha256(f"revoked:{uuid.uuid4()}".encode()).hexdigest(),
        p256dh="", auth="", updated_at=now,
    )
    if revoked and not WebPushSubscription.objects.filter(user_id=subscription.user_id, enabled=True).exists():
        Profile.objects.filter(user_id=subscription.user_id).update(daily_push_enabled=False)


def _dispatch_daily_summary_delivery(delivery_id) -> bool:
    with transaction.atomic():
        delivery = DailyPushDelivery.objects.select_for_update().filter(pk=delivery_id).first()
        if delivery is None or delivery.status != DailyPushDelivery.STATUS_SCHEDULED:
            return False
        subscription = WebPushSubscription.objects.select_for_update().filter(pk=delivery.subscription_id).first()
        workspace = Workspace.objects.select_for_update().select_related("owner").filter(pk=delivery.workspace_id).first()
        profile = Profile.objects.select_for_update().filter(user_id=workspace.owner_id if workspace else None).first()
        now = timezone.now()
        if (
            not workspace or not workspace.owner.is_active or not subscription or not subscription.enabled
            or not profile or not profile.daily_push_enabled or not vapid_configuration_ready()
            or not is_feature_enabled(workspace, "web_push")
            or (delivery.delivery_kind == DailyPushDelivery.KIND_MORNING_DIGEST and not profile.morning_digest_enabled)
            or (delivery.delivery_kind == DailyPushDelivery.KIND_NIGHT_SUMMARY and not profile.night_summary_enabled)
        ):
            delivery.status, delivery.error_code = DailyPushDelivery.STATUS_SKIPPED, "channel_unavailable"
            delivery.save(update_fields=["status", "error_code"])
            return False
        if delivery.schedule_signature and delivery.schedule_signature != _daily_signature(profile, delivery.delivery_kind):
            delivery.status, delivery.error_code = DailyPushDelivery.STATUS_SKIPPED, "policy_changed"
            delivery.save(update_fields=["status", "error_code"])
            return False
        if not delivery.planned_for or delivery.planned_for > now:
            return False
        try:
            zone = ZoneInfo(profile.timezone)
        except (ValueError, ZoneInfoNotFoundError):
            zone = ZoneInfo(settings.TIME_ZONE)
        local_now = now.astimezone(zone)
        if delivery.delivery_kind == DailyPushDelivery.KIND_MORNING_DIGEST:
            allowed = is_within_allowed_window(profile, now)
        else:
            allowed = not is_quiet_wall_time(profile, local_now.time())
        if not allowed:
            delivery.status, delivery.error_code = DailyPushDelivery.STATUS_SKIPPED, "outside_allowed_window"
            delivery.save(update_fields=["status", "error_code"])
            return False
        if delivery.attempt_started_at and (now - delivery.attempt_started_at).total_seconds() < SENDING_LEASE_SECONDS:
            delivery.status, delivery.error_code = DailyPushDelivery.STATUS_UNKNOWN, "previous_attempt_uncertain"
            delivery.save(update_fields=["status", "error_code"])
            return False
        delivery.status, delivery.attempt_started_at = DailyPushDelivery.STATUS_SENDING, now
        delivery.save(update_fields=["status", "attempt_started_at"])

    message = _daily_message(workspace, profile, delivery, subscription)
    if message is None:
        DailyPushDelivery.objects.filter(pk=delivery.pk, status=DailyPushDelivery.STATUS_SENDING).update(
            status=DailyPushDelivery.STATUS_SKIPPED, error_code="no_useful_summary"
        )
        return False
    accepted, provider_status = _send_subscription(subscription, message, ttl=DAILY_PUSH_TTL_SECONDS)
    now = timezone.now()
    if accepted:
        DailyPushDelivery.objects.filter(pk=delivery.pk, status=DailyPushDelivery.STATUS_SENDING).update(
            status=DailyPushDelivery.STATUS_SENT, sent_at=now, error_code=""
        )
        WebPushSubscription.objects.filter(pk=subscription.pk).update(last_success_at=now, updated_at=now)
        return True
    expired = provider_status in {404, 410}
    DailyPushDelivery.objects.filter(pk=delivery.pk, status=DailyPushDelivery.STATUS_SENDING).update(
        status=DailyPushDelivery.STATUS_FAILED if expired else DailyPushDelivery.STATUS_UNKNOWN,
        error_code="subscription_expired" if expired else "delivery_outcome_unknown",
    )
    if expired:
        _disable_subscription(subscription, now)
    return False


def materialize_daily_push_deliveries(now: datetime | None = None, *, limit: int = 500) -> int:
    """Materialize one morning and one optional night identity per device/day."""
    if not vapid_configuration_ready():
        return 0
    from jobs.services import database_context

    now = now or timezone.now()
    with database_context(staff=True):
        owners = list(Workspace.objects.filter(
            owner__profile__daily_push_enabled=True,
            owner__is_active=True,
                    ).exclude(pk__in=WorkspaceFeatureFlag.objects.filter(key="web_push", enabled=False).values("workspace_id")).values_list("owner_id", flat=True).distinct())
    materialized = 0
    for user_id in owners:
        with database_context(user_id=user_id):
            workspace = Workspace.objects.filter(owner_id=user_id).first()
            profile = Profile.objects.filter(user_id=user_id).first()
            if not workspace or not profile:
                continue
            try:
                zone = ZoneInfo(profile.timezone)
            except (ValueError, ZoneInfoNotFoundError):
                zone = ZoneInfo(settings.TIME_ZONE)
            local_day = now.astimezone(zone).date()
            kinds = []
            if profile.morning_digest_enabled:
                kinds.append(DailyPushDelivery.KIND_MORNING_DIGEST)
            if profile.night_summary_enabled:
                kinds.append(DailyPushDelivery.KIND_NIGHT_SUMMARY)
            subscriptions = list(WebPushSubscription.objects.filter(user_id=user_id, enabled=True)[:limit])
            for subscription in subscriptions:
                for kind in kinds:
                    try:
                        planned = plan_daily_delivery_at(profile, local_day, kind)
                    except ValueError:
                        planned = None
                    signature = _daily_signature(profile, kind)
                    delivery, created = DailyPushDelivery.objects.get_or_create(
                        subscription=subscription,
                        local_date=local_day,
                        delivery_kind=kind,
                        defaults={
                            "workspace": workspace,
                            "planned_for": planned,
                            "schedule_signature": signature,
                            "status": DailyPushDelivery.STATUS_SCHEDULED if planned else DailyPushDelivery.STATUS_SKIPPED,
                            "error_code": "" if planned else "schedule_unresolvable",
                        },
                    )
                    retryable_skip = delivery.error_code in {
                        "channel_unavailable"
                    }
                    if not created and delivery.status in {
                        DailyPushDelivery.STATUS_SCHEDULED, DailyPushDelivery.STATUS_SKIPPED
                    } and (delivery.schedule_signature != signature or retryable_skip):
                        delivery.planned_for = planned
                        delivery.schedule_signature = signature
                        delivery.error_code = ""
                        delivery.status = DailyPushDelivery.STATUS_SCHEDULED
                        delivery.save(update_fields=["planned_for", "schedule_signature", "error_code", "status"])
                    materialized += int(created)
    return materialized


def schedule_daily_pushes(now: datetime | None = None, *, limit: int = 500) -> int:
    """Materialize and dispatch both daily summary channels."""
    materialize_daily_push_deliveries(now, limit=limit)
    from jobs.services import database_context

    current = now or timezone.now()
    with database_context(staff=True):
        DailyPushDelivery.objects.filter(
            status=DailyPushDelivery.STATUS_SENDING,
            attempt_started_at__lt=current - timedelta(seconds=SENDING_LEASE_SECONDS),
        ).update(status=DailyPushDelivery.STATUS_UNKNOWN, error_code="delivery_outcome_unknown")
        ids = list(DailyPushDelivery.objects.filter(
            status=DailyPushDelivery.STATUS_SCHEDULED, planned_for__lte=current
        ).order_by("planned_for").values_list("pk", "workspace__owner_id", "workspace__owner__profile__timezone")[:limit])
    sent = 0
    for delivery_id, owner_id, zone in ids:
        with database_context(user_id=owner_id), timezone.override(zone or settings.TIME_ZONE):
            if _dispatch_daily_summary_delivery(delivery_id):
                sent += 1
    return sent


def _skip(delivery_id, error_code: str):
    DailyPushDelivery.objects.filter(
        pk=delivery_id, status__in=[DailyPushDelivery.STATUS_SCHEDULED, DailyPushDelivery.STATUS_SENDING]
    ).update(
        status=DailyPushDelivery.STATUS_SKIPPED, error_code=error_code
    )


def _send_subscription(
    subscription: WebPushSubscription, message: dict, *, ttl: int = 0, urgency: str | None = None,
) -> tuple[bool, int | None]:
    """Return provider acceptance only; never log endpoint, keys, or notification content.

    ``ttl`` is how long the push service keeps the message for an unreachable device;
    ``urgency`` (RFC 8030: very-low/low/normal/high) lets Android wake a dozing phone.
    """
    from pywebpush import WebPushException, webpush

    try:
        webpush(
            subscription_info={
                "endpoint": subscription.endpoint,
                "keys": {"p256dh": subscription.p256dh, "auth": subscription.auth},
            },
            data=json.dumps(message, ensure_ascii=False, separators=(",", ":")),
            vapid_private_key=settings.WEB_PUSH_VAPID_PRIVATE_KEY,
            vapid_claims={"sub": settings.WEB_PUSH_VAPID_SUBJECT},
            ttl=ttl,
            timeout=5,
            headers={"Urgency": urgency} if urgency else None,
        )
        return True, None
    except WebPushException as exc:
        response = getattr(exc, "response", None)
        return False, getattr(response, "status_code", None)
    except Exception as exc:  # transport/provider faults are best-effort and must not escape the task
        logger.warning("web_push_transport_failed", extra={"exception_type": type(exc).__name__})
        return False, None


def _dispatch_delivery(delivery_id, profile, workspace, subscription):
    with transaction.atomic():
        delivery = DailyPushDelivery.objects.select_for_update().filter(pk=delivery_id).first()
        if delivery is None or delivery.status != DailyPushDelivery.STATUS_SCHEDULED:
            return False
        subscription = WebPushSubscription.objects.select_for_update().filter(pk=subscription.pk).first()
        profile = Profile.objects.select_for_update().filter(user_id=delivery.workspace.owner_id).first()
        current = timezone.now()
        if subscription is None or not subscription.enabled:
            delivery.status = DailyPushDelivery.STATUS_SKIPPED
            delivery.error_code = "subscription_disabled"
            delivery.save(update_fields=["status", "error_code"])
            return False
        if profile is None or not profile.daily_push_enabled:
            delivery.status = DailyPushDelivery.STATUS_SKIPPED
            delivery.error_code = "user_disabled"
            delivery.save(update_fields=["status", "error_code"])
            return False
        if not is_feature_enabled(workspace, "web_push"):
            delivery.status = DailyPushDelivery.STATUS_SKIPPED
            delivery.error_code = "feature_disabled"
            delivery.save(update_fields=["status", "error_code"])
            return False
        if not delivery.planned_for or delivery.planned_for > current:
            return False
        if not is_within_allowed_window(profile, current):
            delivery.status = DailyPushDelivery.STATUS_SKIPPED
            delivery.error_code = "outside_allowed_window"
            delivery.save(update_fields=["status", "error_code"])
            return False
        if delivery.attempt_started_at and (current - delivery.attempt_started_at).total_seconds() < SENDING_LEASE_SECONDS:
            delivery.status = DailyPushDelivery.STATUS_SKIPPED
            delivery.error_code = "previous_attempt_uncertain"
            delivery.save(update_fields=["status", "error_code"])
            return False
        delivery.status = DailyPushDelivery.STATUS_SENDING
        delivery.attempt_started_at = current
        delivery.save(update_fields=["status", "attempt_started_at"])

    try:
        message = _notification(workspace, delivery.local_date)
    except Exception as exc:
        DailyPushDelivery.objects.filter(pk=delivery.pk, status=DailyPushDelivery.STATUS_SENDING).update(
            status=DailyPushDelivery.STATUS_FAILED, error_code="planning_snapshot_failed"
        )
        logger.warning("web_push_content_failed", extra={"exception_type": type(exc).__name__})
        return False
    if message is None:
        _skip(delivery.pk, "no_must_win")
        return False
    # Recheck immediately before network I/O, because a queue delay must not extend the window.
    current = timezone.now()
    if not is_within_allowed_window(profile, current):
        DailyPushDelivery.objects.filter(pk=delivery.pk, status=DailyPushDelivery.STATUS_SENDING).update(
            status=DailyPushDelivery.STATUS_SKIPPED, error_code="outside_allowed_window"
        )
        return False

    accepted, provider_status = _send_subscription(subscription, message)
    current = timezone.now()
    if accepted:
        DailyPushDelivery.objects.filter(pk=delivery.pk, status=DailyPushDelivery.STATUS_SENDING).update(
            status=DailyPushDelivery.STATUS_SENT, sent_at=current, error_code=""
        )
        subscription.last_success_at = current
        subscription.save(update_fields=["last_success_at", "updated_at"])
        return True

    expired = provider_status in {404, 410}
    DailyPushDelivery.objects.filter(pk=delivery.pk, status=DailyPushDelivery.STATUS_SENDING).update(
        status=DailyPushDelivery.STATUS_FAILED,
        error_code="subscription_expired" if expired else "provider_rejected",
    )
    if expired:
        _disable_subscription(subscription, current)
    logger.info(
        "web_push_delivery_failed",
        extra={"delivery_id": str(delivery.pk), "provider_status": provider_status},
    )
    return False


def schedule_daily_must_win_pushes(now: datetime | None = None) -> int:
    """Create and dispatch one bounded daily Must Win notification per active device."""
    if not vapid_configuration_ready():
        return 0
    from jobs.services import database_context

    now = now or timezone.now()
    with database_context(staff=True):
        owners = list(
            Workspace.objects.filter(
                owner__profile__daily_push_enabled=True,
                owner__is_active=True,
                            ).exclude(pk__in=WorkspaceFeatureFlag.objects.filter(key="web_push", enabled=False).values("workspace_id")).values_list("owner_id", flat=True).distinct()
        )

    dispatched = 0
    for user_id in owners:
        with database_context(user_id=user_id):
            workspace = Workspace.objects.filter(owner_id=user_id).first()
            profile = Profile.objects.filter(user_id=user_id).first()
            if workspace is None or profile is None:
                continue
            subscriptions = list(WebPushSubscription.objects.filter(user_id=user_id, enabled=True))
            for subscription in subscriptions:
                try:
                    zone = ZoneInfo(profile.timezone)
                except (ValueError, ZoneInfoNotFoundError):
                    zone = ZoneInfo(settings.TIME_ZONE)
                local_day = now.astimezone(zone).date()
                if now.astimezone(zone).time().replace(tzinfo=None) < profile.morning_start:
                    continue
                delivery, created = DailyPushDelivery.objects.get_or_create(
                    subscription=subscription,
                    local_date=local_day,
                    delivery_kind=DailyPushDelivery.KIND_MORNING_DIGEST,
                    defaults={"workspace": workspace},
                )
                if created:
                    planned_for, reason = plan_push_at(profile, local_day, now)
                    if reason == "before_window":
                        delivery.delete()
                        continue
                    if planned_for is None:
                        delivery.status = DailyPushDelivery.STATUS_SKIPPED
                        delivery.error_code = reason
                    else:
                        delivery.planned_for = planned_for
                    delivery.save(update_fields=["planned_for", "status", "error_code"])
                if delivery.status == DailyPushDelivery.STATUS_SCHEDULED:
                    if _dispatch_delivery(delivery.pk, profile, workspace, subscription):
                        dispatched += 1
                elif (
                    delivery.status == DailyPushDelivery.STATUS_SENDING
                    and delivery.attempt_started_at
                    and (now - delivery.attempt_started_at).total_seconds() >= SENDING_LEASE_SECONDS
                ):
                    # A worker may have died after the provider accepted the request; never resend an unknown outcome.
                    DailyPushDelivery.objects.filter(
                        pk=delivery.pk, status=DailyPushDelivery.STATUS_SENDING
                    ).update(status=DailyPushDelivery.STATUS_FAILED, error_code="delivery_outcome_unknown")
    return dispatched


def _reminder_day(item, on: date | None = None):
    """The local day this item reminds on.

    With ``on``, an overdue routine that was never ticked done still reminds: a daily one
    every day, a weekly one on its weekday. Without this, the next occurrence only exists
    once the current one is done, so one missed day silenced the routine for good.
    """
    from planning.models import TaskSchedule
    day = item.due_on
    try:
        schedule = item.task_schedule
        if schedule.remind_basis == 'planned':
            day = schedule.planned_on
    except TaskSchedule.DoesNotExist:
        pass
    if on and day and day < on and item.recurrence in (WorkItem.RECUR_DAILY, WorkItem.RECUR_WEEKLY):
        step = 1 if item.recurrence == WorkItem.RECUR_DAILY else 7
        if (on - day).days % step == 0:
            return on
    return day


def _item_signature_raw(item, profile=None) -> str:
    profile_part = ""
    if profile is not None:
        profile_part = "|".join([
            profile.timezone,
            profile.quiet_start.isoformat(),
            profile.quiet_end.isoformat(),
            profile.morning_start.isoformat(),
            profile.morning_end.isoformat(),
            profile.morning_digest_time.isoformat(),
            str(bool(profile.morning_digest_enabled)),
            ITEM_SCHEDULE_POLICY_VERSION,
        ])
    return "|".join([
        item.status, _reminder_day(item).isoformat() if _reminder_day(item) else "", item.defer_on.isoformat() if item.defer_on else "",
        item.remind_time.isoformat() if item.remind_time else "", item.updated_at.isoformat(), profile_part,
    ])


def _item_signature(item, profile=None) -> str:
    """Fixed-length form of the schedule inputs. The raw join (~145 chars with a reminder
    hour and profile times) overflows schedule_signature's varchar(128) on Postgres."""
    return hashlib.sha256(_item_signature_raw(item, profile).encode()).hexdigest()


def _item_signature_matches(stored: str, item, profile) -> bool:
    # Rows scheduled before the hash change hold the raw form; honour both.
    return stored in {_item_signature(item, profile), _item_signature_raw(item, profile)}


def _profile_zone(profile) -> ZoneInfo:
    try:
        return ZoneInfo(profile.timezone)
    except (ValueError, ZoneInfoNotFoundError):
        return ZoneInfo(settings.TIME_ZONE)


def _item_message(item, delivery: ItemPushDelivery, profile=None, *, subscription=None) -> dict:
    from .actions import SNOOZE_MINUTES, item_actions, make_action_token

    local_time = delivery.requested_time.strftime("%H:%M") if delivery.requested_time else ""
    body = item.title
    if local_time and delivery.planned_for.astimezone(ZoneInfo(delivery.timezone_name)).time().replace(second=0, microsecond=0) != delivery.requested_time:
        body = f"{item.title} · زمان انتخابی {local_time}"
    snoozed = delivery.event_kind == ItemPushDelivery.EVENT_SNOOZE
    message = {
        "title": "یادآوری دوباره" if snoozed else "یادآوری کار",
        "body": body[:280],
        # Same tag for the due reminder and its snoozes, so a snooze replaces the old banner.
        "tag": f"item:{item.id}:{delivery.source_local_date.isoformat()}",
        "url": f"/?item={item.id}",
        "delivery_id": str(delivery.id),
        "delivery_kind": "item_reminder",
        "local_date": delivery.source_local_date.isoformat(),
        "item_id": str(item.id),
        "reminder_kind": delivery.event_kind,
        "require_interaction": True,
        # A follow-up or a re-timed reminder replaces the earlier banner (same tag): make it ring.
        "renotify": snoozed or delivery.sequence > 0,
    }
    if profile is not None:
        minutes = profile.snooze_default_minutes
        message.update(
            actions=item_actions(profile),
            action_token=make_action_token(delivery, subscription),
            snooze_minutes=minutes if minutes in SNOOZE_MINUTES else SNOOZE_MINUTES[0],
        )
    return message


def materialize_item_push_deliveries(now: datetime | None = None, *, limit: int = 500) -> int:
    """Create bounded due-date identities; no provider calls are made here."""
    if not vapid_configuration_ready():
        return 0
    from jobs.services import database_context
    now = now or timezone.now()
    created_count = 0
    with database_context(staff=True):
        owners = list(Workspace.objects.filter(
            owner__profile__daily_push_enabled=True, owner__is_active=True,
                    ).exclude(pk__in=WorkspaceFeatureFlag.objects.filter(key="web_push", enabled=False).values("workspace_id")).values_list("owner_id", flat=True).distinct())
    for user_id in owners:
        with database_context(user_id=user_id):
            workspace = Workspace.objects.filter(owner_id=user_id).first()
            profile = Profile.objects.filter(user_id=user_id).first()
            if not workspace or not profile or not is_feature_enabled(workspace, "scheduled_item_push"):
                continue
            subscriptions = list(WebPushSubscription.objects.filter(user_id=user_id, enabled=True))
            try:
                zone = ZoneInfo(profile.timezone)
            except (ValueError, ZoneInfoNotFoundError):
                zone = ZoneInfo(settings.TIME_ZONE)
            local_today = now.astimezone(zone).date()
            window = (local_today - timedelta(days=1), local_today + timedelta(days=1))
            from graph.lifecycle import live_chain_q
            routines = [WorkItem.RECUR_DAILY, WorkItem.RECUR_WEEKLY]
            items = list(WorkItem.objects.filter(
                workspace=workspace, okr_level__in=[WorkItem.OKR_TASK, WorkItem.OKR_INITIATIVE],
                status__in=WorkItem.STATUS_ACTIVE,
            ).filter(live_chain_q())  # closed work is excluded before the slice
             .filter(Q(due_on__range=window) | Q(task_schedule__planned_on__range=window)
                     # Overdue routines keep reminding (see _reminder_day), whether the
                     # basis is the deadline or, with no deadline, the planned day.
                     | Q(recurrence__in=routines, remind_time__isnull=False, due_on__lt=window[0])
                     | Q(recurrence__in=routines, remind_time__isnull=False, due_on__isnull=True,
                         task_schedule__planned_on__lt=window[0])
                     | Q(recurrence__in=routines, remind_time__isnull=False,
                         task_schedule__remind_basis="planned", task_schedule__planned_on__lt=window[0]))
              .select_related('task_schedule').distinct().order_by("created_at", "pk")[:limit])
            for item in items:
                reminder_day = _reminder_day(item, local_today)
                if not reminder_day or not window[0] <= reminder_day <= window[1]:
                    continue
                if item.defer_on and item.defer_on > local_today:
                    continue
                if item.remind_time is None and profile.morning_digest_enabled:
                    continue
                planned, kind = plan_item_push_at(profile, reminder_day, item.remind_time, now=now)
                signature = _item_signature(item, profile)
                for subscription in subscriptions:
                    created_count += int(_materialize_item_row(
                        workspace, profile, subscription, item, reminder_day, planned, kind, signature,
                    ))
    return created_count


def _materialize_item_row(workspace, profile, subscription, item, reminder_day, planned, kind, signature) -> bool:
    """Keep exactly one schedulable base reminder per device/item/day; return True when created.

    A reminder that already went out consumes its planned instant only. Moving the hour to
    a time after the last attempt ("remind me again at 16:00") makes a new row (next
    sequence) instead of being ignored. A row skipped for a reason that no longer holds is
    revived when the item changed or qualifies again.
    """
    ItemPushDelivery.objects.filter(
        subscription=subscription, work_item=item, source_local_date=reminder_day,
        status=ItemPushDelivery.STATUS_SCHEDULED, event_kind__in=ItemPushDelivery.BASE_EVENTS,
    ).exclude(event_kind=kind).update(status=ItemPushDelivery.STATUS_SKIPPED, error_code="superseded_schedule")
    rows = list(ItemPushDelivery.objects.filter(
        subscription=subscription, work_item=item, source_local_date=reminder_day,
        event_kind__in=ItemPushDelivery.BASE_EVENTS,
    ))
    attempted = [row for row in rows if row.status in _ITEM_ATTEMPTED]
    if attempted:
        last_try = max(row.attempt_started_at or row.sent_at or row.planned_for for row in attempted)
        if planned <= last_try or any(row.planned_for == planned for row in attempted):
            return False
    same_kind = [row for row in rows if row.event_kind == kind]
    schedule = {
        "planned_for": planned, "requested_time": item.remind_time, "timezone_name": profile.timezone,
        "source_revision": item.updated_at.isoformat(), "schedule_signature": signature,
    }
    open_rows = [row for row in same_kind if row.status not in _ITEM_ATTEMPTED]
    if not open_rows:
        sequence = max((row.sequence for row in same_kind), default=-1) + 1
        _, created = ItemPushDelivery.objects.get_or_create(
            subscription=subscription, work_item=item, source_local_date=reminder_day,
            event_kind=kind, sequence=sequence, defaults={"workspace": workspace, **schedule},
        )
        return created
    row = max(open_rows, key=lambda candidate: candidate.sequence)
    stale = row.schedule_signature != signature
    if row.status == ItemPushDelivery.STATUS_SCHEDULED and stale:
        for field, value in schedule.items():
            setattr(row, field, value)
        row.save(update_fields=list(schedule))
    elif row.status == ItemPushDelivery.STATUS_SKIPPED and (stale or row.error_code in _ITEM_REVIVABLE_SKIPS):
        for field, value in schedule.items():
            setattr(row, field, value)
        row.status, row.error_code, row.attempt_count, row.attempt_started_at = ItemPushDelivery.STATUS_SCHEDULED, "", 0, None
        row.save(update_fields=[*schedule, "status", "error_code", "attempt_count", "attempt_started_at"])
    return False


def _dispatch_item_delivery(delivery_id, now: datetime | None = None) -> bool:
    now = now or timezone.now()
    with transaction.atomic():
        delivery = ItemPushDelivery.objects.select_for_update().select_related("work_item").filter(pk=delivery_id).first()
        if not delivery or delivery.status != ItemPushDelivery.STATUS_SCHEDULED:
            return False
        workspace = Workspace.objects.select_for_update().select_related("owner").filter(pk=delivery.workspace_id).first()
        subscription = WebPushSubscription.objects.select_for_update().filter(pk=delivery.subscription_id).first()
        profile = Profile.objects.select_for_update().filter(user_id=workspace.owner_id if workspace else None).first()
        item = WorkItem.objects.filter(pk=delivery.work_item_id, workspace_id=delivery.workspace_id).first()
        if (
            not workspace or not workspace.owner.is_active
            or not vapid_configuration_ready()
            or not subscription or not subscription.enabled or subscription.user_id != workspace.owner_id
            or not profile or not profile.daily_push_enabled
            or not is_feature_enabled(workspace, "web_push")
            or not is_feature_enabled(workspace, "scheduled_item_push")
        ):
            delivery.status, delivery.error_code = ItemPushDelivery.STATUS_SKIPPED, "channel_unavailable"
            delivery.save(update_fields=["status", "error_code"])
            return False
        if delivery.event_kind == ItemPushDelivery.EVENT_NUDGE:
            # "Ask about the top task" was removed; a row still queued from before never goes out.
            delivery.status, delivery.error_code = ItemPushDelivery.STATUS_SKIPPED, "feature_removed"
            delivery.save(update_fields=["status", "error_code"])
            return False
        if delivery.event_kind in ItemPushDelivery.FOLLOW_UP_EVENTS:
            # A snooze is the user's own "remind me again": it survives edits to the item and
            # only lapses when it is finished, dropped, deleted or deferred past today.
            local_day = now.astimezone(_profile_zone(profile)).date()
            source_changed = not item or item.status not in WorkItem.STATUS_ACTIVE or bool(item.defer_on and item.defer_on > local_day)
        else:
            source_changed = not item or item.status not in WorkItem.STATUS_ACTIVE or _reminder_day(item, delivery.source_local_date) != delivery.source_local_date or (item.defer_on and item.defer_on > delivery.source_local_date) or (item.remind_time is None and profile.morning_digest_enabled) or not _item_signature_matches(delivery.schedule_signature, item, profile)
        if source_changed:
            delivery.status, delivery.error_code = ItemPushDelivery.STATUS_SKIPPED, "source_changed"
            delivery.save(update_fields=["status", "error_code"])
            return False
        from graph.lifecycle import closed_ancestor
        if item.parent_id and closed_ancestor(
            WorkItem.objects.select_related("parent__parent__parent").get(pk=item.pk)
        ) is not None:
            # Its goal, key result or initiative closed after this was planned: never send.
            delivery.status, delivery.error_code = ItemPushDelivery.STATUS_SKIPPED, "ancestor_closed"
            delivery.save(update_fields=["status", "error_code"])
            return False
        if delivery.acted_at:
            # The user already answered an earlier copy (a retry whose first attempt did arrive).
            delivery.status, delivery.error_code = ItemPushDelivery.STATUS_SENT, "answered_before_retry"
            delivery.save(update_fields=["status", "error_code"])
            return False
        if not delivery.planned_for or delivery.planned_for > now:
            return False
        if now > delivery.planned_for + timedelta(minutes=ITEM_PUSH_CATCHUP_MINUTES):
            delivery.status, delivery.error_code = ItemPushDelivery.STATUS_SKIPPED, "late_for_digest"
            delivery.save(update_fields=["status", "error_code"])
            return False
        if delivery.attempt_count and delivery.attempt_started_at:
            wait = ITEM_RETRY_BACKOFF_SECONDS[min(delivery.attempt_count, len(ITEM_RETRY_BACKOFF_SECONDS)) - 1]
            if now < delivery.attempt_started_at + timedelta(seconds=wait):
                return False
        delivery.status, delivery.attempt_started_at = ItemPushDelivery.STATUS_SENDING, now
        delivery.save(update_fields=["status", "attempt_started_at"])
    accepted, provider_status = _send_subscription(
        subscription, _item_message(item, delivery, profile, subscription=subscription),
        ttl=ITEM_PUSH_TTL_SECONDS, urgency="high",
    )
    now = timezone.now()
    sending = ItemPushDelivery.objects.filter(pk=delivery_id, status=ItemPushDelivery.STATUS_SENDING)
    if accepted:
        sending.update(status=ItemPushDelivery.STATUS_SENT, sent_at=now, error_code="")
        WebPushSubscription.objects.filter(pk=subscription.pk).update(last_success_at=now, updated_at=now)
        return True
    expired = provider_status in {404, 410}
    transient = provider_status is None or provider_status == 429 or provider_status >= 500
    if not expired and transient and delivery.attempt_count < len(ITEM_RETRY_BACKOFF_SECONDS):
        # Timeout, rate limit or provider fault: try again after the backoff, within the
        # catch-up window. A reminder is worth a possible duplicate; a lost one is not.
        sending.update(status=ItemPushDelivery.STATUS_SCHEDULED, attempt_count=delivery.attempt_count + 1, error_code="retrying")
        return False
    sending.update(
        status=ItemPushDelivery.STATUS_UNKNOWN if transient else ItemPushDelivery.STATUS_FAILED,
        error_code="subscription_expired" if expired else "delivery_outcome_unknown" if transient else "provider_rejected",
    )
    if expired:
        _disable_subscription(subscription, now)
    return False


def schedule_item_pushes(now: datetime | None = None, *, limit: int = 500) -> int:
    materialize_item_push_deliveries(now, limit=limit)
    from jobs.services import database_context
    current = now or timezone.now()
    with database_context(staff=True):
        # Expired claims are terminal: a worker restart must never resend an
        # ambiguous provider request.
        ItemPushDelivery.objects.filter(
            status=ItemPushDelivery.STATUS_SENDING,
            attempt_started_at__lt=current - timedelta(seconds=SENDING_LEASE_SECONDS),
        ).update(status=ItemPushDelivery.STATUS_UNKNOWN, error_code="delivery_outcome_unknown")
        ids = list(ItemPushDelivery.objects.filter(
            status=ItemPushDelivery.STATUS_SCHEDULED, planned_for__lte=current
        ).order_by("planned_for").values_list("pk", "workspace__owner_id", "workspace__owner__profile__timezone")[:limit])
    sent = 0
    for delivery_id, owner_id, zone in ids:
        with database_context(user_id=owner_id), timezone.override(zone or settings.TIME_ZONE):
            if _dispatch_item_delivery(delivery_id):
                sent += 1
    return sent


def _release_message(delivery: ReleasePushDelivery) -> dict:
    version = delivery.release_version
    return {
        "title": f"نسخهٔ {version} آماده است",
        "body": "برنامه را باز کنید؛ خودش به‌روز می‌شود و تازه‌ها را نشان می‌دهد.",
        "tag": f"release-update:{version}",
        "url": f"/?wg_update=1&release_version={version}",
        "delivery_id": str(delivery.pk),
        "delivery_kind": "release_update",
        "release_version": version,
    }


def materialize_release_push_deliveries(now: datetime | None = None, *, limit: int = 500) -> int:
    """Create one current-release identity per active subscribed device."""
    if not vapid_configuration_ready():
        return 0
    release_version = current_release_version()
    if not release_version:
        return 0
    from jobs.services import database_context

    now = now or timezone.now()
    with database_context(staff=True):
        # web_push is on by default: every active owner with a subscription is a candidate.
        owners = list(
            WebPushSubscription.objects.filter(enabled=True, user__is_active=True).values_list("user_id", flat=True).distinct()
        )

    materialized = 0
    for user_id in owners:
        with database_context(user_id=user_id):
            workspace = Workspace.objects.filter(owner_id=user_id).first()
            if not workspace or not is_feature_enabled(workspace, "web_push") or not is_feature_enabled(workspace, "release_push"):
                continue
            subscriptions = list(
                WebPushSubscription.objects.filter(user_id=user_id, enabled=True).order_by("created_at")[:limit]
            )
            for subscription in subscriptions:
                ReleasePushDelivery.objects.filter(
                    subscription=subscription,
                    status=ReleasePushDelivery.STATUS_SCHEDULED,
                ).exclude(release_version=release_version).update(
                    status=ReleasePushDelivery.STATUS_SKIPPED,
                    error_code="superseded",
                )
                if subscription.last_seen_app_version == release_version:
                    row, created = ReleasePushDelivery.objects.get_or_create(
                        subscription=subscription,
                        release_version=release_version,
                        defaults={
                            "workspace": workspace,
                            "planned_for": now,
                            "status": ReleasePushDelivery.STATUS_SKIPPED,
                            "error_code": "already_current",
                        },
                    )
                    if not created and row.status == ReleasePushDelivery.STATUS_SCHEDULED:
                        row.status = ReleasePushDelivery.STATUS_SKIPPED
                        row.error_code = "already_current"
                        row.save(update_fields=["status", "error_code"])
                    continue
                row, created = ReleasePushDelivery.objects.get_or_create(
                    subscription=subscription,
                    release_version=release_version,
                    defaults={
                        "workspace": workspace,
                        "planned_for": now,
                        "status": ReleasePushDelivery.STATUS_SCHEDULED,
                    },
                )
                if not created and row.status == ReleasePushDelivery.STATUS_SCHEDULED:
                    if row.workspace_id != workspace.pk:
                        row.workspace_id = workspace.pk
                        row.save(update_fields=["workspace"])
                materialized += int(created and row.status == ReleasePushDelivery.STATUS_SCHEDULED)
    return materialized


def _dispatch_release_delivery(delivery_id, current: datetime | None = None) -> bool:
    current = current or timezone.now()
    with transaction.atomic():
        delivery = ReleasePushDelivery.objects.select_for_update().filter(pk=delivery_id).first()
        if delivery is None or delivery.status != ReleasePushDelivery.STATUS_SCHEDULED:
            return False
        workspace = Workspace.objects.select_for_update().select_related("owner").filter(pk=delivery.workspace_id).first()
        subscription = WebPushSubscription.objects.select_for_update().filter(pk=delivery.subscription_id).first()
        now = current
        if delivery.release_version != current_release_version():
            delivery.status, delivery.error_code = ReleasePushDelivery.STATUS_SKIPPED, "superseded"
            delivery.save(update_fields=["status", "error_code"])
            return False
        if (
            not workspace
            or not workspace.owner.is_active
            or not subscription
            or not subscription.enabled
            or subscription.user_id != workspace.owner_id
            or not vapid_configuration_ready()
            or not is_feature_enabled(workspace, "web_push")
            or not is_feature_enabled(workspace, "release_push")
        ):
            delivery.status, delivery.error_code = ReleasePushDelivery.STATUS_SKIPPED, "channel_unavailable"
            delivery.save(update_fields=["status", "error_code"])
            return False
        if subscription.last_seen_app_version == delivery.release_version:
            delivery.status, delivery.error_code = ReleasePushDelivery.STATUS_SKIPPED, "already_current"
            delivery.save(update_fields=["status", "error_code"])
            return False
        if not delivery.planned_for or delivery.planned_for > now:
            return False
        if delivery.attempt_started_at and (now - delivery.attempt_started_at).total_seconds() < SENDING_LEASE_SECONDS:
            delivery.status, delivery.error_code = ReleasePushDelivery.STATUS_UNKNOWN, "previous_attempt_uncertain"
            delivery.save(update_fields=["status", "error_code"])
            return False
        delivery.status, delivery.attempt_started_at = ReleasePushDelivery.STATUS_SENDING, now
        delivery.save(update_fields=["status", "attempt_started_at"])

    accepted, provider_status = _send_subscription(subscription, _release_message(delivery))
    now = current
    if accepted:
        ReleasePushDelivery.objects.filter(pk=delivery_id, status=ReleasePushDelivery.STATUS_SENDING).update(
            status=ReleasePushDelivery.STATUS_SENT,
            sent_at=now,
            error_code="",
        )
        WebPushSubscription.objects.filter(pk=subscription.pk).update(last_success_at=now, updated_at=now)
        return True

    expired = provider_status in {404, 410}
    ReleasePushDelivery.objects.filter(pk=delivery_id, status=ReleasePushDelivery.STATUS_SENDING).update(
        status=ReleasePushDelivery.STATUS_FAILED if expired else ReleasePushDelivery.STATUS_UNKNOWN,
        error_code="subscription_expired" if expired else "delivery_outcome_unknown",
    )
    if expired:
        _disable_subscription(subscription, now)
    return False


def schedule_release_pushes(now: datetime | None = None, *, limit: int = 500) -> int:
    """Materialize and dispatch the current release update channel."""
    materialize_release_push_deliveries(now, limit=limit)
    from jobs.services import database_context

    current = now or timezone.now()
    with database_context(staff=True):
        ReleasePushDelivery.objects.filter(
            status=ReleasePushDelivery.STATUS_SENDING,
            attempt_started_at__lt=current - timedelta(seconds=SENDING_LEASE_SECONDS),
        ).update(status=ReleasePushDelivery.STATUS_UNKNOWN, error_code="delivery_outcome_unknown")
        ids = list(
            ReleasePushDelivery.objects.filter(
                status=ReleasePushDelivery.STATUS_SCHEDULED,
                planned_for__lte=current,
            ).order_by("planned_for").values_list("pk", "workspace__owner_id", "workspace__owner__profile__timezone")[:limit])
    sent = 0
    for delivery_id, owner_id, zone in ids:
        with database_context(user_id=owner_id), timezone.override(zone or settings.TIME_ZONE):
            if _dispatch_release_delivery(delivery_id, current):
                sent += 1
    return sent


def notify_staff_ai_quota(source: str) -> int:
    """Push «AI credit ran out» to every staff device. Best-effort; returns devices that accepted it."""
    if not vapid_configuration_ready():
        return 0
    from jobs.services import database_context

    message = {
        "title": "اعتبار OpenAI تمام شده است",
        "body": "دستیار، صدا و دیکته برای همه از کار افتاده‌اند. حساب OpenAI را شارژ کنید.",
        "tag": "ai-quota-exhausted",
        "url": "/",
        "delivery_kind": "ai_quota",
    }
    sent = 0
    with database_context(staff=True):
        subscriptions = list(
            WebPushSubscription.objects.filter(user__is_staff=True, user__is_active=True, enabled=True, revoked_at__isnull=True)
            .exclude(endpoint="")
        )
        for subscription in subscriptions:
            ok, _status = _send_subscription(subscription, message)
            sent += int(ok)
    logger.warning("ai_quota_staff_notice source=%s devices=%s sent=%s", source, len(subscriptions), sent)
    return sent
