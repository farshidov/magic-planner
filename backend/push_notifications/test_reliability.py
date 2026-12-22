from datetime import date, datetime, time, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

from workgraph.testing import FixtureAPIClient, bind_fixture_owner
from django.contrib.auth import get_user_model
from django.db import IntegrityError
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework_simplejwt.tokens import RefreshToken

from accounts.models import Profile
from analytics.models import ProductEvent, WorkspaceFeatureFlag
from graph.models import WorkItem, Workspace

from .models import DailyPushDelivery, ItemPushDelivery, WebPushSubscription
from .services import materialize_daily_push_deliveries, materialize_item_push_deliveries, schedule_daily_pushes
from .summaries import build_morning_summary, build_night_summary

User = get_user_model()


class NotificationReliabilityTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="reliability@example.test", email="reliability@example.test")
        self.profile = Profile.objects.create(user=self.user, email_verified_at=timezone.now())
        bind_fixture_owner(self.user)
        self.workspace = Workspace.objects.create(owner=self.user)
        self.client = FixtureAPIClient()
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(self.user).access_token}")

    def enable(self, *keys):
        for key in keys:
            WorkspaceFeatureFlag.objects.update_or_create(
                workspace=self.workspace, key=key, defaults={"enabled": True}
            )

    def subscription(self, device_id=None):
        device_id = device_id or __import__("uuid").uuid4()
        endpoint = f"https://fcm.googleapis.com/fcm/send/{device_id}"
        return WebPushSubscription.objects.create(
            user=self.user,
            device_id=device_id,
            endpoint=endpoint,
            endpoint_hash=__import__("hashlib").sha256(endpoint.encode()).hexdigest(),
            p256dh="p256dh",
            auth="auth",
            browser="chrome",
            platform="android",
        )

    def task(self, title, *, due_on=None, remind_time=None, status=WorkItem.STATUS_NOT_STARTED):
        return WorkItem.objects.create(
            workspace=self.workspace,
            title=title,
            okr_level=WorkItem.OKR_TASK,
            due_on=due_on,
            remind_time=remind_time,
            status=status,
            urgency=3,
            importance=3,
        )

    def test_me_exposes_digest_and_night_defaults_and_validates_times(self):
        response = self.client.get("/api/auth/me/")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["morning_digest_enabled"])  # on by default
        self.assertEqual(response.data["morning_digest_time"], "08:00")
        self.assertTrue(response.data["night_summary_enabled"])
        self.assertEqual(response.data["night_summary_time"], "21:00")

        response = self.client.patch(
            "/api/auth/me/",
            {"morning_digest_time": "10:00"},
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data["code"], "morning_digest_time_invalid")

        response = self.client.patch(
            "/api/auth/me/",
            {"night_summary_time": "23:00", "quiet_start": "22:00", "quiet_end": "08:00"},
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data["code"], "night_summary_time_invalid")

        response = self.client.patch(
            "/api/auth/me/",
            {"morning_digest_enabled": "true", "night_summary_enabled": "true", "night_summary_time": "21:00"},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["morning_digest_enabled"])
        self.assertTrue(response.data["night_summary_enabled"])

    def test_daily_delivery_kind_is_part_of_device_day_identity(self):
        sub = self.subscription()
        morning = DailyPushDelivery.objects.create(
            workspace=self.workspace,
            subscription=sub,
            local_date=date(2026, 11, 16),
            delivery_kind=DailyPushDelivery.KIND_MORNING_DIGEST,
        )
        night = DailyPushDelivery.objects.create(
            workspace=self.workspace,
            subscription=sub,
            local_date=date(2026, 11, 16),
            delivery_kind=DailyPushDelivery.KIND_NIGHT_SUMMARY,
        )
        self.assertNotEqual(morning.pk, night.pk)
        with self.assertRaises(IntegrityError):
            DailyPushDelivery.objects.create(
                workspace=self.workspace,
                subscription=sub,
                local_date=date(2026, 11, 16),
                delivery_kind=DailyPushDelivery.KIND_MORNING_DIGEST,
            )

    def test_morning_summary_is_bounded_and_night_summary_requires_meaningful_signal(self):
        local_day = date(2026, 11, 16)
        overdue = self.task("کار عقب‌افتاده", due_on=local_day - timedelta(days=2))
        tomorrow = self.task("اولویت فردا", due_on=local_day + timedelta(days=1))
        completed = self.task("کار انجام‌شده", status=WorkItem.STATUS_DONE)
        WorkItem.objects.filter(pk=completed.pk).update(
            updated_at=datetime(2026, 11, 16, 14, tzinfo=ZoneInfo("Asia/Tehran")),
            # The night count reads the completion instant, not the last edit.
            completed_at=datetime(2026, 11, 16, 14, tzinfo=ZoneInfo("Asia/Tehran")),
        )
        morning = build_morning_summary(self.workspace, self.profile, local_day)
        self.assertIsNotNone(morning)
        self.assertLessEqual(len(morning["body"]), 280)
        self.assertLessEqual(len(morning["titles"]), 3)
        self.assertIn(overdue.title, morning["titles"])
        self.assertIn("url", morning)

        night = build_night_summary(self.workspace, self.profile, local_day)
        self.assertIsNotNone(night)
        self.assertEqual(night["completed_count"], 1)
        self.assertIn(tomorrow.title, night["titles"])

        empty_day = local_day - timedelta(days=10)
        self.assertIsNone(build_night_summary(self.workspace, self.profile, empty_day))

    def test_summary_preview_endpoint_returns_both_kinds_without_provider_call(self):
        day = date(2026, 11, 16)
        self.task("کار فردا", due_on=day + timedelta(days=1))
        for kind in ("morning_digest", "night_summary"):
            response = self.client.get(f"/api/notifications/summary/?kind={kind}&date={day.isoformat()}")
            self.assertEqual(response.status_code, 200, response.data)
            self.assertEqual(response.data["delivery_kind"], kind)
            self.assertIn("payload", response.data)

    def test_push_click_event_is_bounded_and_does_not_store_endpoint_or_text(self):
        subscription = self.subscription()
        delivery = DailyPushDelivery.objects.create(
            workspace=self.workspace,
            subscription=subscription,
            local_date=date(2026, 11, 16),
            delivery_kind=DailyPushDelivery.KIND_MORNING_DIGEST,
        )
        delivery_id = delivery.pk
        response = self.client.post(
            "/api/push/events/",
            {
                "event": "click",
                "delivery_id": str(delivery_id),
                "delivery_kind": "morning_digest",
                "local_date": "2026-11-16",
                "url": "https://secret.example/not-for-storage",
                "body": "متن اعلان نباید ذخیره شود",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 202, response.data)
        event = ProductEvent.objects.get(event_name="push_opened")
        self.assertEqual(event.entity_id, delivery_id)
        self.assertNotIn("url", event.properties)
        self.assertNotIn("body", event.properties)

    @override_settings(WEB_PUSH_VAPID_PUBLIC_KEY="", WEB_PUSH_VAPID_PRIVATE_KEY="")
    def test_date_only_items_are_owned_by_digest_when_enabled(self):
        self.enable("web_push", "scheduled_item_push")
        sub = self.subscription()
        self.profile.daily_push_enabled = True
        self.profile.morning_digest_enabled = True
        self.profile.save(update_fields=["daily_push_enabled", "morning_digest_enabled"])
        item = self.task("فقط در مرور صبح", due_on=date(2026, 11, 16))
        with patch("push_notifications.services.vapid_configuration_ready", return_value=True):
            self.assertEqual(
                materialize_item_push_deliveries(
                    datetime(2026, 11, 16, 8, tzinfo=ZoneInfo("Asia/Tehran"))
                ),
                0,
            )
        self.assertFalse(ItemPushDelivery.objects.filter(subscription=sub, work_item=item).exists())

        self.profile.morning_digest_enabled = False
        self.profile.save(update_fields=["morning_digest_enabled"])
        with patch("push_notifications.services.vapid_configuration_ready", return_value=True):
            self.assertEqual(
                materialize_item_push_deliveries(
                    datetime(2026, 11, 16, 8, tzinfo=ZoneInfo("Asia/Tehran"))
                ),
                1,
            )
        self.assertTrue(ItemPushDelivery.objects.filter(subscription=sub, work_item=item).exists())

    @override_settings(WEB_PUSH_VAPID_PUBLIC_KEY="", WEB_PUSH_VAPID_PRIVATE_KEY="")
    def test_profile_policy_changes_reschedule_pending_item_delivery(self):
        self.enable("web_push", "scheduled_item_push")
        sub = self.subscription()
        self.profile.daily_push_enabled = True
        self.profile.morning_digest_enabled = False
        self.profile.save(update_fields=["daily_push_enabled", "morning_digest_enabled"])
        item = self.task("زمان‌دار", due_on=date(2026, 11, 16), remind_time=time(10, 30))
        tick = datetime(2026, 11, 16, 8, tzinfo=ZoneInfo("Asia/Tehran"))
        with patch("push_notifications.services.vapid_configuration_ready", return_value=True):
            self.assertEqual(materialize_item_push_deliveries(tick), 1)
            row = ItemPushDelivery.objects.get(subscription=sub, work_item=item)
            old_signature = row.schedule_signature
            self.profile.quiet_start = time(9)
            self.profile.quiet_end = time(8)
            self.profile.save(update_fields=["quiet_start", "quiet_end"])
            self.assertEqual(materialize_item_push_deliveries(tick), 0)
        row.refresh_from_db()
        self.assertNotEqual(row.schedule_signature, old_signature)

    @override_settings(WEB_PUSH_VAPID_PUBLIC_KEY="", WEB_PUSH_VAPID_PRIVATE_KEY="")
    def test_generic_scheduler_sends_one_morning_and_one_night_delivery_per_device(self):
        self.enable("web_push")
        sub = self.subscription()
        self.profile.daily_push_enabled = True
        self.profile.morning_digest_enabled = True
        self.profile.night_summary_enabled = True
        self.profile.morning_digest_time = time(8)
        self.profile.night_summary_time = time(21)
        self.profile.save(update_fields=[
            "daily_push_enabled", "morning_digest_enabled", "night_summary_enabled",
            "morning_digest_time", "night_summary_time",
        ])
        self.task("کار امروز", due_on=date(2026, 11, 16))
        completed = self.task("کار تمام‌شده", status=WorkItem.STATUS_DONE)
        WorkItem.objects.filter(pk=completed.pk).update(
            updated_at=datetime(2026, 11, 16, 12, tzinfo=ZoneInfo("Asia/Tehran")),
            # The night count reads the completion instant, not the last edit.
            completed_at=datetime(2026, 11, 16, 12, tzinfo=ZoneInfo("Asia/Tehran")),
        )
        morning = datetime(2026, 11, 16, 8, tzinfo=ZoneInfo("Asia/Tehran"))
        night = datetime(2026, 11, 16, 21, tzinfo=ZoneInfo("Asia/Tehran"))
        with patch("push_notifications.services.vapid_configuration_ready", return_value=True), patch(
            "push_notifications.services._send_subscription", return_value=(True, None)
        ) as send, patch("push_notifications.services.timezone.now", return_value=morning):
            self.assertEqual(materialize_daily_push_deliveries(morning), 2)
            self.assertEqual(schedule_daily_pushes(morning), 1)
            self.assertEqual(schedule_daily_pushes(morning), 0)
        morning_delivery = DailyPushDelivery.objects.get(
            subscription=sub, local_date=morning.date(), delivery_kind=DailyPushDelivery.KIND_MORNING_DIGEST
        )
        self.assertEqual(morning_delivery.status, DailyPushDelivery.STATUS_SENT)
        self.assertEqual(send.call_args.args[1]["delivery_kind"], DailyPushDelivery.KIND_MORNING_DIGEST)
        with patch("push_notifications.services.vapid_configuration_ready", return_value=True), patch(
            "push_notifications.services._send_subscription", return_value=(True, None)
        ) as send_night, patch("push_notifications.services.timezone.now", return_value=night):
            self.assertEqual(schedule_daily_pushes(night), 1)
        night_delivery = DailyPushDelivery.objects.get(
            subscription=sub, local_date=night.date(), delivery_kind=DailyPushDelivery.KIND_NIGHT_SUMMARY
        )
        self.assertEqual(night_delivery.status, DailyPushDelivery.STATUS_SENT)
        self.assertEqual(send_night.call_args.args[1]["delivery_kind"], DailyPushDelivery.KIND_NIGHT_SUMMARY)
