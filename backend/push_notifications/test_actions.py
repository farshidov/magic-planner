import hashlib
import uuid
from datetime import time, timedelta
from unittest.mock import patch

from workgraph.testing import FixtureAPIClient, bind_fixture_owner
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework_simplejwt.tokens import RefreshToken

from accounts.models import Profile
from analytics.models import WorkspaceFeatureFlag
from graph.dates import local_today
from graph.models import WorkItem, Workspace

from .actions import make_action_token
from .models import ItemPushDelivery, WebPushSubscription
from .services import _item_message, schedule_item_pushes

User = get_user_model()


class ReminderButtonTests(TestCase):
    def setUp(self):
        cache.clear()  # throttle counters
        self.user = User.objects.create_user(username="buttons@example.test", email="buttons@example.test")
        self.profile = Profile.objects.create(
            user=self.user, email_verified_at=timezone.now(), daily_push_enabled=True,
            quiet_start=time(0, 0), quiet_end=time(0, 0),  # no quiet hours, so timing is exact
        )
        bind_fixture_owner(self.user)
        self.workspace = Workspace.objects.create(owner=self.user)
        for key in ("web_push", "scheduled_item_push"):
            WorkspaceFeatureFlag.objects.update_or_create(workspace=self.workspace, key=key, defaults={"enabled": True})
        self.phone = self.subscription()
        self.anon = FixtureAPIClient()  # the service worker sends no JWT

    def subscription(self):
        device_id = uuid.uuid4()
        endpoint = f"https://fcm.googleapis.com/fcm/send/{device_id}"
        return WebPushSubscription.objects.create(
            user=self.user, device_id=device_id, endpoint=endpoint,
            endpoint_hash=hashlib.sha256(endpoint.encode()).hexdigest(),
            p256dh="p256dh", auth="auth", browser="chrome", platform="android",
        )

    def task(self, **extra):
        return WorkItem.objects.create(
            workspace=self.workspace, title="زنگ به سارا", okr_level=WorkItem.OKR_TASK,
            due_on=local_today(), status=WorkItem.STATUS_IN_PROGRESS, **extra,
        )

    def sent_delivery(self, item, subscription=None):
        return ItemPushDelivery.objects.create(
            workspace=self.workspace, subscription=subscription or self.phone, work_item=item,
            source_local_date=item.due_on, event_kind=ItemPushDelivery.EVENT_DUE_FALLBACK,
            planned_for=timezone.now() - timedelta(minutes=5), timezone_name=self.profile.timezone,
            source_revision=item.updated_at.isoformat(), schedule_signature="x",
            status=ItemPushDelivery.STATUS_SENT, sent_at=timezone.now(),
        )

    def act(self, delivery, action, **extra):
        return self.anon.post("/api/push/act/", {"token": make_action_token(delivery), "action": action, **extra}, format="json")

    def test_push_carries_two_buttons_and_a_token(self):
        item = self.task()
        message = _item_message(item, self.sent_delivery(item), self.profile)
        self.assertEqual([a["action"] for a in message["actions"]], ["done", "snooze"])
        self.assertEqual(message["actions"][1]["title"], "۱۵ دقیقه بعد")
        self.assertEqual(message["snooze_minutes"], 15)
        self.assertTrue(message["action_token"])
        self.assertTrue(message["require_interaction"])
        self.assertFalse(message["renotify"])

    def test_done_button_finishes_item_without_login_and_spends_the_token(self):
        item = self.task(recurrence=WorkItem.RECUR_DAILY)
        delivery = self.sent_delivery(item)
        response = self.act(delivery, "done")
        self.assertEqual(response.status_code, 200, response.data)
        item.refresh_from_db()
        self.assertEqual(item.status, WorkItem.STATUS_DONE)
        self.assertEqual(item.field_provenance.get("status"), {"source": "user"})
        # Same path as the item sheet: a recurring task spawns its next open row.
        self.assertTrue(WorkItem.objects.filter(
            workspace=self.workspace, title=item.title, status=WorkItem.STATUS_NOT_STARTED, due_on=item.due_on + timedelta(days=1),
        ).exists())
        delivery.refresh_from_db()
        self.assertEqual(delivery.acted_action, "done")
        again = self.act(delivery, "dropped")
        self.assertEqual(again.status_code, 200)
        self.assertTrue(again.data["already"])
        item.refresh_from_db()
        self.assertEqual(item.status, WorkItem.STATUS_DONE)

    def test_dropped_button(self):
        item = self.task()
        self.assertEqual(self.act(self.sent_delivery(item), "dropped").status_code, 200)
        item.refresh_from_db()
        self.assertEqual(item.status, WorkItem.STATUS_DROPPED)

    def test_item_already_finished_elsewhere_is_reported_not_changed(self):
        item = self.task()
        delivery = self.sent_delivery(item)
        item.status = WorkItem.STATUS_DROPPED
        item.save()
        response = self.act(delivery, "done")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["already"])
        item.refresh_from_db()
        self.assertEqual(item.status, WorkItem.STATUS_DROPPED)

    def test_snooze_reminds_every_device_again_and_replaces_older_snooze(self):
        laptop = self.subscription()
        item = self.task()
        delivery = self.sent_delivery(item)
        before = timezone.now()
        response = self.act(delivery, "snooze", minutes=30)
        self.assertEqual(response.status_code, 200, response.data)
        rows = ItemPushDelivery.objects.filter(work_item=item, event_kind=ItemPushDelivery.EVENT_SNOOZE)
        self.assertEqual({r.subscription_id for r in rows}, {self.phone.pk, laptop.pk})
        for row in rows:
            self.assertEqual(row.sequence, 1)
            self.assertEqual(row.status, ItemPushDelivery.STATUS_SCHEDULED)
            self.assertAlmostEqual((row.planned_for - before).total_seconds(), 1800, delta=60)
        item.refresh_from_db()
        self.assertEqual(item.status, WorkItem.STATUS_IN_PROGRESS)

        # Snoozing again from the laptop's banner replaces the pending snooze.
        self.act(self.sent_delivery(item, laptop), "snooze", minutes=15)
        self.assertEqual(rows.filter(status=ItemPushDelivery.STATUS_SCHEDULED, sequence=2).count(), 2)
        self.assertEqual(rows.filter(status=ItemPushDelivery.STATUS_SKIPPED, error_code="superseded_snooze").count(), 2)

    def test_snooze_is_sent_even_after_an_edit_and_lapses_when_done(self):
        item = self.task()
        self.act(self.sent_delivery(item), "snooze", minutes=15)
        item.title = "زنگ به سارا و علی"
        item.save()
        ItemPushDelivery.objects.filter(event_kind=ItemPushDelivery.EVENT_SNOOZE).update(planned_for=timezone.now() - timedelta(minutes=1))
        with patch("push_notifications.services.vapid_configuration_ready", return_value=True), patch(
            "push_notifications.services._send_subscription", return_value=(True, None)
        ) as send:
            self.assertEqual(schedule_item_pushes(), 1)
        message = send.call_args.args[1]
        self.assertEqual(message["title"], "یادآوری دوباره")
        self.assertTrue(message["renotify"])
        self.assertEqual(message["body"], "زنگ به سارا و علی")
        self.assertEqual(message["tag"], f"item:{item.id}:{item.due_on.isoformat()}")

        # A second snooze, then the item is finished in the app: nothing is sent.
        snoozed = ItemPushDelivery.objects.get(event_kind=ItemPushDelivery.EVENT_SNOOZE, status=ItemPushDelivery.STATUS_SENT)
        self.act(snoozed, "snooze", minutes=15)
        item.status = WorkItem.STATUS_DONE
        item.save()
        ItemPushDelivery.objects.filter(status=ItemPushDelivery.STATUS_SCHEDULED).update(planned_for=timezone.now() - timedelta(minutes=1))
        with patch("push_notifications.services.vapid_configuration_ready", return_value=True), patch(
            "push_notifications.services._send_subscription", return_value=(True, None)
        ) as send:
            self.assertEqual(schedule_item_pushes(), 0)
        send.assert_not_called()
        self.assertEqual(ItemPushDelivery.objects.get(sequence=2).error_code, "source_changed")

    def test_snooze_keeps_the_asked_time_in_quiet_hours(self):
        self.profile.timezone = "UTC"
        self.profile.quiet_start, self.profile.quiet_end = time(22, 0), time(8, 0)
        self.profile.save()
        item = self.task()
        fixed = timezone.now().replace(hour=21, minute=50, second=0, microsecond=0)
        with patch("push_notifications.actions.timezone.now", return_value=fixed):
            self.assertEqual(self.act(self.sent_delivery(item), "snooze", minutes=30).status_code, 200)
        row = ItemPushDelivery.objects.get(event_kind=ItemPushDelivery.EVENT_SNOOZE)
        self.assertEqual(row.planned_for, fixed + timedelta(minutes=30))

    def test_snooze_shows_its_new_time_on_the_item(self):
        item = self.task(remind_time=time(9, 0))
        owner = FixtureAPIClient()
        owner.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(self.user).access_token}")
        self.assertIsNone(owner.get(f"/api/items/{item.pk}/").json()["snoozed_until"])
        fixed = timezone.now().replace(microsecond=0)
        with patch("push_notifications.actions.timezone.now", return_value=fixed):
            self.assertEqual(self.act(self.sent_delivery(item), "snooze", minutes=15).status_code, 200)
        expected = fixed + timedelta(minutes=15)
        single = owner.get(f"/api/items/{item.pk}/").json()
        self.assertEqual(single["snoozed_until"][:19], expected.isoformat()[:19])
        self.assertEqual(single["remind_time"], "09:00:00")  # the item's own hour is kept
        listed = {row["id"]: row for row in owner.get("/api/items/").json()}
        self.assertEqual(listed[str(item.pk)]["snoozed_until"][:19], expected.isoformat()[:19])
        # Picking a new hour on purpose replaces the snooze.
        self.assertEqual(owner.patch(f"/api/items/{item.pk}/", {"remind_time": "17:00"}, format="json").status_code, 200)
        self.assertIsNone(owner.get(f"/api/items/{item.pk}/").json()["snoozed_until"])
        self.assertEqual(ItemPushDelivery.objects.get(work_item=item, event_kind=ItemPushDelivery.EVENT_SNOOZE).error_code, "reminder_rescheduled")
        # A finished item shows no pending snooze (the row is skipped when it comes due).
        WorkItem.objects.filter(pk=item.pk).update(status=WorkItem.STATUS_DONE)
        self.assertIsNone(owner.get(f"/api/items/{item.pk}/").json()["snoozed_until"])

    def test_bad_requests(self):
        item = self.task()
        delivery = self.sent_delivery(item)
        token = make_action_token(delivery)
        tampered = self.anon.post("/api/push/act/", {"token": token[:-2] + "xx", "action": "done"}, format="json")
        self.assertEqual(tampered.status_code, 403)
        self.assertEqual(self.act(delivery, "snooze", minutes=7).status_code, 400)
        self.assertEqual(self.act(delivery, "delete").status_code, 400)
        delivery.status = ItemPushDelivery.STATUS_SCHEDULED  # never sent, so its token is not live
        delivery.save()
        self.assertEqual(self.act(delivery, "done").status_code, 403)
        item.refresh_from_db()
        self.assertEqual(item.status, WorkItem.STATUS_IN_PROGRESS)

    def test_expired_token_is_refused(self):
        item = self.task()
        delivery = self.sent_delivery(item)
        token = make_action_token(delivery)
        later = timezone.now() + timedelta(hours=49)
        with patch("django.core.signing.time.time", return_value=later.timestamp()):
            response = self.anon.post("/api/push/act/", {"token": token, "action": "done"}, format="json")
        self.assertEqual(response.status_code, 403)

    def test_deleted_item(self):
        item = self.task()
        delivery = self.sent_delivery(item)
        WorkItem.all_objects.filter(pk=item.pk).update(deleted_at=timezone.now())
        self.assertEqual(self.act(delivery, "done").status_code, 404)

    def test_snooze_default_is_a_profile_setting(self):
        client = FixtureAPIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(self.user).access_token}")
        self.assertEqual(client.get("/api/auth/me/").data["snooze_default_minutes"], 15)
        response = client.patch("/api/auth/me/", {"snooze_default_minutes": 60}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["snooze_default_minutes"], 60)
        self.assertEqual(client.patch("/api/auth/me/", {"snooze_default_minutes": 45}, format="json").status_code, 400)
        self.profile.refresh_from_db()
        item = self.task()
        delivery = self.sent_delivery(item)
        message = _item_message(item, delivery, self.profile)
        self.assertEqual(message["actions"][1]["title"], "۱ ساعت بعد")
        self.assertEqual(message["snooze_minutes"], 60)
        # The button sends the default; the server snoozes for that long.
        before = timezone.now()
        self.act(delivery, "snooze", minutes=message["snooze_minutes"])
        row = ItemPushDelivery.objects.get(event_kind=ItemPushDelivery.EVENT_SNOOZE)
        self.assertAlmostEqual((row.planned_for - before).total_seconds(), 3600, delta=60)
