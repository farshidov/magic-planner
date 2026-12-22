"""Buttons on a reminder notification (انجام شد / تعویق / کنار گذاشتن).

The service worker has no JWT (it lives in the page's localStorage), so every item
push carries a signed token bound to its delivery row. The token only allows these
three actions on that one item, expires after ``TOKEN_MAX_AGE``, and is spent once
(``ItemPushDelivery.acted_at``).
"""

from __future__ import annotations

import uuid
from datetime import timedelta

from django.core import signing
from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from accounts.models import Profile
from graph.models import WorkItem, Workspace

from .models import ItemPushDelivery, WebPushSubscription

TOKEN_SALT = "push.item_action.v1"
TOKEN_MAX_AGE = timedelta(hours=48)
SNOOZE_MINUTES = (15, 30, 60, 120)
ACTION_DONE, ACTION_DROPPED, ACTION_SNOOZE = "done", "dropped", "snooze"
ACTIONS = (ACTION_DONE, ACTION_DROPPED, ACTION_SNOOZE)
_STATUS_FOR = {ACTION_DONE: WorkItem.STATUS_DONE, ACTION_DROPPED: WorkItem.STATUS_DROPPED}
_ACTIONABLE = (ItemPushDelivery.STATUS_SENDING, ItemPushDelivery.STATUS_SENT, ItemPushDelivery.STATUS_UNKNOWN)


def _actionable(delivery) -> bool:
    """A reminder that reached the push service, including one queued for a retry
    whose earlier attempt may already be on the phone."""
    return delivery.status in _ACTIONABLE or (
        delivery.status == ItemPushDelivery.STATUS_SCHEDULED and delivery.attempt_count > 0
    )
_FA_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")


class ActionError(Exception):
    def __init__(self, code: str, status: int, detail: str):
        super().__init__(code)
        self.code, self.status, self.detail = code, status, detail


def snooze_label(minutes: int) -> str:
    if minutes % 60 == 0:
        return f"{str(minutes // 60).translate(_FA_DIGITS)} ساعت بعد"
    return f"{str(minutes).translate(_FA_DIGITS)} دقیقه بعد"


def make_action_token(delivery: ItemPushDelivery, subscription=None) -> str:
    subscription = subscription or delivery.subscription
    return signing.dumps({"d": str(delivery.pk), "r": str(subscription.registration_id)}, salt=TOKEN_SALT, compress=True)


def read_action_token(token: str) -> tuple[uuid.UUID, uuid.UUID] | None:
    try:
        payload = signing.loads(token, salt=TOKEN_SALT, max_age=TOKEN_MAX_AGE)
        return uuid.UUID(str(payload["d"])), uuid.UUID(str(payload["r"]))
    except (signing.BadSignature, KeyError, TypeError, ValueError):
        return None


def item_actions(profile) -> list[dict]:
    minutes = profile.snooze_default_minutes if profile.snooze_default_minutes in SNOOZE_MINUTES else SNOOZE_MINUTES[0]
    return [
        {"action": ACTION_DONE, "title": "انجام شد"},
        {"action": ACTION_SNOOZE, "title": snooze_label(minutes)},
    ]


def _schedule_snooze(delivery: ItemPushDelivery, item: WorkItem, profile: Profile, minutes: int, now):
    """One snooze row per enabled device; an earlier pending snooze of this item is replaced.

    "In 15 minutes" means in 15 minutes, quiet hours or not: the user asked for it just now.
    (It used to answer "۸:۰۰" to a 23:59 snooze.)
    """
    from .services import _item_signature

    planned = now + timedelta(minutes=minutes)
    ItemPushDelivery.objects.filter(
        work_item=item, event_kind=ItemPushDelivery.EVENT_SNOOZE, status=ItemPushDelivery.STATUS_SCHEDULED,
    ).update(status=ItemPushDelivery.STATUS_SKIPPED, error_code="superseded_snooze")
    signature = _item_signature(item, profile)
    for subscription in WebPushSubscription.objects.filter(user_id=profile.user_id, enabled=True):
        last = ItemPushDelivery.objects.filter(
            subscription=subscription, work_item=item, source_local_date=delivery.source_local_date,
            event_kind=ItemPushDelivery.EVENT_SNOOZE,
        ).aggregate(n=Max("sequence"))["n"] or 0
        ItemPushDelivery.objects.create(
            workspace_id=delivery.workspace_id, subscription=subscription, work_item=item,
            source_local_date=delivery.source_local_date, event_kind=ItemPushDelivery.EVENT_SNOOZE,
            sequence=last + 1, planned_for=planned, timezone_name=profile.timezone,
            source_revision=item.updated_at.isoformat(), schedule_signature=signature,
        )
    return planned


def _apply(delivery_id, registration_id, action: str, minutes: int | None, owner_id: int) -> dict:
    from graph.dates import local_today
    from graph.serializers import WorkItemSerializer

    delivery = ItemPushDelivery.objects.select_for_update().filter(pk=delivery_id).first()
    workspace = Workspace.objects.filter(pk=delivery.workspace_id).first() if delivery else None
    if not delivery or not workspace or workspace.owner_id != owner_id or not _actionable(delivery):
        raise ActionError("token_invalid", 403, "این یادآوری دیگر معتبر نیست.")
    if not WebPushSubscription.objects.select_for_update().filter(
        pk=delivery.subscription_id, user_id=owner_id, registration_id=registration_id,
        enabled=True, revoked_at__isnull=True,
    ).first():
        raise ActionError("token_invalid", 403, "این یادآوری دیگر معتبر نیست.")
    item = WorkItem.objects.select_for_update().filter(pk=delivery.work_item_id, workspace=workspace).first()
    if item is None:
        raise ActionError("item_gone", 404, "این کار حذف شده است.")
    result = {"ok": True, "action": action, "item_id": str(item.pk), "title": item.title}
    if delivery.acted_at:
        return {**result, "action": delivery.acted_action, "already": True, "status": item.status}
    now = timezone.now()
    from graph.lifecycle import closed_ancestor, closure_code
    closed = closed_ancestor(WorkItem.objects.select_related("parent__parent__parent").get(pk=item.pk)) if item.parent_id else None
    if item.status not in WorkItem.STATUS_ACTIVE:
        result.update(already=True)
    elif closed is not None:
        # An old banner for work whose project or goal has closed: settle it, change nothing.
        result.update(already=True, settled=closure_code(closed))
    elif action == ACTION_SNOOZE:
        profile = Profile.objects.get(user_id=owner_id)
        result["snoozed_until"] = _schedule_snooze(delivery, item, profile, minutes, now).isoformat()
    else:
        serializer = WorkItemSerializer(
            item, data={"status": _STATUS_FOR[action]}, partial=True,
            context={"workspace": workspace, "today": local_today()},
        )
        serializer.is_valid(raise_exception=True)
        item = serializer.save()
    delivery.acted_at, delivery.acted_action = now, action
    delivery.save(update_fields=["acted_at", "acted_action"])
    return {**result, "status": item.status}


def _owner_for(token: str):
    """The active user who owns the token's delivery, or ActionError."""
    from django.contrib.auth import get_user_model

    from jobs.services import database_context

    identity = read_action_token(token)
    if identity is None:
        raise ActionError("token_invalid", 403, "این یادآوری دیگر معتبر نیست.")
    delivery_id, registration_id = identity
    with database_context(staff=True):
        owner_id = (
            ItemPushDelivery.objects.filter(pk=delivery_id)
            .values_list("workspace__owner_id", flat=True).first()
        )
    owner = get_user_model().objects.filter(pk=owner_id, is_active=True).first() if owner_id else None
    if owner is None:
        raise ActionError("token_invalid", 403, "این یادآوری دیگر معتبر نیست.")
    return delivery_id, registration_id, owner


def preview_item_action(token: str, owner) -> dict:
    """What the quick card shows for a reminder: the item, whether the token is spent, the snooze choices."""
    from graph.dates import jalali_pretty, local_today, user_timezone
    from jobs.services import database_context

    identity = read_action_token(token)
    if identity is None:
        raise ActionError("token_invalid", 403, "این یادآوری دیگر معتبر نیست.")
    delivery_id, registration_id = identity
    with database_context(user_id=owner.pk), user_timezone(owner):
        delivery = ItemPushDelivery.objects.filter(
            pk=delivery_id, workspace__owner_id=owner.pk, subscription__user_id=owner.pk,
            subscription__registration_id=registration_id, subscription__enabled=True,
            subscription__revoked_at__isnull=True,
        ).first()
        if not delivery or not _actionable(delivery):
            raise ActionError("token_invalid", 403, "این یادآوری دیگر معتبر نیست.")
        item = WorkItem.objects.select_related("parent").filter(pk=delivery.work_item_id, workspace_id=delivery.workspace_id).first()
        if item is None:
            raise ActionError("item_gone", 404, "این کار حذف شده است.")
        from graph.lifecycle import routine_state
        profile = Profile.objects.get(user_id=owner.pk)
        default = profile.snooze_default_minutes if profile.snooze_default_minutes in SNOOZE_MINUTES else SNOOZE_MINUTES[0]
        return {
            "kind": delivery.event_kind,
            "item_id": str(item.pk),
            "title": item.title,
            "status": item.status,
            "okr_level": item.okr_level,
            "due_on": item.due_on.isoformat() if item.due_on else None,
            "jalali_due": jalali_pretty(item.due_on),
            "late": bool(item.due_on and item.due_on < local_today()),
            "remind_time": item.remind_time.strftime("%H:%M") if item.remind_time else None,
            "parent_title": item.parent.title if item.parent_id and item.parent else None,
            "acted_action": delivery.acted_action or None,
            "routine_state": routine_state(item),
            "snooze_choices": [{"minutes": m, "label": snooze_label(m)} for m in SNOOZE_MINUTES],
            "snooze_default": default,
        }


def apply_item_action(token: str, action: str, minutes: int | None = None) -> dict:
    """Run a notification button for the token's owner, under their RLS context and clock."""
    from graph.dates import user_timezone
    from jobs.services import database_context

    if action not in ACTIONS:
        raise ActionError("action_invalid", 400, "این کار پشتیبانی نمی‌شود.")
    if action == ACTION_SNOOZE:
        if minutes is None:
            minutes = SNOOZE_MINUTES[0]
        if minutes not in SNOOZE_MINUTES:
            raise ActionError("snooze_invalid", 400, "مدت تعویق معتبر نیست.")
    delivery_id, registration_id, owner = _owner_for(token)
    with database_context(user_id=owner.pk), user_timezone(owner), transaction.atomic():
        return _apply(delivery_id, registration_id, action, minutes, owner.pk)
