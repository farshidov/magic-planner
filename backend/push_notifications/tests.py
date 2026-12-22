import base64
import hashlib
import uuid
from datetime import date, datetime, time, timedelta, timezone as dt_timezone
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from workgraph.testing import FixtureAPIClient, bind_fixture_owner
from django.contrib.auth import get_user_model
from django.db import DatabaseError, connection, transaction
from django.test import TestCase, override_settings
from django.utils import timezone
from py_vapid import Vapid02
from rest_framework_simplejwt.tokens import RefreshToken

from accounts.models import Profile
from analytics.models import WorkspaceFeatureFlag
from graph.models import WorkItem, Workspace
from graph.dates import local_today
from planning.models import PrimaryFocusAssignment, StrategicCommitment

from .models import DailyPushDelivery, ItemPushDelivery, ReleasePushDelivery, WebPushSubscription
from .policy import allowed_intervals, is_within_allowed_window, plan_item_push_at, plan_push_at
from .services import _send_subscription, materialize_item_push_deliveries, schedule_daily_must_win_pushes, schedule_item_pushes

User = get_user_model()
def key_bytes(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode().rstrip("=")


PRIVATE_KEY = key_bytes((1).to_bytes(32, "big"))
PUBLIC_KEY = base64.urlsafe_b64encode(
    Vapid02.from_raw(PRIVATE_KEY.encode()).public_key.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
).decode().rstrip("=")
SUBJECT = "mailto:push@example.test"


class PlanningWindowPolicyTests(TestCase):
    def profile(self, **values):
        defaults = {
            "timezone": "Asia/Tehran",
            "morning_start": time(7, 30),
            "morning_end": time(9),
            "quiet_start": time(22),
            "quiet_end": time(8),
        }
        defaults.update(values)
        return SimpleNamespace(**defaults)

    def test_morning_window_is_intersected_with_overnight_quiet_hours(self):
        profile = self.profile()
        intervals = allowed_intervals(profile, date(2026, 9, 27))
        self.assertEqual(len(intervals), 1)
        start, end = intervals[0]
        self.assertEqual(start.astimezone(ZoneInfo("Asia/Tehran")).time(), time(8))
        self.assertEqual(end.astimezone(ZoneInfo("Asia/Tehran")).time(), time(9))
        self.assertFalse(is_within_allowed_window(profile, start - timedelta(seconds=1)))
        self.assertTrue(is_within_allowed_window(profile, start))
        self.assertFalse(is_within_allowed_window(profile, end))

    def test_conflicting_quiet_hours_leave_no_usable_interval(self):
        profile = self.profile(quiet_start=time(7), quiet_end=time(10))
        self.assertEqual(allowed_intervals(profile, date(2026, 9, 27)), [])

    @override_settings(WEB_PUSH_MINIMUM_ATTENTION_GAP_MINUTES=5)
    def test_window_is_skipped_when_remaining_time_is_under_the_configured_gap(self):
        profile = self.profile(quiet_start=time(0), quiet_end=time(0))
        now = datetime(2026, 9, 27, 8, 56, tzinfo=ZoneInfo("Asia/Tehran"))
        planned, reason = plan_push_at(profile, now.date(), now)
        self.assertIsNone(planned)
        self.assertEqual(reason, "no_valid_gap")

    def test_nonexistent_dst_start_moves_to_first_real_local_minute_and_fold_is_stable(self):
        spring = self.profile(
            timezone="America/Los_Angeles",
            morning_start=time(2, 15),
            morning_end=time(4),
            quiet_start=time(0), quiet_end=time(0),
        )
        start, end = allowed_intervals(spring, date(2026, 3, 8))[0]
        self.assertEqual(start.astimezone(ZoneInfo(spring.timezone)).time(), time(3))
        self.assertEqual(end.astimezone(ZoneInfo(spring.timezone)).time(), time(4))

        fall = self.profile(
            timezone="America/Los_Angeles",
            morning_start=time(1, 15),
            morning_end=time(2),
            quiet_start=time(0), quiet_end=time(0),
        )
        fall_start, fall_end = allowed_intervals(fall, date(2026, 11, 1))[0]
        self.assertEqual(fall_start.astimezone(dt_timezone.utc).hour, 8)
        self.assertEqual(fall_end.astimezone(dt_timezone.utc).hour, 10)

    def test_item_push_time_keeps_a_picked_time_in_quiet_hours_and_dst_boundary(self):
        overnight = self.profile()
        planned, kind = plan_item_push_at(overnight, date(2026, 9, 27), time(23))
        self.assertEqual(kind, "explicit_time")
        self.assertEqual(planned.astimezone(ZoneInfo("Asia/Tehran")).time(), time(23))
        self.assertEqual(planned.astimezone(ZoneInfo("Asia/Tehran")).date(), date(2026, 9, 27))
        # No picked time: the app's own fallback still waits for quiet hours to end.
        early = self.profile(morning_start=time(7))
        planned, kind = plan_item_push_at(early, date(2026, 9, 27), None)
        self.assertEqual(kind, "due_fallback")
        self.assertEqual(planned.astimezone(ZoneInfo("Asia/Tehran")).time(), time(8))
        spring = self.profile(
            timezone="America/Los_Angeles", quiet_start=time(0), quiet_end=time(0),
        )
        planned, kind = plan_item_push_at(spring, date(2026, 3, 8), time(2, 15))
        self.assertEqual(kind, "explicit_time")
        self.assertEqual(planned.astimezone(ZoneInfo(spring.timezone)).time(), time(3))


@override_settings(
    WEB_PUSH_VAPID_PUBLIC_KEY=PUBLIC_KEY,
    WEB_PUSH_VAPID_PRIVATE_KEY=PRIVATE_KEY,
    WEB_PUSH_VAPID_SUBJECT=SUBJECT,
    WEB_PUSH_MINIMUM_ATTENTION_GAP_MINUTES=5,
)
class PushApiAndSchedulerTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="push@example.test", email="push@example.test")
        self.profile = Profile.objects.create(user=self.user, email_verified_at=timezone.now(), morning_digest_enabled=False, night_summary_enabled=False)
        self.client = FixtureAPIClient()
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(self.user).access_token}")
        self.set_context(self.user.pk)
        bind_fixture_owner(self.user)
        self.workspace = Workspace.objects.create(owner=self.user)
        self.device_id = uuid.uuid4()

    def set_context(self, user_id=None, staff=False):
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("SELECT set_config('app.user_id', %s, false)", [str(user_id or "")])
                cursor.execute("SELECT set_config('app.is_staff', %s, false)", ["1" if staff else "0"])

    def disable(self, *keys):
        self.set_context(self.user.pk)
        for key in keys:
            WorkspaceFeatureFlag.objects.update_or_create(
                workspace=self.workspace, key=key, defaults={"enabled": False}
            )

    def enable(self, *keys):
        self.set_context(self.user.pk)
        for key in keys:
            WorkspaceFeatureFlag.objects.update_or_create(
                workspace=self.workspace, key=key, defaults={"enabled": True}
            )

    def subscription_payload(self, *, endpoint="https://fcm.googleapis.com/fcm/send/test", device=None):
        return {
            "device_id": str(device or self.device_id),
            "endpoint": endpoint,
            "p256dh": key_bytes(bytes(range(65))),
            "auth": key_bytes(bytes(range(16))),
            "browser": "chrome",
            "platform": "android",
        }

    def add_subscription(self):
        payload = self.subscription_payload()
        return WebPushSubscription.objects.create(
            user=self.user,
            device_id=self.device_id,
            endpoint=payload["endpoint"],
            endpoint_hash=hashlib.sha256(payload["endpoint"].encode()).hexdigest(),
            p256dh=payload["p256dh"],
            auth=payload["auth"],
            browser=payload["browser"],
            platform=payload["platform"],
        )

    @patch("pywebpush.webpush")
    def test_provider_send_is_encrypted_push_with_zero_ttl_and_server_vapid_claims(self, webpush):
        subscription = self.add_subscription()
        message = {"title": "تعهد اصلی امروز آماده است", "body": "امروز: کار مهم", "url": "/?tab=today"}
        self.assertEqual(_send_subscription(subscription, message), (True, None))
        kwargs = webpush.call_args.kwargs
        self.assertEqual(kwargs["subscription_info"]["endpoint"], subscription.endpoint)
        self.assertEqual(kwargs["subscription_info"]["keys"], {
            "p256dh": subscription.p256dh,
            "auth": subscription.auth,
        })
        self.assertEqual(kwargs["ttl"], 0)
        self.assertEqual(kwargs["timeout"], 5)
        self.assertEqual(kwargs["vapid_private_key"], PRIVATE_KEY)
        self.assertEqual(kwargs["vapid_claims"], {"sub": SUBJECT})
        self.assertIn("تعهد اصلی امروز آماده است", kwargs["data"])

    def add_task(self):
        objective = WorkItem.objects.create(
            workspace=self.workspace, title="هدف فروش", okr_level=WorkItem.OKR_OBJECTIVE
        )
        result = WorkItem.objects.create(
            workspace=self.workspace, title="نتیجهٔ مشتریان", okr_level=WorkItem.OKR_KEY_RESULT, parent=objective
        )
        initiative = WorkItem.objects.create(
            workspace=self.workspace, title="ابتکار فروش", okr_level=WorkItem.OKR_INITIATIVE, parent=result
        )
        task = WorkItem.objects.create(
            workspace=self.workspace, title="تماس با مشتری", okr_level=WorkItem.OKR_TASK, parent=initiative
        )
        return objective, task

    def test_push_is_default_on_can_be_switched_off_and_api_never_returns_endpoint_or_keys(self):
        self.disable("web_push")
        response = self.client.get(f"/api/push/subscription/?device_id={self.device_id}")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.data["available"])
        self.assertIsNone(response.data["public_key"])
        WorkspaceFeatureFlag.objects.filter(workspace=self.workspace, key="web_push").delete()  # back to the default (on)
        response = self.client.post("/api/push/subscription/", self.subscription_payload(), format="json")
        self.assertEqual(response.status_code, 201, response.data)
        status_response = self.client.get(f"/api/push/subscription/?device_id={self.device_id}")
        self.assertTrue(status_response.data["available"])
        self.assertTrue(status_response.data["subscribed"])
        self.assertNotIn("endpoint", status_response.data)
        self.assertNotIn("auth", status_response.data)
        self.set_context(self.user.pk)
        self.assertTrue(Profile.objects.get(user=self.user).daily_push_enabled)
        self.assertTrue(Profile.objects.get(user=self.user).morning_digest_enabled)

    def test_public_key_is_not_advertised_when_it_does_not_match_server_private_key(self):
        self.enable("web_push", "weekly_planning")
        with override_settings(WEB_PUSH_VAPID_PUBLIC_KEY="B" * 87):
            response = self.client.get(f"/api/push/subscription/?device_id={self.device_id}")
        self.assertFalse(response.data["available"])
        self.assertIsNone(response.data["public_key"])

    def test_active_device_count_is_bounded(self):
        self.enable("web_push", "weekly_planning")
        for index in range(5):
            payload = self.subscription_payload(device=uuid.uuid4())
            payload["endpoint"] = f"https://fcm.googleapis.com/fcm/send/test-{index}"
            response = self.client.post("/api/push/subscription/", payload, format="json")
            self.assertEqual(response.status_code, 201, response.data)
        payload = self.subscription_payload(device=uuid.uuid4())
        payload["endpoint"] = "https://fcm.googleapis.com/fcm/send/test-over-limit"
        response = self.client.post("/api/push/subscription/", payload, format="json")
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.data["code"], "push_device_limit")

    def test_untrusted_endpoint_hosts_are_rejected_to_prevent_server_side_requests(self):
        self.enable("web_push", "weekly_planning")
        response = self.client.post(
            "/api/push/subscription/",
            self.subscription_payload(endpoint="https://127.0.0.1/admin"),
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.set_context(self.user.pk)
        self.assertFalse(WebPushSubscription.objects.exists())

    def test_morning_window_preferences_are_validated_and_saved_with_account_timezone(self):
        response = self.client.patch(
            "/api/auth/me/",
            {"morning_start": "08:15", "morning_end": "10:30", "timezone": "America/Los_Angeles"},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["morning_start"], "08:15")
        self.assertEqual(response.data["morning_end"], "10:30")
        self.assertEqual(response.data["timezone"], "America/Los_Angeles")
        invalid = self.client.patch(
            "/api/auth/me/", {"morning_start": "10:30", "morning_end": "10:30"}, format="json"
        )
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(invalid.data["code"], "morning_window_invalid")

    def test_device_subscription_isolated_and_revoked_only_by_its_owner(self):
        self.enable("web_push", "weekly_planning")
        row = self.add_subscription()
        other = User.objects.create_user(username="other-push@example.test", email="other-push@example.test")
        Profile.objects.create(user=other, email_verified_at=timezone.now())
        other_client = FixtureAPIClient()
        other_client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(other).access_token}")
        response = other_client.get(f"/api/push/subscription/?device_id={self.device_id}")
        self.assertFalse(response.data["subscribed"])
        response = other_client.delete("/api/push/subscription/", {"device_id": str(self.device_id)}, format="json")
        self.assertEqual(response.status_code, 204)
        self.set_context(self.user.pk)
        row.refresh_from_db()
        self.assertTrue(row.enabled)
        response = self.client.delete("/api/push/subscription/", {"device_id": str(self.device_id)}, format="json")
        self.assertEqual(response.status_code, 204)
        self.set_context(self.user.pk)
        self.assertFalse(Profile.objects.get(user=self.user).daily_push_enabled)
        row.refresh_from_db()
        self.assertEqual(row.endpoint, "")
        self.assertEqual(row.p256dh, "")
        self.assertEqual(row.auth, "")

    def test_scheduler_sends_once_at_midpoint_inside_window_with_shared_deep_link(self):
        self.enable("web_push", "weekly_planning")
        subscription = self.add_subscription()
        self.profile.daily_push_enabled = True
        self.profile.save(update_fields=["daily_push_enabled"])
        objective, task = self.add_task()
        PrimaryFocusAssignment.objects.create(workspace=self.workspace, objective=objective, started_at=timezone.now())
        zone = ZoneInfo("Asia/Tehran")
        first_tick = datetime(2026, 9, 27, 8, 0, tzinfo=zone)
        due_tick = datetime(2026, 9, 27, 8, 30, tzinfo=zone)
        with patch("push_notifications.services.timezone.now", return_value=first_tick), patch(
            "push_notifications.services._send_subscription", return_value=(True, None)
        ) as send:
            self.assertEqual(schedule_daily_must_win_pushes(first_tick), 0)
            delivery = DailyPushDelivery.objects.get(subscription=subscription, local_date=first_tick.date())
            self.assertEqual(delivery.planned_for.astimezone(zone).time(), time(8, 30))
            self.assertEqual(send.call_count, 0)
        with patch("push_notifications.services.timezone.now", return_value=due_tick), patch(
            "push_notifications.services._send_subscription", return_value=(True, None)
        ) as send:
            self.assertEqual(schedule_daily_must_win_pushes(due_tick), 1)
            self.assertEqual(schedule_daily_must_win_pushes(due_tick), 0)
            message = send.call_args.args[1]
            self.assertIn(task.title, message["body"])
            self.assertIn(objective.title, message["body"])
            self.assertEqual(message["tag"], "must-win:2026-09-27")
            self.assertIn("focus=must-win", message["url"])
        delivery.refresh_from_db()
        subscription.refresh_from_db()
        self.assertEqual(delivery.status, DailyPushDelivery.STATUS_SENT)
        self.assertIsNotNone(subscription.last_success_at)

    def test_scheduler_skips_after_window_without_changing_work(self):
        self.enable("web_push", "weekly_planning")
        subscription = self.add_subscription()
        self.profile.daily_push_enabled = True
        self.profile.save(update_fields=["daily_push_enabled"])
        _, task = self.add_task()
        zone = ZoneInfo("Asia/Tehran")
        late = datetime(2026, 9, 27, 9, 1, tzinfo=zone)
        with patch("push_notifications.services.timezone.now", return_value=late), patch(
            "push_notifications.services._send_subscription", return_value=(True, None)
        ) as send:
            self.assertEqual(schedule_daily_must_win_pushes(late), 0)
            send.assert_not_called()
        delivery = DailyPushDelivery.objects.get(subscription=subscription, local_date=late.date())
        self.assertEqual(delivery.status, DailyPushDelivery.STATUS_SKIPPED)
        self.assertEqual(task.status, WorkItem.STATUS_NOT_STARTED)

    def test_expired_endpoint_is_disabled_and_execution_state_is_untouched(self):
        self.enable("web_push", "weekly_planning")
        subscription = self.add_subscription()
        self.profile.daily_push_enabled = True
        self.profile.save(update_fields=["daily_push_enabled"])
        _, task = self.add_task()
        commitment = StrategicCommitment.objects.create(
            workspace=self.workspace,
            task=task,
            date=date(2026, 9, 27),
            status=StrategicCommitment.STATUS_ACTIVE,
            source=StrategicCommitment.SOURCE_DAILY_RECOMMENDATION,
            planned_at=timezone.now(),
        )
        zone = ZoneInfo("Asia/Tehran")
        due = datetime(2026, 9, 27, 8, 30, tzinfo=zone)
        first_tick = datetime(2026, 9, 27, 8, 0, tzinfo=zone)
        with patch("push_notifications.services.timezone.now", return_value=first_tick), patch(
            "push_notifications.services._send_subscription", return_value=(False, 410)
        ) as send:
            schedule_daily_must_win_pushes(first_tick)
            send.assert_not_called()
        with patch("push_notifications.services.timezone.now", return_value=due), patch(
            "push_notifications.services._send_subscription", return_value=(False, 410)
        ) as send:
            self.assertEqual(schedule_daily_must_win_pushes(due), 0)
            send.assert_called_once()
        subscription.refresh_from_db()
        self.profile.refresh_from_db()
        task.refresh_from_db()
        commitment.refresh_from_db()
        self.assertFalse(subscription.enabled)
        self.assertEqual(subscription.endpoint, "")
        self.assertFalse(self.profile.daily_push_enabled)
        self.assertEqual(task.status, WorkItem.STATUS_NOT_STARTED)
        self.assertEqual(commitment.status, StrategicCommitment.STATUS_ACTIVE)

    def test_item_delivery_can_be_switched_off_and_materializes_explicit_time(self):
        self.disable("scheduled_item_push")
        subscription = self.add_subscription()
        self.profile.daily_push_enabled = True
        self.profile.save(update_fields=["daily_push_enabled"])
        _, task = self.add_task()
        task.due_on = date(2026, 9, 27)
        task.remind_time = time(10, 30)
        task.save(update_fields=["due_on", "remind_time", "updated_at"])
        tick = datetime(2026, 9, 27, 10, 0, tzinfo=ZoneInfo("Asia/Tehran"))
        self.assertEqual(materialize_item_push_deliveries(tick), 0)
        self.enable("scheduled_item_push")
        self.assertEqual(materialize_item_push_deliveries(tick), 1)
        delivery = ItemPushDelivery.objects.get(subscription=subscription, work_item=task)
        self.assertEqual(delivery.event_kind, ItemPushDelivery.EVENT_EXPLICIT_TIME)
        self.assertEqual(delivery.planned_for.astimezone(ZoneInfo("Asia/Tehran")).time(), time(10, 30))

    def test_item_delivery_supersedes_stale_scheduled_event_kind(self):
        self.enable("web_push", "scheduled_item_push")
        subscription = self.add_subscription()
        self.profile.daily_push_enabled = True
        self.profile.save(update_fields=["daily_push_enabled"])
        _, task = self.add_task()
        task.due_on = date(2026, 9, 27)
        task.save(update_fields=["due_on", "updated_at"])
        tick = datetime(2026, 9, 27, 8, 0, tzinfo=ZoneInfo("Asia/Tehran"))
        materialize_item_push_deliveries(tick)
        fallback = ItemPushDelivery.objects.get(subscription=subscription, work_item=task)
        self.assertEqual(fallback.event_kind, ItemPushDelivery.EVENT_DUE_FALLBACK)

        task.remind_time = time(10, 30)
        task.save(update_fields=["remind_time", "updated_at"])
        materialize_item_push_deliveries(tick)
        fallback.refresh_from_db()
        explicit = ItemPushDelivery.objects.get(
            subscription=subscription,
            work_item=task,
            event_kind=ItemPushDelivery.EVENT_EXPLICIT_TIME,
        )
        self.assertEqual(fallback.status, ItemPushDelivery.STATUS_SKIPPED)
        self.assertEqual(fallback.error_code, "superseded_schedule")
        self.assertEqual(explicit.status, ItemPushDelivery.STATUS_SCHEDULED)

    def test_item_dispatch_queues_a_retry_and_revalidates_source_before_it(self):
        self.enable("web_push", "scheduled_item_push")
        subscription = self.add_subscription()
        self.profile.daily_push_enabled = True
        self.profile.save(update_fields=["daily_push_enabled"])
        _, task = self.add_task()
        task.due_on = date(2026, 9, 27)
        task.save(update_fields=["due_on", "updated_at"])
        tick = datetime(2026, 9, 27, 8, 0, tzinfo=ZoneInfo("Asia/Tehran"))
        materialize_item_push_deliveries(tick)
        with patch("push_notifications.services.timezone.now", return_value=tick + timedelta(minutes=1)), patch(
            "push_notifications.services._send_subscription", return_value=(False, None)
        ) as send:
            schedule_item_pushes(tick + timedelta(minutes=1))
        delivery = ItemPushDelivery.objects.get(subscription=subscription, work_item=task)
        # A timeout is retried after a backoff instead of losing the reminder.
        self.assertEqual((delivery.status, delivery.attempt_count, delivery.error_code),
                         (ItemPushDelivery.STATUS_SCHEDULED, 1, "retrying"))
        send.assert_called_once()
        task.status = WorkItem.STATUS_DONE
        task.save(update_fields=["status", "updated_at"])
        with patch("push_notifications.services.timezone.now", return_value=tick + timedelta(minutes=2)), patch(
            "push_notifications.services._send_subscription"
        ) as send_again:
            self.assertEqual(schedule_item_pushes(tick + timedelta(minutes=2)), 0)
        send_again.assert_not_called()

    def test_item_delivery_is_tenant_scoped_under_postgres_rls(self):
        self.enable("web_push", "scheduled_item_push")
        subscription = self.add_subscription()
        _, task = self.add_task()
        row = ItemPushDelivery.objects.create(
            workspace=self.workspace,
            subscription=subscription,
            work_item=task,
            source_local_date=date(2026, 9, 27),
            event_kind=ItemPushDelivery.EVENT_DUE_FALLBACK,
            planned_for=datetime(2026, 9, 27, 8, tzinfo=ZoneInfo("Asia/Tehran")),
            timezone_name="Asia/Tehran",
            source_revision=task.updated_at.isoformat(),
            schedule_signature="test",
        )
        self.assertTrue(ItemPushDelivery.objects.filter(pk=row.pk).exists())
        if connection.vendor == "postgresql":
            other = User.objects.create_user(username="other-item-push@example.test", email="other-item-push@example.test")
            Profile.objects.create(user=other, email_verified_at=timezone.now())
            self.set_context(other.pk)
            self.assertFalse(ItemPushDelivery.objects.filter(pk=row.pk).exists())
            self.set_context(self.user.pk)

    def test_item_delivery_rls_rejects_cross_tenant_insert(self):
        if connection.vendor != "postgresql":
            self.skipTest("PostgreSQL RLS integration test")
        self.enable("web_push", "scheduled_item_push")
        other = User.objects.create_user(
            username="other-forged-push@example.test", email="other-forged-push@example.test"
        )
        Profile.objects.create(user=other, email_verified_at=timezone.now())
        self.set_context(other.pk)
        other_workspace = Workspace.objects.create(owner=other)
        other_task = WorkItem.objects.create(
            workspace=other_workspace, title="کار دیگر", okr_level=WorkItem.OKR_TASK
        )
        endpoint = "https://fcm.googleapis.com/fcm/send/other-forged"
        other_subscription = WebPushSubscription.objects.create(
            user=other,
            device_id=uuid.uuid4(),
            endpoint=endpoint,
            endpoint_hash=hashlib.sha256(endpoint.encode()).hexdigest(),
            p256dh="p256dh",
            auth="auth",
        )
        self.set_context(self.user.pk)
        with self.assertRaises(DatabaseError):
            with transaction.atomic():
                ItemPushDelivery.objects.create(
                    workspace=other_workspace,
                    subscription=other_subscription,
                    work_item=other_task,
                    source_local_date=date(2026, 9, 27),
                    event_kind=ItemPushDelivery.EVENT_DUE_FALLBACK,
                    planned_for=datetime(2026, 9, 27, 8, tzinfo=ZoneInfo("Asia/Tehran")),
                    timezone_name="Asia/Tehran",
                    source_revision=other_task.updated_at.isoformat(),
                    schedule_signature="forged",
                )
        self.set_context(self.user.pk)

    def test_release_delivery_is_tenant_scoped_under_postgres_rls(self):
        self.enable("web_push", "release_push")
        subscription = self.add_subscription()
        row = ReleasePushDelivery.objects.create(
            workspace=self.workspace,
            subscription=subscription,
            release_version="0.8.1",
            planned_for=datetime(2026, 9, 27, 8, tzinfo=ZoneInfo("Asia/Tehran")),
        )
        self.assertTrue(ReleasePushDelivery.objects.filter(pk=row.pk).exists())
        if connection.vendor == "postgresql":
            other = User.objects.create_user(username="other-release-push@example.test", email="other-release-push@example.test")
            Profile.objects.create(user=other, email_verified_at=timezone.now())
            self.set_context(other.pk)
            self.assertFalse(ReleasePushDelivery.objects.filter(pk=row.pk).exists())
            self.set_context(self.user.pk)

    def test_item_delivery_projection_reports_server_owned_row(self):
        self.enable("web_push", "scheduled_item_push")
        subscription = self.add_subscription()
        self.profile.daily_push_enabled = True
        self.profile.save(update_fields=["daily_push_enabled"])
        _, task = self.add_task()
        task.due_on = local_today()
        task.save(update_fields=["due_on", "updated_at"])
        materialize_item_push_deliveries(datetime.combine(task.due_on, time(8), tzinfo=ZoneInfo("Asia/Tehran")))
        response = self.client.get(f"/api/reminders/?device_id={subscription.device_id}")
        self.assertTrue(response.data["delivery_capabilities"]["scheduled_items"])
        row = next(item for item in response.data["reminders"] if item.get("work_item_id") == str(task.pk))
        self.assertIn("server_delivery", row)
        self.assertEqual(row["server_delivery"]["event_kind"], ItemPushDelivery.EVENT_DUE_FALLBACK)
        random_device = uuid.uuid4()
        self.assertFalse(
            self.client.get(f"/api/reminders/?device_id={random_device}").data["delivery_capabilities"]["scheduled_items"]
        )
        self.set_context(self.user.pk)
        subscription.enabled = False
        subscription.save(update_fields=["enabled", "updated_at"])
        self.assertFalse(
            self.client.get(f"/api/reminders/?device_id={subscription.device_id}").data["delivery_capabilities"]["scheduled_items"]
        )

    def test_server_test_push_goes_through_the_push_service(self):
        from django.core.cache import cache
        cache.clear()
        url = "/api/push/test/"
        self.assertEqual(self.client.post(url, {"device_id": str(self.device_id)}, format="json").data["code"], "not_subscribed")
        subscription = self.add_subscription()
        with patch("push_notifications.services._send_subscription", return_value=(True, None)) as send:
            response = self.client.post(url, {"device_id": str(self.device_id)}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["accepted"])
        self.assertEqual(send.call_args.kwargs, {"ttl": 300, "urgency": "high"})
        self.assertEqual(send.call_args.args[1]["tag"], "wg-server-test")
        with patch("push_notifications.services._send_subscription", return_value=(False, 410)):
            response = self.client.post(url, {"device_id": str(self.device_id)}, format="json")
        self.assertEqual(response.data["code"], "subscription_expired")
        subscription.refresh_from_db()
        self.assertFalse(subscription.enabled)

    def test_projection_ignores_other_days_and_nudges(self):
        self.enable("web_push", "scheduled_item_push")
        subscription = self.add_subscription()
        _, task = self.add_task()
        task.due_on = local_today()
        task.remind_time = time(23, 30)
        task.save(update_fields=["due_on", "remind_time", "updated_at"])
        for day, kind in ((local_today() - timedelta(days=1), ItemPushDelivery.EVENT_EXPLICIT_TIME),
                          (local_today(), ItemPushDelivery.EVENT_NUDGE)):
            ItemPushDelivery.objects.create(
                workspace=self.workspace, subscription=subscription, work_item=task, source_local_date=day,
                event_kind=kind, sequence=1, planned_for=timezone.now(), timezone_name="Asia/Tehran",
                source_revision="r", schedule_signature="s", status=ItemPushDelivery.STATUS_SENT, sent_at=timezone.now(),
            )
        response = self.client.get(f"/api/reminders/?device_id={subscription.device_id}")
        row = next(item for item in response.data["reminders"] if item.get("work_item_id") == str(task.pk))
        self.assertNotIn("server_delivery", row)

    def test_deferred_items_do_not_remind_in_app(self):
        _, task = self.add_task()
        task.due_on = local_today()
        task.defer_on = local_today() + timedelta(days=1)
        task.save(update_fields=["due_on", "defer_on", "updated_at"])
        response = self.client.get("/api/reminders/")
        self.assertFalse(any(item.get("work_item_id") == str(task.pk) for item in response.data["reminders"]))

    def test_reminder_list_cost_does_not_grow_with_items(self):
        for n in range(3):
            WorkItem.objects.create(workspace=self.workspace, title=f"t{n}", okr_level=WorkItem.OKR_TASK, due_on=local_today())
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        from graph.reminders import build_reminders
        with CaptureQueriesContext(connection) as few:
            build_reminders(self.workspace, self.profile)
        for n in range(10):
            WorkItem.objects.create(workspace=self.workspace, title=f"u{n}", okr_level=WorkItem.OKR_TASK, due_on=local_today())
        with CaptureQueriesContext(connection) as many:
            build_reminders(self.workspace, self.profile)
        self.assertEqual(len(few), len(many))

    def test_item_dispatch_rechecks_vapid_and_clears_last_device_consent_on_410(self):
        self.enable("web_push", "scheduled_item_push")
        subscription = self.add_subscription()
        self.profile.daily_push_enabled = True
        self.profile.save(update_fields=["daily_push_enabled"])
        _, task = self.add_task()
        task.due_on = date(2026, 9, 27)
        task.save(update_fields=["due_on", "updated_at"])
        tick = datetime(2026, 9, 27, 8, 1, tzinfo=ZoneInfo("Asia/Tehran"))
        materialize_item_push_deliveries(tick)
        with override_settings(WEB_PUSH_VAPID_PUBLIC_KEY="", WEB_PUSH_VAPID_PRIVATE_KEY=""):
            with patch("push_notifications.services._send_subscription") as send:
                self.assertEqual(schedule_item_pushes(tick), 0)
            send.assert_not_called()
        delivery = ItemPushDelivery.objects.get(subscription=subscription, work_item=task)
        self.assertEqual(delivery.status, ItemPushDelivery.STATUS_SKIPPED)

        # Recreate a scheduled identity to exercise the terminal 410 path.
        delivery.status = ItemPushDelivery.STATUS_SCHEDULED
        delivery.error_code = ""
        delivery.planned_for = tick - timedelta(minutes=1)
        delivery.save(update_fields=["status", "error_code", "planned_for"])
        with patch("push_notifications.services.timezone.now", return_value=tick), patch(
            "push_notifications.services._send_subscription", return_value=(False, 410)
        ):
            schedule_item_pushes(tick)
        self.profile.refresh_from_db()
        self.assertFalse(self.profile.daily_push_enabled)

    def test_item_timing_keeps_picked_time_shifts_fallback_and_resolves_dst_gap(self):
        quiet = SimpleNamespace(
            timezone="Asia/Tehran", morning_start=time(7, 30), quiet_start=time(22), quiet_end=time(8)
        )
        planned, kind = plan_item_push_at(quiet, date(2026, 9, 27), time(0, 11))
        self.assertEqual(kind, ItemPushDelivery.EVENT_EXPLICIT_TIME)
        self.assertEqual(planned.astimezone(ZoneInfo("Asia/Tehran")).time(), time(0, 11))
        planned, kind = plan_item_push_at(quiet, date(2026, 9, 27), None)
        self.assertEqual(kind, ItemPushDelivery.EVENT_DUE_FALLBACK)
        self.assertEqual(planned.astimezone(ZoneInfo("Asia/Tehran")).time(), time(8))
        dst = SimpleNamespace(
            timezone="America/Los_Angeles", morning_start=time(7), quiet_start=time(0), quiet_end=time(0)
        )
        planned, _ = plan_item_push_at(dst, date(2026, 3, 8), time(2, 15))
        self.assertEqual(planned.astimezone(ZoneInfo("America/Los_Angeles")).time(), time(3))

    def test_item_materialization_excludes_deferred_and_dispatch_skips_old_catchup(self):
        self.enable("web_push", "scheduled_item_push")
        subscription = self.add_subscription()
        self.profile.daily_push_enabled = True
        self.profile.save(update_fields=["daily_push_enabled"])
        _, task = self.add_task()
        task.due_on = date(2026, 9, 27)
        task.defer_on = date(2026, 9, 28)
        task.save(update_fields=["due_on", "defer_on", "updated_at"])
        tick = datetime(2026, 9, 27, 8, 0, tzinfo=ZoneInfo("Asia/Tehran"))
        self.assertEqual(materialize_item_push_deliveries(tick), 0)
        task.defer_on = None
        task.save(update_fields=["defer_on", "updated_at"])
        self.assertEqual(materialize_item_push_deliveries(tick), 1)
        with patch("push_notifications.services.timezone.now", return_value=tick + timedelta(minutes=61)), patch(
            "push_notifications.services._send_subscription"
        ) as send:
            schedule_item_pushes(tick + timedelta(minutes=61))
        delivery = ItemPushDelivery.objects.get(subscription=subscription, work_item=task)
        self.assertEqual(delivery.status, ItemPushDelivery.STATUS_SKIPPED)
        self.assertEqual(delivery.error_code, "late_for_digest")
        send.assert_not_called()

    def test_item_deletion_cascades_pending_delivery_without_provider_call(self):
        self.enable("web_push", "scheduled_item_push")
        subscription = self.add_subscription()
        self.profile.daily_push_enabled = True
        self.profile.save(update_fields=["daily_push_enabled"])
        _, task = self.add_task()
        task.due_on = date(2026, 9, 27)
        task.save(update_fields=["due_on", "updated_at"])
        tick = datetime(2026, 9, 27, 8, 0, tzinfo=ZoneInfo("Asia/Tehran"))
        materialize_item_push_deliveries(tick)
        delivery_id = ItemPushDelivery.objects.get(subscription=subscription, work_item=task).pk
        task.delete()
        self.assertFalse(ItemPushDelivery.objects.filter(pk=delivery_id).exists())
        with patch("push_notifications.services._send_subscription") as send:
            self.assertEqual(schedule_item_pushes(tick + timedelta(minutes=1)), 0)
        send.assert_not_called()

    def test_expired_item_sending_lease_becomes_terminal_unknown(self):
        self.enable("web_push", "scheduled_item_push")
        subscription = self.add_subscription()
        self.profile.daily_push_enabled = True
        self.profile.save(update_fields=["daily_push_enabled"])
        _, task = self.add_task()
        task.due_on = date(2026, 9, 27)
        task.save(update_fields=["due_on", "updated_at"])
        tick = datetime(2026, 9, 27, 8, 0, tzinfo=ZoneInfo("Asia/Tehran"))
        materialize_item_push_deliveries(tick)
        delivery = ItemPushDelivery.objects.get(subscription=subscription, work_item=task)
        delivery.status = ItemPushDelivery.STATUS_SENDING
        delivery.attempt_started_at = tick - timedelta(seconds=601)
        delivery.save(update_fields=["status", "attempt_started_at"])
        with patch("push_notifications.services._send_subscription") as send:
            self.assertEqual(schedule_item_pushes(tick), 0)
        delivery.refresh_from_db()
        self.assertEqual(delivery.status, ItemPushDelivery.STATUS_UNKNOWN)
        self.assertEqual(delivery.error_code, "delivery_outcome_unknown")
        send.assert_not_called()
