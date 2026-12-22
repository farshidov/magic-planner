from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from accounts.models import Profile
from analytics.models import WorkspaceFeatureFlag
from graph.models import WorkItem, Workspace
from planning.models import StrategicCommitment

from .models import ExecutionRecord

User = get_user_model()


class EstimationAndHistoryTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(username="estimate@example.com", email="estimate@example.com")
        Profile.objects.create(user=self.user, email_verified_at=timezone.now())
        self.client = self._client_for(self.user)
        self._set_context(self.user.pk)
        self.workspace = Workspace.objects.create(owner=self.user)
        self.initiative = WorkItem.objects.create(
            workspace=self.workspace, title="ابتکار", okr_level=WorkItem.OKR_INITIATIVE
        )
        self.task = self.make_task("وظیفه")

    @staticmethod
    def _client_for(user):
        client = APIClient()
        token = str(RefreshToken.for_user(user).access_token)
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
        return client

    @staticmethod
    def _set_context(user_id=None, staff=False, local=False):
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("SELECT set_config('app.user_id', %s, %s)", [str(user_id or ""), local])
                cursor.execute("SELECT set_config('app.is_staff', %s, %s)", ["1" if staff else "0", local])

    def make_task(self, title, estimate=None):
        self._set_context(self.user.pk)
        return WorkItem.objects.create(
            workspace=self.workspace,
            parent=self.initiative,
            title=title,
            okr_level=WorkItem.OKR_TASK,
            estimated_minutes=estimate,
        )

    def submit(self, task, result, key, **extra):
        self._set_context(self.user.pk)
        task.refresh_from_db()
        return self.client.post("/api/execution/checkins/", {
            "task_id": str(task.pk),
            "result": result,
            "expected_updated_at": task.updated_at.isoformat(),
            "idempotency_key": key,
            **extra,
        }, format="json")

    def enable_calibration(self):
        self._set_context(self.user.pk)
        WorkspaceFeatureFlag.objects.create(
            workspace=self.workspace, key="execution_calibration", enabled=True
        )

    def calibration(self, task=None, client=None):
        task_id = task.pk if hasattr(task, "pk") else task or self.task.pk
        return (client or self.client).get(
            f"/api/execution/calibration/?task_id={task_id}"
        )

    def test_task_estimates_are_bounded_task_only_and_version_checked(self):
        response = self.client.patch(
            f"/api/items/{self.task.pk}/",
            {"estimated_minutes": 45, "updated_at": self.task.updated_at.isoformat()},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["estimated_minutes"], 45)

        stale = self.client.patch(
            f"/api/items/{self.task.pk}/",
            {"estimated_minutes": 60, "updated_at": "2020-01-01T00:00:00Z"},
            format="json",
        )
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(stale.data["code"], "stale_revision")

        zero = self.client.patch(f"/api/items/{self.task.pk}/", {"estimated_minutes": 0}, format="json")
        self.assertEqual(zero.status_code, 400)
        too_large = self.client.patch(f"/api/items/{self.task.pk}/", {"estimated_minutes": 1441}, format="json")
        self.assertEqual(too_large.status_code, 400)
        self._set_context(self.user.pk)
        unsupported_source = self.submit(
            self.task, ExecutionRecord.RESULT_DONE, "unsupported-duration-source",
            actual_minutes=25, duration_source=ExecutionRecord.DURATION_TIMER,
        )
        self.assertEqual(unsupported_source.status_code, 400)
        self._set_context(self.user.pk)
        objective = WorkItem.objects.create(workspace=self.workspace, title="هدف", okr_level="objective")
        non_task = self.client.patch(f"/api/items/{objective.pk}/", {"estimated_minutes": 30}, format="json")
        self.assertEqual(non_task.status_code, 400)

    def test_calibration_is_default_off_and_scoped_to_the_requesting_workspace(self):
        self.assertEqual(self.calibration().status_code, 404)
        self.enable_calibration()
        other = User.objects.create_user(username="other-estimate@example.com", email="other-estimate@example.com")
        Profile.objects.create(user=other, email_verified_at=timezone.now())
        self._set_context(other.pk)
        other_workspace = Workspace.objects.create(owner=other)
        foreign_task = WorkItem.objects.create(
            workspace=other_workspace, title="وظیفهٔ خصوصی", okr_level=WorkItem.OKR_TASK, estimated_minutes=20
        )
        WorkspaceFeatureFlag.objects.create(workspace=other_workspace, key="execution_calibration", enabled=True)
        self._set_context(self.user.pk)
        self.assertEqual(self.calibration(foreign_task).status_code, 404)

    def test_calibration_uses_effective_done_user_reports_median_and_caps_extremes(self):
        self.enable_calibration()
        tasks = [self.make_task(f"کار {index}", 10) for index in range(4)]
        for index, task in enumerate(tasks):
            response = self.submit(task, ExecutionRecord.RESULT_DONE, f"calibration-{index}", actual_minutes=20)
            self.assertEqual(response.status_code, 201, response.data)
            self.assertEqual(response.data["record"]["estimated_minutes_snapshot"], task.estimated_minutes)

        self._set_context(self.user.pk)
        target = tasks[0]
        target.refresh_from_db()
        small = self.calibration(target)
        self.assertEqual(small.data["sample_size"], 4)
        self.assertFalse(small.data["sufficient_history"])
        self.assertIsNone(small.data["suggested_minutes"])

        outlier = self.make_task("کار دورافتاده", 1)
        response = self.submit(outlier, ExecutionRecord.RESULT_DONE, "calibration-outlier", actual_minutes=1440)
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data["record"]["estimated_minutes_snapshot"], 1)
        # The current estimate remains its original user-entered value until the user applies a suggestion.
        self._set_context(self.user.pk)
        target.refresh_from_db()
        before = self.calibration(target)
        self.assertEqual(before.data["sample_size"], 5)
        self.assertTrue(before.data["sufficient_history"])
        self.assertEqual(before.data["median_actual_to_estimate_ratio"], 2.0)
        self.assertEqual(before.data["suggested_minutes"], 20)
        self._set_context(self.user.pk)
        target.refresh_from_db()
        target.estimated_minutes = 1440
        target.save(update_fields=["estimated_minutes", "updated_at"])
        after = self.calibration(target)
        self.assertEqual(after.data["suggested_minutes"], 1440)

    def test_missing_partly_and_superseded_evidence_do_not_inflate_calibration(self):
        self.enable_calibration()
        self.task.estimated_minutes = 20
        self.task.save(update_fields=["estimated_minutes", "updated_at"])
        no_duration = self.submit(self.task, ExecutionRecord.RESULT_DONE, "done-no-duration")
        self.assertEqual(no_duration.status_code, 201, no_duration.data)
        partly_task = self.make_task("بخشی", 30)
        partly = self.submit(partly_task, ExecutionRecord.RESULT_PARTLY, "partly-with-duration", actual_minutes=25)
        self.assertEqual(partly.status_code, 201, partly.data)
        empty = self.calibration()
        self.assertEqual(empty.data["sample_size"], 0)
        self.assertFalse(empty.data["sufficient_history"])
        self.assertIsNone(empty.data["suggested_minutes"])

        undo_task = self.make_task("گزارش لغوشدنی", 30)
        undo_done = self.submit(undo_task, ExecutionRecord.RESULT_DONE, "undo-sample", actual_minutes=45)
        self.assertEqual(undo_done.status_code, 201, undo_done.data)
        self.assertEqual(self.calibration().data["sample_size"], 1)
        undone = self.client.post(
            f"/api/execution/checkins/{undo_done.data['record']['id']}/undo/",
            {"expected_updated_at": undo_done.data["task"]["updated_at"], "idempotency_key": "undo-sample-once"},
            format="json",
        )
        self.assertEqual(undone.status_code, 201, undone.data)
        self.assertEqual(self.calibration().data["sample_size"], 0)

        done_task = self.make_task("قابل اصلاح", 20)
        done = self.submit(done_task, ExecutionRecord.RESULT_DONE, "correctable", actual_minutes=40)
        self.assertEqual(done.status_code, 201, done.data)
        self._set_context(self.user.pk)
        done_task.refresh_from_db()
        done_task.estimated_minutes = 90
        done_task.save(update_fields=["estimated_minutes", "updated_at"])
        correction = self.submit(
            done_task, ExecutionRecord.RESULT_DONE, "correctable-v2", actual_minutes=30,
            corrects_id=done.data["record"]["id"],
        )
        self.assertEqual(correction.status_code, 201, correction.data)
        self.assertEqual(correction.data["record"]["estimated_minutes_snapshot"], 20)
        revised = self.calibration(done_task)
        self.assertEqual(revised.data["sample_size"], 1)
        self.assertEqual(revised.data["median_actual_to_estimate_ratio"], 1.5)

        undo = self.client.post(
            f"/api/execution/checkins/{correction.data['record']['id']}/undo/",
            {"expected_updated_at": correction.data["task"]["updated_at"], "idempotency_key": "undo-correction"},
            format="json",
        )
        self.assertEqual(undo.status_code, 201, undo.data)
        restored = self.calibration(done_task)
        self.assertEqual(restored.data["sample_size"], 1)
        self.assertEqual(restored.data["median_actual_to_estimate_ratio"], 2.0)
        history_after_undo = self.client.get("/api/execution/checkins/", {"task_id": str(done_task.pk)})
        self.assertIsNone(history_after_undo.data["latest_checkin"])

    def test_history_filters_page_and_scope_commitments(self):
        commitment = StrategicCommitment.objects.create(
            workspace=self.workspace,
            task=self.task,
            date=timezone.localdate(),
            status=StrategicCommitment.STATUS_ACTIVE,
            source=StrategicCommitment.SOURCE_DAILY_RECOMMENDATION,
            planned_at=timezone.now(),
        )
        done = self.submit(self.task, ExecutionRecord.RESULT_DONE, "history-done", actual_minutes=30, friction="وابستگی",)
        self.assertEqual(done.status_code, 201, done.data)
        partly_task = self.make_task("گزارش بخشی")
        partly = self.submit(partly_task, ExecutionRecord.RESULT_PARTLY, "history-partly")
        self.assertEqual(partly.status_code, 201, partly.data)
        later = self.submit(self.task, ExecutionRecord.RESULT_DID_NOT_START, "history-later")
        self.assertEqual(later.status_code, 201, later.data)

        filtered = self.client.get(
            "/api/execution/checkins/",
            {"task_id": str(self.task.pk), "result": "done", "duration_source": "user_reported", "has_friction": "yes", "commitment_id": str(commitment.pk)},
        )
        self.assertEqual(filtered.status_code, 200)
        self.assertEqual(filtered.data["total"], 1)
        self.assertEqual(filtered.data["records"][0]["estimated_minutes_snapshot"], None)
        self.assertEqual(filtered.data["latest_checkin"]["id"], later.data["record"]["id"])
        self.assertEqual(filtered.data["commitment_options"][0]["id"], str(commitment.pk))

        page_one = self.client.get("/api/execution/checkins/", {"task_id": str(self.task.pk), "limit": 1})
        self.assertTrue(page_one.data["more"])
        page_two = self.client.get("/api/execution/checkins/", {"task_id": str(self.task.pk), "limit": 1, "offset": 1})
        self.assertEqual(page_two.data["offset"], 1)
        self.assertEqual(len(page_two.data["records"]), 1)
        absent_commitment = self.client.get("/api/execution/checkins/", {"task_id": str(self.task.pk), "commitment_id": "none"})
        self.assertEqual(absent_commitment.data["total"], 1)
        self.assertEqual(absent_commitment.data["records"][0]["id"], later.data["record"]["id"])
        bad_filter = self.client.get("/api/execution/checkins/", {"task_id": str(self.task.pk), "result": "maybe"})
        self.assertEqual(bad_filter.status_code, 400)

    def test_history_and_calibration_do_not_expose_another_users_records(self):
        self.enable_calibration()
        other = User.objects.create_user(username="history-other@example.com", email="history-other@example.com")
        Profile.objects.create(user=other, email_verified_at=timezone.now())
        self._set_context(other.pk)
        other_workspace = Workspace.objects.create(owner=other)
        foreign_task = WorkItem.objects.create(workspace=other_workspace, title="دادهٔ خصوصی", okr_level="task", estimated_minutes=30)
        self._set_context(self.user.pk)

        history = self.client.get("/api/execution/checkins/", {"task_id": str(foreign_task.pk)})
        self.assertEqual(history.status_code, 200)
        self.assertEqual(history.data["records"], [])
        self.assertEqual(history.data["commitment_options"], [])
        self.assertIsNone(history.data["latest_checkin"])
        self.assertEqual(self.calibration(foreign_task).status_code, 404)
