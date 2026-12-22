"""Item reminders across real sequences: re-timing, provider failures, missed routines, revival."""
import hashlib
import uuid
from datetime import date, datetime, time, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.test import TestCase, override_settings
from django.utils import timezone
from workgraph.testing import bind_fixture_owner
from django.contrib.auth import get_user_model

from accounts.models import Profile
from analytics.models import WorkspaceFeatureFlag
from graph.models import WorkItem, Workspace

from .actions import make_action_token, apply_item_action
from .models import ItemPushDelivery, WebPushSubscription
from .services import ITEM_PUSH_TTL_SECONDS, schedule_item_pushes
from .tests import PRIVATE_KEY, PUBLIC_KEY, SUBJECT

User = get_user_model()
TZ = ZoneInfo("Asia/Tehran")
DAY = date(2026, 9, 27)


def at(day, hh, mm=0):
    return datetime.combine(day, time(hh, mm), tzinfo=TZ)


@override_settings(WEB_PUSH_VAPID_PUBLIC_KEY=PUBLIC_KEY, WEB_PUSH_VAPID_PRIVATE_KEY=PRIVATE_KEY,
                   WEB_PUSH_VAPID_SUBJECT=SUBJECT, WEB_PUSH_MINIMUM_ATTENTION_GAP_MINUTES=5)
class ItemReminderSequenceTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="seq@example.test", email="seq@example.test")
        # Production defaults: morning digest on, push granted on one device.
        self.profile = Profile.objects.create(user=self.user, email_verified_at=timezone.now(),
                                              daily_push_enabled=True, morning_digest_enabled=True)
        bind_fixture_owner(self.user)
        self.workspace = Workspace.objects.create(owner=self.user)
        for key in ("web_push", "scheduled_item_push"):
            WorkspaceFeatureFlag.objects.update_or_create(workspace=self.workspace, key=key, defaults={"enabled": True})
        endpoint = "https://fcm.googleapis.com/fcm/send/seq"
        self.subscription = WebPushSubscription.objects.create(
            user=self.user, device_id=uuid.uuid4(), endpoint=endpoint,
            endpoint_hash=hashlib.sha256(endpoint.encode()).hexdigest(), p256dh="p", auth="a",
            browser="chrome", platform="android",
        )

    def task(self, **fields):
        fields = {"due_on": DAY, "remind_time": time(10, 30), **fields}
        return WorkItem.objects.create(workspace=self.workspace, title="تماس", okr_level=WorkItem.OKR_TASK, **fields)

    def tick(self, when, result=(True, None)):
        with patch("push_notifications.services.timezone.now", return_value=when), patch(
            "push_notifications.services._send_subscription", return_value=result
        ) as send:
            schedule_item_pushes(when)
        return send

    def test_new_hour_after_the_reminder_fired_reminds_again_and_rings(self):
        task = self.task()
        self.assertEqual(self.tick(at(DAY, 10, 31)).call_count, 1)
        task.remind_time = time(14, 0)
        task.save()
        self.assertEqual(self.tick(at(DAY, 10, 35)).call_count, 0)
        send = self.tick(at(DAY, 14, 1))
        self.assertEqual(send.call_count, 1)
        self.assertTrue(send.call_args.args[1]["renotify"])
        self.assertEqual(self.tick(at(DAY, 14, 3)).call_count, 0)

    def test_editing_the_title_after_the_reminder_fired_does_not_resend(self):
        task = self.task()
        self.tick(at(DAY, 10, 31))
        task.title = "تماس با مشتری"
        task.save()
        self.assertEqual(self.tick(at(DAY, 10, 40)).call_count, 0)

    def test_moving_the_hour_earlier_after_it_fired_does_not_resend(self):
        task = self.task()
        self.tick(at(DAY, 10, 31))
        task.remind_time = time(10, 0)
        task.save()
        self.assertEqual(self.tick(at(DAY, 10, 40)).call_count, 0)

    def test_timeout_is_retried_with_backoff_and_then_sent(self):
        self.task()
        self.tick(at(DAY, 10, 31), result=(False, None))
        row = ItemPushDelivery.objects.get()
        self.assertEqual((row.status, row.attempt_count, row.error_code), (ItemPushDelivery.STATUS_SCHEDULED, 1, "retrying"))
        self.assertEqual(self.tick(at(DAY, 10, 31, ) + timedelta(seconds=30)).call_count, 0)  # still in backoff
        self.assertEqual(self.tick(at(DAY, 10, 33)).call_count, 1)
        row.refresh_from_db()
        self.assertEqual(row.status, ItemPushDelivery.STATUS_SENT)

    def test_retries_stop_after_the_last_backoff(self):
        self.task()
        when = at(DAY, 10, 31)
        for _ in range(4):
            self.tick(when, result=(False, 503))
            when += timedelta(minutes=11)
        row = ItemPushDelivery.objects.get()
        self.assertEqual((row.status, row.attempt_count), (ItemPushDelivery.STATUS_UNKNOWN, 3))

    def test_provider_rejection_is_not_retried(self):
        self.task()
        self.tick(at(DAY, 10, 31), result=(False, 400))
        row = ItemPushDelivery.objects.get()
        self.assertEqual((row.status, row.error_code), (ItemPushDelivery.STATUS_FAILED, "provider_rejected"))

    def test_buttons_work_during_a_retry_and_stop_the_resend(self):
        task = self.task()
        self.tick(at(DAY, 10, 31), result=(False, None))  # maybe arrived anyway
        row = ItemPushDelivery.objects.get()
        with patch("push_notifications.actions.timezone.now", return_value=at(DAY, 10, 32)):
            apply_item_action(make_action_token(row, self.subscription), "snooze", 15)
        self.assertEqual(self.tick(at(DAY, 10, 34)).call_count, 0)
        row.refresh_from_db()
        self.assertEqual(row.error_code, "answered_before_retry")
        task.refresh_from_db()
        self.assertIn(task.status, WorkItem.STATUS_ACTIVE)

    def test_item_reminders_are_kept_for_a_sleeping_phone_and_marked_urgent(self):
        self.task()
        with patch("push_notifications.services.timezone.now", return_value=at(DAY, 10, 31)), \
                patch("pywebpush.webpush") as webpush:
            schedule_item_pushes(at(DAY, 10, 31))
        self.assertEqual(webpush.call_args.kwargs["ttl"], ITEM_PUSH_TTL_SECONDS)
        self.assertEqual(webpush.call_args.kwargs["headers"], {"Urgency": "high"})

    def test_daily_routine_reminds_every_day_until_ticked(self):
        start = DAY - timedelta(days=3)
        self.task(due_on=start, remind_time=time(9, 0), recurrence=WorkItem.RECUR_DAILY)
        for offset in range(4):
            self.assertEqual(self.tick(at(start + timedelta(days=offset), 9, 1)).call_count, 1, offset)

    def test_weekly_routine_reminds_on_its_weekday_only(self):
        start = DAY - timedelta(days=7)
        self.task(due_on=start, remind_time=time(9, 0), recurrence=WorkItem.RECUR_WEEKLY)
        self.tick(at(start, 9, 1))
        self.assertEqual(self.tick(at(DAY - timedelta(days=1), 9, 1)).call_count, 0)
        self.assertEqual(self.tick(at(DAY, 9, 1)).call_count, 1)

    def test_one_off_overdue_task_does_not_remind_again(self):
        self.task(due_on=DAY - timedelta(days=1), remind_time=time(9, 0))
        self.tick(at(DAY - timedelta(days=1), 9, 1))
        self.assertEqual(self.tick(at(DAY, 9, 1)).call_count, 0)

    def test_skipped_reminder_comes_back_when_the_item_qualifies_again(self):
        task = self.task()
        self.tick(at(DAY, 9, 0))
        task.defer_on = DAY + timedelta(days=1)
        task.save()
        self.tick(at(DAY, 10, 31))
        self.assertEqual(ItemPushDelivery.objects.get().error_code, "source_changed")
        task.defer_on = None
        task.remind_time = time(11, 0)
        task.save()
        self.tick(at(DAY, 10, 40))
        self.assertEqual(self.tick(at(DAY, 11, 1)).call_count, 1)
        self.assertEqual(ItemPushDelivery.objects.count(), 1)

    def test_late_skip_without_a_change_stays_skipped(self):
        self.task()
        self.tick(at(DAY, 12, 0))  # created after the catch-up window
        self.assertEqual(ItemPushDelivery.objects.get().error_code, "late_for_digest")
        self.assertEqual(self.tick(at(DAY, 12, 1)).call_count, 0)
        self.assertEqual(ItemPushDelivery.objects.get().status, ItemPushDelivery.STATUS_SKIPPED)
