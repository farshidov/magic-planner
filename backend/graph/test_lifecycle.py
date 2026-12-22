"""Routine lifecycle regression tests (0.12).

Covers initiative closure, repeating tasks and their edge cases.
"""
from datetime import date, time, timedelta
from io import StringIO

from django.core.cache import cache
from django.core.management import call_command
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework_simplejwt.tokens import AccessToken

from graph.dates import local_today
from graph.models import WorkItem
from push_notifications import test_scheduling as fixtures
from push_notifications.actions import make_action_token
from push_notifications.models import ItemPushDelivery
from workgraph.testing import FixtureAPIClient

@override_settings(
    WEB_PUSH_VAPID_PUBLIC_KEY=fixtures.PUBLIC_KEY,
    WEB_PUSH_VAPID_PRIVATE_KEY=fixtures.PRIVATE_KEY,
    WEB_PUSH_VAPID_SUBJECT=fixtures.SUBJECT,
    WEB_PUSH_MINIMUM_ATTENTION_GAP_MINUTES=5,
)
class InitiativeClosureChecks(TestCase):
    def setUp(self):
        cache.clear()
        # Reuse the one-device fixture and its mocked push provider.
        fixtures.ItemReminderSequenceTests.setUp(self)
        self.client = FixtureAPIClient()
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {AccessToken.for_user(self.user)}")
        self.day = local_today()
        self.parent = WorkItem.objects.create(
            workspace=self.workspace, title="Example project", okr_level="initiative", status="in_progress",
        )
        self.child = fixtures.ItemReminderSequenceTests.task(
            self, parent=self.parent, recurrence="daily", due_on=self.day, status="in_progress",
        )

    def close(self):
        response = self.client.patch(f"/api/items/{self.parent.pk}/", {"status": "done"}, format="json")
        self.assertEqual(response.status_code, 200)
        self.parent.refresh_from_db()
        self.assertEqual(self.parent.status, "done")

    def tick(self, hour, minute):
        return fixtures.ItemReminderSequenceTests.tick(self, fixtures.at(self.day, hour, minute))

    def test_close_retires_daily_and_weekly_and_preserves_history_and_one_offs(self):
        weekly = fixtures.ItemReminderSequenceTests.task(
            self, parent=self.parent, recurrence="weekly", due_on=self.day + timedelta(days=4),
        )
        one_off = fixtures.ItemReminderSequenceTests.task(self, parent=self.parent, due_on=self.day)
        past = fixtures.ItemReminderSequenceTests.task(
            self, parent=self.parent, recurrence="daily", status="done", due_on=self.day - timedelta(days=1),
        )
        self.close()
        for row in (past, one_off):
            original = (row.status, row.recurrence, row.due_on)
            row.refresh_from_db()
            self.assertEqual((row.status, row.recurrence, row.due_on), original)
        for row in (self.child, weekly):
            with self.subTest(frequency=row.recurrence):
                row.refresh_from_db()
                self.assertEqual(row.status, "dropped")
                self.assertEqual(row.recurrence, "none")

    def test_legacy_closed_parent_cannot_spawn_via_checkin(self):
        # Simulate a pre-fix row. Direct fixture update intentionally bypasses the new transition.
        WorkItem.objects.filter(pk=self.parent.pk).update(status="done")
        result = self.client.post("/api/execution/checkins/", {
            "task_id": str(self.child.pk), "result": "done", "expected_updated_at": self.child.updated_at.isoformat(),
            "idempotency_key": "old-checkin",
        }, format="json")
        self.assertFalse(WorkItem.objects.filter(parent=self.parent).exclude(pk=self.child.pk).exists())
        self.assertEqual(result.status_code, 409)

    def test_legacy_closed_parent_cannot_spawn_via_patch(self):
        WorkItem.objects.filter(pk=self.parent.pk).update(status="done")
        response = self.client.patch(f"/api/items/{self.child.pk}/", {"status": "done"}, format="json")
        self.assertFalse(WorkItem.objects.filter(parent=self.parent).exclude(pk=self.child.pk).exists())
        self.assertEqual(response.status_code, 409)

    def test_reminders_and_calendar_agree_with_today_even_before_repair(self):
        WorkItem.objects.filter(pk=self.parent.pk).update(status="done")
        pk = str(self.child.pk)
        today = self.client.get("/api/today/").json()["items"]
        reminders = self.client.get("/api/reminders/").json()["reminders"]
        cells = self.client.get("/api/calendar/").json()["cells"]
        day = next(c for c in cells if c and c["gregorian"] == self.day.isoformat())
        self.assertNotIn(pk, [row["id"] for row in today])
        with self.subTest(surface="reminders"):
            self.assertNotIn(pk, [row["work_item_id"] for row in reminders])
        with self.subTest(surface="calendar"):
            self.assertEqual(day["open_count"], 0)

    def test_preplanned_alarm_never_sends_after_close(self):
        self.assertEqual(self.tick(9, 0).call_count, 0)
        rows = ItemPushDelivery.objects.filter(work_item=self.child, status="scheduled")
        self.assertTrue(rows.exists())
        self.close()
        with self.subTest(stage="cancel"):
            self.assertFalse(rows.exists())
        with self.subTest(stage="dispatch"):
            self.assertEqual(self.tick(10, 31).call_count, 0)

    def test_old_notification_cannot_snooze_after_close(self):
        self.assertEqual(self.tick(10, 31).call_count, 1)
        token = make_action_token(ItemPushDelivery.objects.get(work_item=self.child, status="sent"))
        self.close()
        result = FixtureAPIClient().post("/api/push/act/", {
            "token": token, "action": "snooze", "minutes": 15,
        }, format="json")
        self.assertFalse(ItemPushDelivery.objects.filter(work_item=self.child, event_kind="snooze").exists())
        self.assertTrue(result.status_code == 409 or result.data.get("already"))

    def test_control_open_parent_still_repeats_once(self):
        result = self.client.patch(f"/api/items/{self.child.pk}/", {"status": "done"}, format="json")
        self.assertEqual(result.status_code, 200)
        self.assertEqual(WorkItem.objects.filter(
            parent=self.parent, recurrence="daily", due_on=self.day + timedelta(days=1),
            status__in=WorkItem.STATUS_ACTIVE,
        ).count(), 1)


@override_settings(
    WEB_PUSH_VAPID_PUBLIC_KEY=fixtures.PUBLIC_KEY,
    WEB_PUSH_VAPID_PRIVATE_KEY=fixtures.PRIVATE_KEY,
    WEB_PUSH_VAPID_SUBJECT=fixtures.SUBJECT,
    WEB_PUSH_MINIMUM_ATTENTION_GAP_MINUTES=5,
)
class AncestorClosureChecks(TestCase):
    def setUp(self):
        cache.clear()
        fixtures.ItemReminderSequenceTests.setUp(self)
        self.client = FixtureAPIClient()
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {AccessToken.for_user(self.user)}")
        self.day = local_today()
        ws = self.workspace
        self.goal = WorkItem.objects.create(workspace=ws, title="Goal", okr_level="objective", status="in_progress")
        self.kr = WorkItem.objects.create(workspace=ws, title="KR", okr_level="key_result", parent=self.goal,
                                          status="in_progress", metric_target=10, metric_current=0)
        self.project = WorkItem.objects.create(workspace=ws, title="Project", okr_level="initiative",
                                               parent=self.kr, status="in_progress")
        self.child = fixtures.ItemReminderSequenceTests.task(
            self, parent=self.project, recurrence="daily", due_on=self.day, status="in_progress",
        )

    def tick(self, hour, minute):
        return fixtures.ItemReminderSequenceTests.tick(self, fixtures.at(self.day, hour, minute))

    def _surfaces(self):
        pk = str(self.child.pk)
        today = [row["id"] for row in self.client.get("/api/today/").json()["items"]]
        reminders = [row["work_item_id"] for row in self.client.get("/api/reminders/").json()["reminders"]]
        return pk, today, reminders

    def _assert_silent_everywhere(self):
        pk, today, reminders = self._surfaces()
        self.assertNotIn(pk, today)  # Today already hides it: this is the reference behaviour.
        with self.subTest(surface="reminders"):
            self.assertNotIn(pk, reminders)
        with self.subTest(surface="push"):
            self.assertEqual(self.tick(10, 31).call_count, 0)
        with self.subTest(surface="recurrence"):
            self.client.patch(f"/api/items/{self.child.pk}/", {"status": "done"}, format="json")
            self.assertFalse(WorkItem.objects.filter(parent=self.project, status__in=WorkItem.STATUS_ACTIVE)
                             .exclude(pk=self.child.pk).exists())

    def test_dropped_initiative_silences_its_routines(self):
        # «کنار گذاشته شده» is a stronger stop signal than «انجام شده»; the P0 brief leaves it out.
        WorkItem.objects.filter(pk=self.project.pk).update(status="dropped")
        self._assert_silent_everywhere()

    def test_finished_goal_silences_routines_two_levels_down(self):
        WorkItem.objects.filter(pk=self.goal.pk).update(status="done")
        self._assert_silent_everywhere()

    def test_finished_key_result_silences_routines_one_level_down(self):
        WorkItem.objects.filter(pk=self.kr.pk).update(status="done")
        self._assert_silent_everywhere()

    def test_reopening_a_dropped_project_resumes_without_backlog(self):
        # Decision 15 Dec: dropped = paused, reopen resumes from the next occurrence, no backlog.
        WorkItem.objects.filter(pk=self.child.pk).update(due_on=self.day - timedelta(days=3))
        self.assertEqual(self.client.patch(f"/api/items/{self.project.pk}/", {"status": "dropped"}, format="json").status_code, 200)
        self.child.refresh_from_db()
        with self.subTest(stage="paused rows are not rewritten"):
            self.assertEqual((self.child.status, self.child.recurrence), ("in_progress", "daily"))
        self.assertEqual(self.client.patch(f"/api/items/{self.project.pk}/", {"status": "in_progress"}, format="json").status_code, 200)
        self.child.refresh_from_db()
        with self.subTest(stage="resumes today, not overdue"):
            self.assertEqual(self.child.due_on, self.day)
        with self.subTest(stage="no copies for paused days"):
            self.assertEqual(WorkItem.objects.filter(parent=self.project).count(), 1)

    def test_control_open_chain_still_reminds_and_repeats(self):
        pk, today, reminders = self._surfaces()
        self.assertIn(pk, today)
        self.assertIn(pk, reminders)
        self.assertEqual(self.tick(10, 31).call_count, 1)


class CalendarCostProbe(TestCase):
    """Not an assertion of the target, a measurement: prints queries for 6 vs 60 dated items."""

    def setUp(self):
        fixtures.ItemReminderSequenceTests.setUp(self)
        self.client = FixtureAPIClient()
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {AccessToken.for_user(self.user)}")

    def _count(self, path):
        self.client.get(path)  # warm workspace/pack creation
        with CaptureQueriesContext(connection) as ctx:
            self.assertEqual(self.client.get(path).status_code, 200)
        return len(ctx.captured_queries)

    def test_calendar_query_growth(self):
        day = local_today()
        for n in range(6):
            fixtures.ItemReminderSequenceTests.task(self, due_on=day + timedelta(days=n % 5))
        small = {p: self._count(p) for p in ("/api/today/", "/api/calendar/")}
        for n in range(54):
            fixtures.ItemReminderSequenceTests.task(self, due_on=day + timedelta(days=n % 5))
        large = {p: self._count(p) for p in ("/api/today/", "/api/calendar/")}
        print(f"\nquery counts 6 items: {small}  60 items: {large}")
        self.assertLessEqual(large["/api/calendar/"], small["/api/calendar/"] + 5)


@override_settings(
    WEB_PUSH_VAPID_PUBLIC_KEY=fixtures.PUBLIC_KEY,
    WEB_PUSH_VAPID_PRIVATE_KEY=fixtures.PRIVATE_KEY,
    WEB_PUSH_VAPID_SUBJECT=fixtures.SUBJECT,
    WEB_PUSH_MINIMUM_ATTENTION_GAP_MINUTES=5,
)
class LifecycleBehaviourTests(TestCase):
    def setUp(self):
        cache.clear()
        fixtures.ItemReminderSequenceTests.setUp(self)
        self.client = FixtureAPIClient()
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {AccessToken.for_user(self.user)}")
        self.day = local_today()
        self.parent = WorkItem.objects.create(
            workspace=self.workspace, title="Example project", okr_level="initiative", status="in_progress",
        )
        self.child = fixtures.ItemReminderSequenceTests.task(
            self, parent=self.parent, recurrence="daily", due_on=self.day, status="in_progress",
        )

    def patch(self, item, body):
        return self.client.patch(f"/api/items/{item.pk}/", body, format="json")

    def tick(self, hour, minute):
        return fixtures.ItemReminderSequenceTests.tick(self, fixtures.at(self.day, hour, minute))

    def test_completion_receipt_and_undo_restore_the_routine(self):
        done = self.patch(self.parent, {"status": "done"})
        self.assertEqual(done.status_code, 200)
        self.assertEqual(done.data["stopped_routines"], [str(self.child.pk)])
        self.child.refresh_from_db()
        self.assertEqual((self.child.status, self.child.recurrence, self.child.recurrence_stop_reason),
                         ("dropped", "none", "initiative_completed"))
        undo = self.patch(self.parent, {"status": "in_progress", "closure_undo_token": done.data["closure_undo_token"]})
        self.assertEqual(undo.status_code, 200, undo.data)
        self.child.refresh_from_db()
        self.assertEqual((self.child.status, self.child.recurrence, self.child.recurrence_stop_reason),
                         ("in_progress", "daily", ""))
        self.assertEqual(self.child.due_on, self.day)

    def test_stale_undo_changes_nothing(self):
        done = self.patch(self.parent, {"status": "done"})
        self.child.refresh_from_db()
        self.child.title = "edited after"
        self.child.save()
        undo = self.patch(self.parent, {"status": "in_progress", "closure_undo_token": done.data["closure_undo_token"]})
        self.assertEqual(undo.status_code, 409)
        self.parent.refresh_from_db()
        self.child.refresh_from_db()
        self.assertEqual((self.parent.status, self.child.status), ("done", "dropped"))

    def test_reopen_keeps_ended_routines_ended_until_explicit_restart(self):
        self.patch(self.parent, {"status": "done"})
        self.assertEqual(self.patch(self.parent, {"status": "in_progress"}).status_code, 200)
        self.child.refresh_from_db()
        self.assertEqual(self.child.status, "dropped")
        state = self.client.get(f"/api/items/{self.child.pk}/").data["routine_state"]
        self.assertEqual(state, "ended")
        self.assertEqual(self.patch(self.child, {"status": "in_progress"}).status_code, 409)
        restarted = self.patch(self.child, {"restart_routine": True})
        self.assertEqual(restarted.status_code, 200, restarted.data)
        self.assertEqual((restarted.data["recurrence"], restarted.data["status"], restarted.data["routine_state"]),
                         ("daily", "not_started", "active"))

    def test_completed_at_follows_the_done_transition(self):
        one_off = WorkItem.objects.create(workspace=self.workspace, title="one", okr_level="task", status="in_progress")
        self.patch(one_off, {"status": "done"})
        one_off.refresh_from_db()
        stamp = one_off.completed_at
        self.assertIsNotNone(stamp)
        self.patch(one_off, {"title": "renamed"})
        one_off.refresh_from_db()
        self.assertEqual(one_off.completed_at, stamp)
        self.patch(one_off, {"status": "in_progress"})
        one_off.refresh_from_db()
        self.assertIsNone(one_off.completed_at)

    def test_two_routines_with_one_title_each_get_their_successor(self):
        twin = fixtures.ItemReminderSequenceTests.task(
            self, parent=self.parent, recurrence="daily", due_on=self.day, status="in_progress", remind_time=time(18, 0),
        )
        self.assertEqual(self.child.title, twin.title)
        self.assertIsNotNone(self.patch(self.child, {"status": "done"}).data["spawned_id"])
        self.assertIsNotNone(self.patch(twin, {"status": "done"}).data["spawned_id"])

    def test_overdue_planned_only_routine_keeps_reminding(self):
        from planning.models import TaskSchedule
        planned = fixtures.ItemReminderSequenceTests.task(self, recurrence="daily", due_on=None, status="in_progress")
        TaskSchedule.objects.create(workspace=self.workspace, work_item=planned,
                                    planned_on=self.day - timedelta(days=3), remind_basis="planned")
        WorkItem.objects.filter(pk=self.child.pk).update(recurrence="none", remind_time=None)
        self.assertEqual(self.tick(10, 31).call_count, 1)

    def test_planned_today_and_overdue_make_one_reminder_row(self):
        from planning.models import TaskSchedule
        WorkItem.objects.filter(pk=self.child.pk).update(due_on=self.day - timedelta(days=1))
        TaskSchedule.objects.create(workspace=self.workspace, work_item=self.child, planned_on=self.day, remind_basis="planned")
        rows = [r for r in self.client.get("/api/reminders/").data["reminders"] if r["work_item_id"] == str(self.child.pk)]
        self.assertEqual(len(rows), 1)

    def test_repair_command_is_dry_run_then_idempotent(self):
        self.tick(9, 0)
        queued = ItemPushDelivery.objects.filter(work_item=self.child, status="scheduled")
        self.assertEqual(queued.count(), 1)
        WorkItem.objects.filter(pk=self.parent.pk).update(status="done")
        out = StringIO()
        call_command("repair_closed_routines", stdout=out)
        self.child.refresh_from_db()
        self.assertEqual(self.child.status, "in_progress")
        self.assertIn("'routines_stopped': 1", out.getvalue())
        self.assertIn("'deliveries_skipped': 1", out.getvalue())
        self.assertTrue(queued.exists())
        applied = StringIO()
        call_command("repair_closed_routines", "--apply", stdout=applied)
        self.assertIn("'deliveries_skipped': 1", applied.getvalue())
        self.assertFalse(queued.exists())
        self.child.refresh_from_db()
        self.assertEqual((self.child.status, self.child.recurrence_stop_reason), ("dropped", "initiative_completed"))
        again = StringIO()
        call_command("repair_closed_routines", "--apply", stdout=again)
        self.assertIn("'routines_stopped': 0", again.getvalue())
        self.assertIn("'deliveries_skipped': 0", again.getvalue())

    def test_paused_days_are_not_missed(self):
        from graph.stats import routine_strips
        WorkItem.objects.filter(pk=self.child.pk).update(due_on=self.day - timedelta(days=4))
        start = timezone.now() - timedelta(days=2)
        WorkItem.objects.filter(pk=self.parent.pk).update(
            status="dropped", pause_log=[{"start": start.isoformat(), "end": None, "status": "dropped"}])
        strip = next(s for s in routine_strips(self.workspace) if s["item_id"] == str(self.child.pk))
        states = {row["date"]: row["state"] for row in strip["days"]}
        for back in range(0, 3):
            self.assertEqual(states[(self.day - timedelta(days=back)).isoformat()], "paused")
        self.assertEqual(states[(self.day - timedelta(days=4)).isoformat()], "missed")
        self.assertEqual(strip["eligible"], 2)  # days -4 and -3 only

    def test_calendar_rejects_bad_params_and_stats_has_one_counting_path(self):
        self.assertEqual(self.client.get("/api/calendar/?month=13").status_code, 400)
        self.assertEqual(self.client.get("/api/calendar/?year=abc").status_code, 400)
        self.patch(self.child, {"status": "done"})
        stats = self.client.get("/api/stats/").data
        self.assertEqual(stats["days"][self.day.isoformat()]["done"], 1)
        self.assertEqual(self.client.get("/api/today/").data["summary"]["done"], 1)
        self.assertEqual(self.client.get("/api/stats/?from=2026-01-01&to=2026-12-31").status_code, 400)
