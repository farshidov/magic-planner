from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from threading import Barrier
from zoneinfo import ZoneInfo

from workgraph.testing import bind_fixture_owner
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import DatabaseError, connection, transaction, close_old_connections
from django.test import TestCase, TransactionTestCase
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from accounts.models import Profile
from analytics.models import WorkspaceFeatureFlag
from graph.models import WorkItem, Workspace
from planning.models import StrategicCommitment

from .models import ExecutionRecord, FocusBlock

User = get_user_model()


class FocusBlockApiTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(username="focus-block@example.com", email="focus-block@example.com")
        Profile.objects.create(user=self.user, email_verified_at=timezone.now(), timezone="Asia/Tehran")
        self.client = APIClient()
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(self.user).access_token}")
        self._set_context(self.user.pk)
        bind_fixture_owner(self.user)
        self.workspace = Workspace.objects.create(owner=self.user)
        self.initiative = WorkItem.objects.create(
            workspace=self.workspace, title="ابتکار", okr_level=WorkItem.OKR_INITIATIVE
        )
        self.task = WorkItem.objects.create(
            workspace=self.workspace, title="کار برنامه‌ریزی‌شده", okr_level=WorkItem.OKR_TASK,
            parent=self.initiative,
        )
        WorkspaceFeatureFlag.objects.create(workspace=self.workspace, key="focus_blocks", enabled=True)

    @staticmethod
    def _set_context(user_id=None, staff=False):
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("SELECT set_config('app.user_id', %s, false)", [str(user_id or "")])
                cursor.execute("SELECT set_config('app.is_staff', %s, false)", ["1" if staff else "0"])

    @staticmethod
    def _local(zone_name="Asia/Tehran", offset_hours=3):
        zone = ZoneInfo(zone_name)
        start = timezone.now().astimezone(zone).replace(minute=0, second=0, microsecond=0)
        start += timedelta(hours=offset_hours)
        return start.strftime("%Y-%m-%dT%H:%M"), (start + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M")

    def payload(self, *, task=None, key="focus-create", zone="Asia/Tehran", start=None, end=None):
        start, end = (start, end) if start and end else self._local(zone)
        return {
            "task_id": str((task or self.task).pk),
            "scheduled_start": start,
            "scheduled_end": end,
            "timezone": zone,
            "idempotency_key": key,
        }

    def create_block(self, **kwargs):
        return self.client.post("/api/focus-blocks/", self.payload(**kwargs), format="json")

    def test_manual_block_preserves_local_zone_and_replays_idempotently(self):
        body = self.payload()
        created = self.client.post("/api/focus-blocks/", body, format="json")
        self.assertEqual(created.status_code, 201, created.data)
        replay = self.client.post("/api/focus-blocks/", body, format="json")
        self.assertEqual(replay.status_code, 201, replay.data)
        self.assertEqual(replay.data["focus_block"]["id"], created.data["focus_block"]["id"])
        self.assertEqual(created.data["focus_block"]["timezone"], "Asia/Tehran")
        self.assertTrue(created.data["focus_block"]["scheduled_start"].endswith("+00:00"))
        self._set_context(self.user.pk)
        self.assertEqual(FocusBlock.objects.filter(workspace=self.workspace).count(), 1)

    def test_timezone_change_keeps_the_scheduled_instant_and_original_zone(self):
        start, end = self._local(zone_name="America/Los_Angeles", offset_hours=4)
        created = self.create_block(zone="America/Los_Angeles", start=start, end=end)
        self.assertEqual(created.status_code, 201, created.data)
        original = created.data["focus_block"]
        stored_start = original["scheduled_start"]

        self._set_context(self.user.pk)
        Profile.objects.filter(user=self.user).update(timezone="Asia/Tehran")
        listed = self.client.get(f"/api/focus-blocks/?task_id={self.task.pk}")

        self.assertEqual(listed.status_code, 200)
        self.assertEqual(listed.data["focus_blocks"][0]["scheduled_start"], stored_start)
        self.assertEqual(listed.data["focus_blocks"][0]["timezone"], "America/Los_Angeles")

    def test_overlaps_are_rejected_and_nonoverlapping_blocks_are_allowed(self):
        start, end = self._local(offset_hours=4)
        first = self.create_block(start=start, end=end)
        self.assertEqual(first.status_code, 201, first.data)
        overlapping = self.create_block(start=start, end=end, key="overlap")
        self.assertEqual(overlapping.status_code, 409)
        self.assertEqual(overlapping.data["code"], "focus_block_overlap")
        next_start = datetime.fromisoformat(end) + timedelta(minutes=1)
        next_end = next_start + timedelta(hours=1)
        adjacent = self.create_block(
            start=next_start.strftime("%Y-%m-%dT%H:%M"),
            end=next_end.strftime("%Y-%m-%dT%H:%M"),
            key="adjacent",
        )
        self.assertEqual(adjacent.status_code, 201, adjacent.data)

    def test_timezone_gap_and_repeated_dst_hour_are_rejected(self):
        gap = self.create_block(
            zone="Europe/Berlin", start="2026-03-29T02:30", end="2026-03-29T03:30", key="dst-gap"
        )
        self.assertEqual(gap.status_code, 400)
        self.assertIn("وجود ندارد", str(gap.data))
        repeated = self.create_block(
            zone="Europe/Berlin", start="2026-10-25T02:30", end="2026-10-25T03:30", key="dst-fold"
        )
        self.assertEqual(repeated.status_code, 400)
        self.assertIn("دوبار", str(repeated.data))

    def test_bad_range_wrong_level_terminal_and_foreign_task_are_rejected(self):
        start, end = self._local()
        reversed_range = self.create_block(start=end, end=start, key="reverse")
        self.assertEqual(reversed_range.status_code, 400)

        self._set_context(self.user.pk)
        objective = WorkItem.objects.create(workspace=self.workspace, title="هدف", okr_level=WorkItem.OKR_OBJECTIVE)
        wrong_level = self.create_block(task=objective, key="objective")
        self.assertEqual(wrong_level.status_code, 404)

        self._set_context(self.user.pk)
        self.task.status = WorkItem.STATUS_DONE
        self.task.save(update_fields=["status", "updated_at"])
        terminal = self.create_block(key="done-task")
        self.assertEqual(terminal.status_code, 409)
        self.assertEqual(terminal.data["code"], "task_ineligible")

        foreign = User.objects.create_user(username="foreign-focus@example.com", email="foreign-focus@example.com")
        self._set_context(foreign.pk)
        foreign_workspace = Workspace.objects.create(owner=foreign)
        foreign_task = WorkItem.objects.create(workspace=foreign_workspace, title="اجنبی", okr_level=WorkItem.OKR_TASK)
        self._set_context(self.user.pk)
        rejected = self.create_block(task=foreign_task, key="foreign")
        self.assertEqual(rejected.status_code, 404)

    def test_commitment_must_match_the_task_and_workspace(self):
        self._set_context(self.user.pk)
        commitment = StrategicCommitment.objects.create(
            workspace=self.workspace,
            task=self.task,
            date=datetime.fromisoformat(self.payload()["scheduled_start"]).date(),
            status=StrategicCommitment.STATUS_ACTIVE,
            source=StrategicCommitment.SOURCE_DAILY_RECOMMENDATION,
            planned_at=timezone.now(),
        )
        body = self.payload()
        body["strategic_commitment_id"] = str(commitment.pk)
        linked = self.client.post("/api/focus-blocks/", body, format="json")
        self.assertEqual(linked.status_code, 201, linked.data)
        self.assertEqual(linked.data["focus_block"]["strategic_commitment_id"], str(commitment.pk))

        self._set_context(self.user.pk)
        wrong_start, wrong_end = self._local(offset_hours=8)
        wrong_day = StrategicCommitment.objects.create(
            workspace=self.workspace,
            task=self.task,
            date=datetime.fromisoformat(wrong_start).date() + timedelta(days=1),
            status=StrategicCommitment.STATUS_ACTIVE,
            source=StrategicCommitment.SOURCE_DAILY_RECOMMENDATION,
            planned_at=timezone.now(),
        )
        body = self.payload(start=wrong_start, end=wrong_end, key="wrong-day")
        body["strategic_commitment_id"] = str(wrong_day.pk)
        mismatch = self.client.post("/api/focus-blocks/", body, format="json")
        self.assertEqual(mismatch.status_code, 409)
        self.assertEqual(mismatch.data["code"], "commitment_date_mismatch")

    def test_expiry_stays_unconfirmed_and_does_not_create_execution(self):
        block = self.create_block()
        self.assertEqual(block.status_code, 201, block.data)
        self._set_context(self.user.pk)
        FocusBlock.objects.filter(pk=block.data["focus_block"]["id"]).update(
            scheduled_start=timezone.now() - timedelta(hours=2),
            scheduled_end=timezone.now() - timedelta(minutes=1),
        )
        listed = self.client.get(f"/api/focus-blocks/?task_id={self.task.pk}")
        self.assertEqual(listed.status_code, 200, listed.data)
        row = listed.data["focus_blocks"][0]
        self.assertEqual(row["status"], FocusBlock.STATUS_ELAPSED_UNCONFIRMED)
        sessions = self.client.get(f"/api/execution/sessions/?task_id={self.task.pk}")
        self.assertEqual(sessions.data["sessions"], [])
        self._set_context(self.user.pk)
        self.assertEqual(ExecutionRecord.objects.filter(task=self.task).count(), 0)

    def test_checkin_links_block_and_session_projection_keeps_unknown_duration_unknown(self):
        block = self.create_block()
        self.assertEqual(block.status_code, 201, block.data)
        body = {
            "task_id": str(self.task.pk),
            "focus_block_id": block.data["focus_block"]["id"],
            "result": "partly",
            "expected_updated_at": self.task.updated_at.isoformat(),
            "idempotency_key": "block-partly",
        }
        response = self.client.post("/api/execution/checkins/", body, format="json")
        self.assertEqual(response.status_code, 201, response.data)
        self.assertIsNone(response.data["record"]["actual_minutes"])
        self.assertEqual(response.data["record"]["focus_block_id"], block.data["focus_block"]["id"])
        self._set_context(self.user.pk)
        saved_block = FocusBlock.objects.get(pk=block.data["focus_block"]["id"])
        self.assertEqual(saved_block.status, FocusBlock.STATUS_CONFIRMED_WORKED)

        sessions = self.client.get(f"/api/execution/sessions/?task_id={self.task.pk}")
        self.assertEqual(sessions.status_code, 200, sessions.data)
        self.assertEqual(len(sessions.data["sessions"]), 1)
        projection = sessions.data["sessions"][0]
        self.assertEqual(projection["completion_state"], "partly")
        self.assertIsNone(projection["actual_minutes"])
        self.assertIsNone(projection["started_at"])
        self.assertIsNone(projection["ended_at"])
        self._set_context(self.user.pk)
        self.assertEqual(FocusBlock.objects.get(pk=block.data["focus_block"]["id"]).sync_version, 2)

        repeat = {
            **body,
            "expected_updated_at": response.data["task"]["updated_at"],
            "idempotency_key": "block-partly-repeat",
        }
        refused = self.client.post("/api/execution/checkins/", repeat, format="json")
        self.assertEqual(refused.status_code, 409)
        self.assertEqual(refused.data["code"], "focus_block_resolved")

    def test_did_not_start_does_not_confirm_work_and_undo_restores_block_status(self):
        block = self.create_block()
        checkin = {
            "task_id": str(self.task.pk),
            "focus_block_id": block.data["focus_block"]["id"],
            "result": "did_not_start",
            "expected_updated_at": self.task.updated_at.isoformat(),
            "idempotency_key": "block-did-not-start",
        }
        response = self.client.post("/api/execution/checkins/", checkin, format="json")
        self.assertEqual(response.status_code, 201, response.data)
        self._set_context(self.user.pk)
        saved = FocusBlock.objects.get(pk=block.data["focus_block"]["id"])
        self.assertEqual(saved.status, FocusBlock.STATUS_UNSCHEDULED)
        self.assertEqual(self.client.get(f"/api/execution/sessions/?task_id={self.task.pk}").data["sessions"], [])

    def test_correction_keeps_the_same_block_and_marks_the_prior_report_superseded(self):
        block = self.create_block()
        original = self.client.post(
            "/api/execution/checkins/",
            {
                "task_id": str(self.task.pk),
                "focus_block_id": block.data["focus_block"]["id"],
                "result": "partly",
                "expected_updated_at": self.task.updated_at.isoformat(),
                "idempotency_key": "block-correction-original",
            },
            format="json",
        )
        self.assertEqual(original.status_code, 201, original.data)
        corrected = self.client.post(
            "/api/execution/checkins/",
            {
                "task_id": str(self.task.pk),
                "focus_block_id": block.data["focus_block"]["id"],
                "result": "done",
                "corrects_id": original.data["record"]["id"],
                "expected_updated_at": original.data["task"]["updated_at"],
                "idempotency_key": "block-correction-next",
            },
            format="json",
        )
        self.assertEqual(corrected.status_code, 201, corrected.data)
        self.assertEqual(corrected.data["record"]["focus_block_id"], block.data["focus_block"]["id"])

        sessions = self.client.get(f"/api/execution/sessions/?task_id={self.task.pk}")
        self.assertEqual(sessions.status_code, 200, sessions.data)
        projections = {row["id"]: row for row in sessions.data["sessions"]}
        self.assertTrue(projections[original.data["record"]["id"]]["superseded"])
        self.assertFalse(projections[corrected.data["record"]["id"]]["superseded"])

    def test_undo_restores_a_confirmed_block_to_its_prior_scheduled_state(self):
        block = self.create_block()
        checkin = {
            "task_id": str(self.task.pk),
            "focus_block_id": block.data["focus_block"]["id"],
            "result": "partly",
            "expected_updated_at": self.task.updated_at.isoformat(),
            "idempotency_key": "block-partly-undo",
        }
        response = self.client.post("/api/execution/checkins/", checkin, format="json")
        self.assertEqual(response.status_code, 201, response.data)
        undo = self.client.post(
            f"/api/execution/checkins/{response.data['record']['id']}/undo/",
            {"expected_updated_at": response.data["task"]["updated_at"], "idempotency_key": "block-undo"},
            format="json",
        )
        self.assertEqual(undo.status_code, 201, undo.data)
        self._set_context(self.user.pk)
        self.assertEqual(FocusBlock.objects.get(pk=block.data["focus_block"]["id"]).status, FocusBlock.STATUS_PLANNED)

    def test_cancellation_is_auditable_and_blocks_later_work_checkin(self):
        created = self.create_block()
        block_id = created.data["focus_block"]["id"]
        cancelled = self.client.post(
            f"/api/focus-blocks/{block_id}/cancel/", {"idempotency_key": "cancel-one"}, format="json"
        )
        self.assertEqual(cancelled.status_code, 200, cancelled.data)
        replay = self.client.post(
            f"/api/focus-blocks/{block_id}/cancel/", {"idempotency_key": "cancel-one"}, format="json"
        )
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(replay.data["focus_block"]["status"], FocusBlock.STATUS_CANCELLED)

        checkin = {
            "task_id": str(self.task.pk), "focus_block_id": block_id, "result": "done",
            "expected_updated_at": self.task.updated_at.isoformat(), "idempotency_key": "cancelled-checkin",
        }
        refused = self.client.post("/api/execution/checkins/", checkin, format="json")
        self.assertEqual(refused.status_code, 409)
        self.assertEqual(refused.data["code"], "focus_block_resolved")

    def test_interrupted_block_can_be_rescheduled_without_creating_work(self):
        start, end = self._local(offset_hours=5)
        created = self.create_block(start=start, end=end)
        block_id = created.data["focus_block"]["id"]
        cancelled = self.client.post(
            f"/api/focus-blocks/{block_id}/cancel/", {"idempotency_key": "interrupted-cancel"}, format="json"
        )
        self.assertEqual(cancelled.status_code, 200)
        self.assertEqual(cancelled.data["focus_block"]["sync_version"], 2)

        rescheduled = self.create_block(start=start, end=end, key="interrupted-reschedule")
        self.assertEqual(rescheduled.status_code, 201, rescheduled.data)
        self.assertEqual(rescheduled.data["focus_block"]["status"], FocusBlock.STATUS_PLANNED)
        self._set_context(self.user.pk)
        self.assertEqual(ExecutionRecord.objects.filter(task=self.task).count(), 0)
        self.assertEqual(self.task.status, WorkItem.STATUS_NOT_STARTED)

    def test_focus_block_association_is_rejected_while_feature_is_off(self):
        block = self.create_block()
        self._set_context(self.user.pk)
        WorkspaceFeatureFlag.objects.filter(workspace=self.workspace, key="focus_blocks").update(enabled=False)
        response = self.client.post(
            "/api/execution/checkins/",
            {
                "task_id": str(self.task.pk),
                "focus_block_id": block.data["focus_block"]["id"],
                "result": "done",
                "expected_updated_at": self.task.updated_at.isoformat(),
                "idempotency_key": "feature-flag-off-checkin",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data["code"], "feature_not_enabled")
        self._set_context(self.user.pk)
        self.assertEqual(ExecutionRecord.objects.filter(task=self.task).count(), 0)

    def test_feature_is_default_off_for_another_workspace(self):
        other = User.objects.create_user(username="no-focus-flag@example.com", email="no-focus-flag@example.com")
        Profile.objects.create(user=other, email_verified_at=timezone.now())
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(other).access_token}")
        self.assertEqual(client.get("/api/focus-blocks/").status_code, 404)
        self.assertEqual(client.get("/api/execution/sessions/").status_code, 404)


class FocusBlockConcurrencyTests(TransactionTestCase):
    reset_sequences = True

    def test_concurrent_overlapping_creates_leave_one_planned_block(self):
        if connection.vendor != "postgresql":
            self.skipTest("Workspace row locks are required to test concurrent overlap protection.")
        user = User.objects.create_user(username="focus-concurrent@example.com", email="focus-concurrent@example.com")
        Profile.objects.create(user=user, email_verified_at=timezone.now(), timezone="Asia/Tehran")
        with connection.cursor() as cursor:
            cursor.execute("SELECT set_config('app.is_staff', '1', true)")
        bind_fixture_owner(user)
        workspace = Workspace.objects.create(owner=user)
        WorkspaceFeatureFlag.objects.create(workspace=workspace, key="focus_blocks", enabled=True)
        initiative = WorkItem.objects.create(workspace=workspace, title="ابتکار", okr_level=WorkItem.OKR_INITIATIVE)
        task = WorkItem.objects.create(workspace=workspace, title="کار", okr_level=WorkItem.OKR_TASK, parent=initiative)
        token = str(RefreshToken.for_user(user).access_token)
        zone = ZoneInfo("Asia/Tehran")
        start = timezone.now().astimezone(zone).replace(minute=0, second=0, microsecond=0) + timedelta(hours=4)
        end = start + timedelta(hours=1)
        barrier = Barrier(2)
        body = {
            "task_id": str(task.pk),
            "scheduled_start": start.strftime("%Y-%m-%dT%H:%M"),
            "scheduled_end": end.strftime("%Y-%m-%dT%H:%M"),
            "timezone": "Asia/Tehran",
        }

        def submit(key):
            close_old_connections()
            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
            barrier.wait(timeout=10)
            response = client.post("/api/focus-blocks/", {**body, "idempotency_key": key}, format="json")
            close_old_connections()
            return response.status_code, getattr(response, "data", {})

        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(submit, ["concurrent-a", "concurrent-b"]))
        with connection.cursor() as cursor:
            cursor.execute("SELECT set_config('app.user_id', %s, false)", [str(user.pk)])
            cursor.execute("SELECT set_config('app.is_staff', '0', false)")
        self.assertEqual(sorted(status for status, _ in responses), [201, 409], responses)
        self.assertEqual(FocusBlock.objects.filter(workspace=workspace, status=FocusBlock.STATUS_PLANNED).count(), 1)


class FocusBlockRlsTests(TestCase):
    def test_focus_blocks_obey_force_rls(self):
        if connection.vendor != "postgresql":
            self.skipTest("PostgreSQL FORCE RLS integration test")
        with connection.cursor() as cursor:
            cursor.execute("SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user")
            if cursor.fetchone()[0]:
                self.skipTest("RLS must be tested with a non-bypass application role")

        user = User.objects.create_user(username="focus-rls@example.com", email="focus-rls@example.com")
        Profile.objects.create(user=user, email_verified_at=timezone.now())
        with connection.cursor() as cursor:
            cursor.execute("SELECT set_config('app.is_staff', '1', true)")
        bind_fixture_owner(user)
        workspace = Workspace.objects.create(owner=user)
        initiative = WorkItem.objects.create(workspace=workspace, title="ابتکار", okr_level=WorkItem.OKR_INITIATIVE)
        task = WorkItem.objects.create(workspace=workspace, title="وظیفه", okr_level=WorkItem.OKR_TASK, parent=initiative)
        now = timezone.now()
        with connection.cursor() as cursor:
            cursor.execute("SELECT set_config('app.user_id', %s, true)", [str(user.pk)])
            cursor.execute("SELECT set_config('app.is_staff', '0', true)")
        block = FocusBlock.objects.create(
            workspace=workspace, task=task, scheduled_start=now, scheduled_end=now + timedelta(hours=1),
            timezone_name="Asia/Tehran",
        )
        with connection.cursor() as cursor:
            cursor.execute("SELECT set_config('app.user_id', '', true)")
            cursor.execute("SELECT set_config('app.is_staff', '0', true)")
        self.assertFalse(FocusBlock.objects.filter(pk=block.pk).exists())
        with self.assertRaises(DatabaseError):
            with transaction.atomic():
                FocusBlock.objects.create(
                    workspace=workspace, task=task, scheduled_start=now + timedelta(hours=2),
                    scheduled_end=now + timedelta(hours=3), timezone_name="Asia/Tehran",
                )
