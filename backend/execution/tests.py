from datetime import timedelta

from workgraph.testing import bind_fixture_owner
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from accounts.models import Profile
from analytics.models import ProductEvent
from graph.models import WorkItem, Workspace
from graph.dates import local_today
from planning.models import PrimaryFocusAssignment, StrategicCommitment

from .models import ExecutionRecord

User = get_user_model()


class ExecutionCheckInTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(username="execution@example.com", email="execution@example.com")
        Profile.objects.create(user=self.user, email_verified_at=timezone.now())
        self.client = APIClient()
        token = str(RefreshToken.for_user(self.user).access_token)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
        self._set_context(self.user.pk)
        bind_fixture_owner(self.user)
        self.workspace = Workspace.objects.create(owner=self.user)
        self.initiative = WorkItem.objects.create(
            workspace=self.workspace, title="ابتکار", okr_level="initiative"
        )
        self.task = WorkItem.objects.create(
            workspace=self.workspace,
            title="وظیفه", okr_level="task", parent=self.initiative,
        )

    @staticmethod
    def _set_context(user_id=None, staff=False, local=False):
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("SELECT set_config('app.user_id', %s, %s)", [str(user_id or ""), local])
                cursor.execute("SELECT set_config('app.is_staff', %s, %s)", ["1" if staff else "0", local])

    def commitment(self, status=StrategicCommitment.STATUS_ACTIVE):
        self._set_context(self.user.pk)
        return StrategicCommitment.objects.create(
            workspace=self.workspace,
            task=self.task,
            date=local_today(),
            status=status,
            source=StrategicCommitment.SOURCE_DAILY_RECOMMENDATION,
            planned_at=timezone.now(),
        )

    def submit(self, result, *, task=None, key="checkin-1", **extra):
        self._set_context(self.user.pk)
        target = task or self.task
        target.refresh_from_db()
        body = {
            "task_id": str(target.pk),
            "result": result,
            "expected_updated_at": target.updated_at.isoformat(),
            "idempotency_key": key,
            **extra,
        }
        return self.client.post("/api/execution/checkins/", body, format="json"), body

    def test_done_persists_truth_completes_commitment_and_spawns_recurrence_idempotently(self):
        self.task.recurrence = WorkItem.RECUR_DAILY
        self.task.due_on = local_today()
        self.task.save(update_fields=["recurrence", "due_on", "updated_at"])
        commitment = self.commitment()

        with self.captureOnCommitCallbacks(execute=True):
            response, body = self.submit(
                ExecutionRecord.RESULT_DONE,
                actual_minutes=25,
                friction="محدودیت دسترسی",
                key="done-once",
            )
            self.assertEqual(response.status_code, 201, response.data)
            replay = self.client.post("/api/execution/checkins/", body, format="json")
            self.assertEqual(replay.status_code, 201)
            self.assertEqual(replay.data["record"]["id"], response.data["record"]["id"])

        self._set_context(self.user.pk)
        self.task.refresh_from_db()
        commitment.refresh_from_db()
        record = ExecutionRecord.objects.get(pk=response.data["record"]["id"])
        self.assertEqual(self.task.status, WorkItem.STATUS_DONE)
        self.assertEqual(commitment.status, StrategicCommitment.STATUS_COMPLETED)
        self.assertIsNotNone(commitment.completed_at)
        self.assertEqual(record.actual_minutes, 25)
        self.assertEqual(record.duration_source, ExecutionRecord.DURATION_USER)
        self.assertEqual(record.friction, "محدودیت دسترسی")
        self.assertEqual(ExecutionRecord.objects.filter(task=self.task).count(), 1)
        self.assertTrue(WorkItem.objects.filter(pk=response.data["spawned_id"]).exists())
        self.assertEqual(ProductEvent.objects.filter(workspace=self.workspace, event_name="execution_confirmed").count(), 1)
        self.assertEqual(ProductEvent.objects.filter(workspace=self.workspace, event_name="must_win_completed").count(), 1)

    def test_partly_stays_open_and_did_not_start_is_not_positive_execution(self):
        commitment = self.commitment()
        partly, _ = self.submit(ExecutionRecord.RESULT_PARTLY, key="partly")
        self.assertEqual(partly.status_code, 201, partly.data)
        self._set_context(self.user.pk)
        self.task.refresh_from_db()
        commitment.refresh_from_db()
        self.assertEqual(self.task.status, WorkItem.STATUS_IN_PROGRESS)
        self.assertEqual(commitment.status, StrategicCommitment.STATUS_ACTIVE)
        self.assertIsNone(partly.data["record"]["actual_minutes"])
        self.assertIsNone(partly.data["record"]["duration_source"])

        not_started, _ = self.submit(ExecutionRecord.RESULT_DID_NOT_START, key="did-not-start")
        self.assertEqual(not_started.status_code, 201, not_started.data)
        self._set_context(self.user.pk)
        self.task.refresh_from_db()
        commitment.refresh_from_db()
        self.assertEqual(self.task.status, WorkItem.STATUS_IN_PROGRESS)
        self.assertEqual(commitment.status, StrategicCommitment.STATUS_ACTIVE)
        self.assertEqual(
            ExecutionRecord.objects.filter(task=self.task, result=ExecutionRecord.RESULT_DID_NOT_START).count(), 1
        )

    def test_activation_requires_focus_commitment_and_positive_execution(self):
        self.commitment()
        with self.captureOnCommitCallbacks(execute=True):
            without_focus, _ = self.submit(ExecutionRecord.RESULT_PARTLY, key="activation-no-focus")
            self.assertEqual(without_focus.status_code, 201, without_focus.data)
        self._set_context(self.user.pk)
        self.assertFalse(ProductEvent.objects.filter(workspace=self.workspace, event_name="activation_achieved").exists())

        objective = WorkItem.objects.create(
            workspace=self.workspace, title="هدف", okr_level=WorkItem.OKR_OBJECTIVE
        )
        PrimaryFocusAssignment.objects.create(
            workspace=self.workspace, objective=objective, started_at=timezone.now()
        )
        with self.captureOnCommitCallbacks(execute=True):
            not_started, _ = self.submit(ExecutionRecord.RESULT_DID_NOT_START, key="activation-negative")
            self.assertEqual(not_started.status_code, 201, not_started.data)
        self._set_context(self.user.pk)
        self.assertFalse(ProductEvent.objects.filter(workspace=self.workspace, event_name="activation_achieved").exists())

        with self.captureOnCommitCallbacks(execute=True):
            partly, _ = self.submit(ExecutionRecord.RESULT_PARTLY, key="activation-positive")
            self.assertEqual(partly.status_code, 201, partly.data)
        self._set_context(self.user.pk)
        activation = ProductEvent.objects.get(workspace=self.workspace, event_name="activation_achieved")
        self.assertEqual(activation.properties, {"result": "partly"})

        done, _ = self.submit(ExecutionRecord.RESULT_DONE, key="activation-repeat")
        self.assertEqual(done.status_code, 201, done.data)
        self._set_context(self.user.pk)
        self.assertEqual(ProductEvent.objects.filter(workspace=self.workspace, event_name="activation_achieved").count(), 1)

    def test_idempotency_replays_same_result_and_rejects_key_reuse(self):
        first, body = self.submit(ExecutionRecord.RESULT_PARTLY, key="stable-checkin")
        replay = self.client.post("/api/execution/checkins/", body, format="json")
        self.assertEqual(first.status_code, 201)
        self.assertEqual(replay.status_code, 201)
        self.assertEqual(replay.data["record"]["id"], first.data["record"]["id"])
        conflicting = {**body, "result": ExecutionRecord.RESULT_DONE}
        conflict = self.client.post("/api/execution/checkins/", conflicting, format="json")
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(conflict.data["code"], "idempotency_key_reused")
        self._set_context(self.user.pk)
        self.assertEqual(ExecutionRecord.objects.filter(task=self.task).count(), 1)

    def test_done_undo_restores_status_commitment_and_removes_unused_recurrence(self):
        self.task.recurrence = WorkItem.RECUR_DAILY
        self.task.due_on = local_today()
        self.task.save(update_fields=["recurrence", "due_on", "updated_at"])
        commitment = self.commitment()
        response, _ = self.submit(ExecutionRecord.RESULT_DONE, key="done-undo")
        self.assertEqual(response.status_code, 201, response.data)
        spawned_id = response.data["spawned_id"]

        undo_path = f"/api/execution/checkins/{response.data['record']['id']}/undo/"
        undo_body = {"expected_updated_at": response.data["task"]["updated_at"], "idempotency_key": "undo-once"}
        undone = self.client.post(undo_path, undo_body, format="json")
        self.assertEqual(undone.status_code, 201, undone.data)
        undo_replay = self.client.post(undo_path, undo_body, format="json")
        self.assertEqual(undo_replay.status_code, 201)
        self.assertEqual(undo_replay.data["record"]["id"], undone.data["record"]["id"])
        self._set_context(self.user.pk)
        self.task.refresh_from_db()
        commitment.refresh_from_db()
        self.assertEqual(self.task.status, WorkItem.STATUS_NOT_STARTED)
        self.assertEqual(commitment.status, StrategicCommitment.STATUS_ACTIVE)
        self.assertIsNone(commitment.completed_at)
        self.assertFalse(WorkItem.objects.filter(pk=spawned_id).exists())
        self.assertEqual(ExecutionRecord.objects.filter(task=self.task, kind=ExecutionRecord.KIND_UNDO).count(), 1)

    def test_undo_correction_restores_same_recurrence_successor(self):
        self.task.recurrence = WorkItem.RECUR_DAILY
        self.task.save(update_fields=["recurrence"])
        done, _ = self.submit(ExecutionRecord.RESULT_DONE, key="recurring-done")
        self.assertEqual(done.status_code, 201, done.data)
        successor = done.data["spawned_id"]
        # A same-status correction must pass through the original successor.
        same, _ = self.submit(ExecutionRecord.RESULT_DONE, key="same-done", corrects_id=done.data["record"]["id"])
        self.assertEqual(same.status_code, 201, same.data)
        partly, _ = self.submit(ExecutionRecord.RESULT_PARTLY, key="correct-partly", corrects_id=same.data["record"]["id"])
        self.assertEqual(partly.status_code, 201, partly.data)
        self._set_context(self.user.pk)
        self.assertFalse(WorkItem.objects.filter(pk=successor).exists())
        undo = self.client.post(f"/api/execution/checkins/{partly.data['record']['id']}/undo/", {
            "expected_updated_at": partly.data["task"]["updated_at"], "idempotency_key": "undo-partly",
        }, format="json")
        self.assertEqual(undo.status_code, 201, undo.data)
        self._set_context(self.user.pk)
        self.assertEqual(WorkItem.objects.get(pk=self.task.pk).status, WorkItem.STATUS_DONE)
        self.assertTrue(WorkItem.objects.filter(pk=successor).exists())

    def test_undo_refuses_to_remove_a_recurrence_that_was_used(self):
        self.task.recurrence = WorkItem.RECUR_DAILY
        self.task.due_on = local_today()
        self.task.save(update_fields=["recurrence", "due_on", "updated_at"])
        response, _ = self.submit(ExecutionRecord.RESULT_DONE, key="done-used")
        self._set_context(self.user.pk)
        spawned = WorkItem.objects.get(pk=response.data["spawned_id"])
        spawned.status = WorkItem.STATUS_IN_PROGRESS
        spawned.save(update_fields=["status", "updated_at"])
        result = self.client.post(
            f"/api/execution/checkins/{response.data['record']['id']}/undo/",
            {"expected_updated_at": response.data["task"]["updated_at"], "idempotency_key": "undo-used"},
            format="json",
        )
        self.assertEqual(result.status_code, 409)
        self.assertEqual(result.data["code"], "recurrence_already_used")
        self._set_context(self.user.pk)
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, WorkItem.STATUS_DONE)

    def _open_copies(self):
        self._set_context(self.user.pk)
        return list(
            WorkItem.objects.filter(
                workspace=self.workspace, title=self.task.title, status__in=WorkItem.STATUS_ACTIVE
            ).order_by("due_on")
        )

    def test_sheet_and_checkin_agree_on_first_eligible_day(self):
        from graph.dates import jalali_pretty
        from planning.models import TaskSchedule

        tomorrow = local_today() + timedelta(days=1)
        for cadence, days, planned_only in (("daily", 1, False), ("daily", 1, True), ("weekly", 7, False)):
            self._set_context(self.user.pk)
            task = WorkItem.objects.create(
                workspace=self.workspace, title="routine", okr_level="task", recurrence=cadence,
                due_on=None if planned_only else local_today() + timedelta(days=days),
            )
            if planned_only:
                TaskSchedule.objects.create(workspace=self.workspace, work_item=task, planned_on=tomorrow)
            sheet = self.client.get(f"/api/items/{task.pk}/")
            self.assertEqual(sheet.data["completion_available_on"], tomorrow.isoformat())
            rejected, _ = self.submit("done", task=task, key=str(task.pk))
            self.assertEqual(rejected.status_code, 409)
            self.assertEqual(rejected.data["code"], "recurrence_not_due")
            self.assertIn(jalali_pretty(tomorrow).translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")), rejected.data["detail"])
        self._set_context(self.user.pk)
        self.assertFalse(ExecutionRecord.objects.filter(workspace=self.workspace).exists())

    def test_finish_future_routine_and_undo_restore_the_clock_and_cadence(self):
        from datetime import time
        self.task.recurrence = "daily"
        self.task.remind_time = time(10, 30)
        self.task.due_on = local_today() + timedelta(days=1)
        self.task.save()
        done, body = self.submit("done", key="end-once", routine_action="finish")
        self.assertEqual(done.status_code, 201, done.data)
        self.assertIsNone(done.data["spawned_id"])
        self.assertEqual(self.client.post("/api/execution/checkins/", body, format="json").status_code, 201)
        changed = self.client.post("/api/execution/checkins/", {**body, "routine_action": "early"}, format="json")
        self.assertEqual(changed.status_code, 409)
        self.assertEqual(self._open_copies(), [])
        self.task.refresh_from_db()
        self.assertEqual((self.task.status, self.task.recurrence, self.task.remind_time), ("done", "none", None))
        self.assertIsNotNone(self.task.completed_at)
        from graph.stats import routine_strips
        strip = next(s for s in routine_strips(self.task.workspace) if s["item_id"] == str(self.task.pk))
        self.assertTrue(strip["ended"])
        self.assertEqual(strip["cadence"], "daily")
        undone = self.client.post(f"/api/execution/checkins/{done.data['record']['id']}/undo/", {
            "expected_updated_at": done.data["task"]["updated_at"], "idempotency_key": "undo-end",
        }, format="json")
        self.assertEqual(undone.status_code, 201, undone.data)
        self.assertEqual(len(self._open_copies()), 1)
        self.task.refresh_from_db()
        self.assertEqual((self.task.recurrence, self.task.remind_time), ("daily", time(10, 30)))
        self.assertIsNone(self.task.completed_at)

    def test_early_is_explicit_and_preserves_cadence(self):
        self.task.recurrence = "daily"
        self.task.due_on = local_today() + timedelta(days=1)
        self.task.save()
        done, body = self.submit("done", key="early", routine_action="early")
        self.assertEqual(done.status_code, 201, done.data)
        self.assertEqual(done.data["spawned_due_on"], (self.task.due_on + timedelta(days=1)).isoformat())
        replay = self.client.post("/api/execution/checkins/", body, format="json")
        self.assertEqual(done.data["spawned_id"], replay.data["spawned_id"])
        self.assertEqual(len(self._open_copies()), 1)

    def test_explicit_finish_does_not_bypass_a_paused_parent(self):
        self.task.recurrence = "daily"
        self.task.save()
        WorkItem.objects.filter(pk=self.initiative.pk).update(status="dropped")
        result, _ = self.submit("done", key="paused", routine_action="finish")
        self.assertEqual(result.status_code, 409)
        self.assertEqual(result.data["code"], "routine_paused")

    def test_three_rapid_dones_on_a_daily_task_open_only_tomorrows_copy(self):
        """Production 2026-12-01: three dones in 12s pushed the open copy a week ahead."""
        self.task.recurrence = WorkItem.RECUR_DAILY
        self.task.due_on = local_today()
        self.task.save(update_fields=["recurrence", "due_on", "updated_at"])

        first, _ = self.submit(ExecutionRecord.RESULT_DONE, key="rapid-1")
        self.assertEqual(first.status_code, 201, first.data)
        tomorrow = local_today() + timedelta(days=1)
        self.assertEqual(first.data["spawned_due_on"], tomorrow.isoformat())
        self._set_context(self.user.pk)
        spawned = WorkItem.objects.get(pk=first.data["spawned_id"])

        for key in ("rapid-2", "rapid-3"):
            again, _ = self.submit(ExecutionRecord.RESULT_DONE, task=spawned, key=key)
            self.assertEqual(again.status_code, 409, again.data)
            self.assertEqual(again.data["code"], "recurrence_not_due")
            self.assertIn("نوبت", again.data["detail"])

        open_copies = self._open_copies()
        self.assertEqual([copy.pk for copy in open_copies], [spawned.pk])
        self.assertEqual(open_copies[0].due_on, tomorrow)
        self.assertEqual(open_copies[0].status, WorkItem.STATUS_NOT_STARTED)
        self.assertEqual(ExecutionRecord.objects.filter(task=spawned).count(), 0)

    def test_done_on_an_overdue_daily_task_opens_tomorrow_not_a_past_copy(self):
        self.task.recurrence = WorkItem.RECUR_DAILY
        self.task.due_on = local_today() - timedelta(days=9)
        self.task.save(update_fields=["recurrence", "due_on", "updated_at"])
        response, _ = self.submit(ExecutionRecord.RESULT_DONE, key="overdue")
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data["spawned_due_on"], (local_today() + timedelta(days=1)).isoformat())

    def test_weekly_copy_due_this_week_can_be_done_early_but_not_the_next_one(self):
        self.task.recurrence = WorkItem.RECUR_WEEKLY
        self.task.due_on = local_today() + timedelta(days=3)
        self.task.save(update_fields=["recurrence", "due_on", "updated_at"])
        early, _ = self.submit(ExecutionRecord.RESULT_DONE, key="weekly-early")
        self.assertEqual(early.status_code, 201, early.data)
        self.assertEqual(early.data["spawned_due_on"], (local_today() + timedelta(days=10)).isoformat())
        self._set_context(self.user.pk)
        spawned = WorkItem.objects.get(pk=early.data["spawned_id"])
        ahead, _ = self.submit(ExecutionRecord.RESULT_DONE, task=spawned, key="weekly-ahead")
        self.assertEqual(ahead.status_code, 409, ahead.data)
        self.assertEqual(ahead.data["code"], "recurrence_not_due")
        self.assertEqual(len(self._open_copies()), 1)

    def test_planned_only_daily_task_is_capped_by_its_planned_day(self):
        from planning.models import TaskSchedule

        self.task.recurrence = WorkItem.RECUR_DAILY
        self.task.save(update_fields=["recurrence", "updated_at"])
        TaskSchedule.objects.create(workspace=self.workspace, work_item=self.task, planned_on=local_today(), remind_basis="planned")
        first, _ = self.submit(ExecutionRecord.RESULT_DONE, key="planned-1")
        self.assertEqual(first.status_code, 201, first.data)
        tomorrow = local_today() + timedelta(days=1)
        self.assertEqual(first.data["spawned_due_on"], tomorrow.isoformat())
        self._set_context(self.user.pk)
        spawned = WorkItem.objects.get(pk=first.data["spawned_id"])
        self.assertIsNone(spawned.due_on)
        self.assertEqual(spawned.task_schedule.planned_on, tomorrow)
        again, _ = self.submit(ExecutionRecord.RESULT_DONE, task=spawned, key="planned-2")
        self.assertEqual(again.status_code, 409, again.data)
        self.assertEqual(again.data["code"], "recurrence_not_due")

    def test_an_existing_future_copy_blocks_a_second_one(self):
        self.task.recurrence = WorkItem.RECUR_DAILY
        self.task.due_on = local_today()
        self.task.save(update_fields=["recurrence", "due_on", "updated_at"])
        self._set_context(self.user.pk)
        self.task.refresh_from_db()
        # A copy of the same series (spawned copies share series_id; titles no longer decide).
        WorkItem.objects.create(
            workspace=self.workspace, parent=self.initiative, title=self.task.title, okr_level="task",
            recurrence=WorkItem.RECUR_DAILY, due_on=local_today() + timedelta(days=1),
            series_id=self.task.series_id,
        )
        response, _ = self.submit(ExecutionRecord.RESULT_DONE, key="dup-guard")
        self.assertEqual(response.status_code, 201, response.data)
        self.assertIsNone(response.data["spawned_id"])
        self.assertEqual(len(self._open_copies()), 1)

    def test_correction_is_an_appended_record_and_non_owner_cannot_use_task_id(self):
        first, _ = self.submit(ExecutionRecord.RESULT_PARTLY, key="correct-this")
        corrected, _ = self.submit(
            ExecutionRecord.RESULT_DONE,
            key="correction-one",
            corrects_id=first.data["record"]["id"],
        )
        self.assertEqual(corrected.status_code, 201, corrected.data)
        self.assertEqual(corrected.data["record"]["kind"], ExecutionRecord.KIND_CORRECTION)
        self.assertEqual(corrected.data["record"]["corrects_id"], first.data["record"]["id"])
        self._set_context(self.user.pk)
        self.assertEqual(ExecutionRecord.objects.filter(task=self.task).count(), 2)

        stranger = User.objects.create_user(username="execution-other@example.com")
        self._set_context(stranger.pk)
        foreign_workspace = Workspace.objects.create(owner=stranger)
        foreign_task = WorkItem.objects.create(workspace=foreign_workspace, title="foreign", okr_level="task")
        response = self.client.post(
            "/api/execution/checkins/",
            {"task_id": str(foreign_task.pk), "result": "done", "expected_updated_at": foreign_task.updated_at.isoformat(), "idempotency_key": "foreign"},
            format="json",
        )
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data["code"], "task_unavailable")

    def test_stale_revision_and_untrusted_duration_source_fail_closed(self):
        stale = self.task.updated_at
        self.task.title = "تغییر هم‌زمان"
        self.task.save(update_fields=["title", "updated_at"])
        response = self.client.post(
            "/api/execution/checkins/",
            {"task_id": str(self.task.pk), "result": "done", "expected_updated_at": stale.isoformat(), "idempotency_key": "stale"},
            format="json",
        )
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data["code"], "stale_revision")

        response = self.client.post(
            "/api/execution/checkins/",
            {"task_id": str(self.task.pk), "result": "done", "expected_updated_at": self.task.updated_at.isoformat(), "actual_minutes": 10, "duration_source": "timer", "idempotency_key": "timer-not-yet"},
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(ExecutionRecord.objects.filter(task=self.task).exists())

    def test_task_history_is_scoped_and_protects_its_source(self):
        response, _ = self.submit(ExecutionRecord.RESULT_DID_NOT_START, key="history")
        self.assertEqual(response.status_code, 201, response.data)
        history = self.client.get(f"/api/execution/checkins/?task_id={self.task.pk}")
        self.assertEqual(history.status_code, 200)
        self.assertEqual(len(history.data["records"]), 1)
        deleted = self.client.delete(f"/api/items/{self.task.pk}/")
        self.assertEqual(deleted.status_code, 200)  # goes to the trash; history stays attached
        bind_fixture_owner(self.user)
        self.assertTrue(ExecutionRecord.objects.filter(task_id=self.task.pk).exists())
        self.assertTrue(WorkItem.all_objects.filter(pk=self.task.pk, deleted_at__isnull=False).exists())

    def test_execution_record_rls_requires_workspace_context(self):
        if connection.vendor != "postgresql":
            self.skipTest("PostgreSQL RLS integration test")
        with connection.cursor() as cursor:
            cursor.execute("SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user")
            if cursor.fetchone()[0]:
                self.skipTest("RLS must be tested with a non-bypass application role")
            cursor.execute("SELECT set_config('app.user_id', %s, true)", [str(self.user.pk)])
            cursor.execute("SELECT set_config('app.is_staff', '0', true)")
        response, _ = self.submit(ExecutionRecord.RESULT_PARTLY, key="rls-event")
        self.assertEqual(response.status_code, 201, response.data)
        with connection.cursor() as cursor:
            cursor.execute("SELECT set_config('app.user_id', '', true)")
            cursor.execute("SELECT set_config('app.is_staff', '0', true)")
        self.assertEqual(ExecutionRecord.objects.filter(task=self.task).count(), 0)
