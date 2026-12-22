from datetime import timedelta
from unittest import skipUnless
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from accounts.models import Profile
from analytics.models import WorkspaceFeatureFlag
from graph.models import Draft, WorkItem, Workspace
from planning.models import StrategicCommitment
from jobs.models import ProposalJob
from jobs.services import process_attach_job

from .decomposition import _attachment_snapshot, apply_decomposition, consecutive_partly
from .models import Decomposition, DecompositionResult, ExecutionRecord, FocusBlock

User = get_user_model()


class TaskDecompositionTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="decompose@example.com", email="decompose@example.com")
        Profile.objects.create(user=self.user, email_verified_at=timezone.now())
        self.client = APIClient()
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(self.user).access_token}")
        self._set_context(self.user.pk)
        self.workspace = Workspace.objects.create(owner=self.user)
        self.initiative = WorkItem.objects.create(
            workspace=self.workspace, title="برنامه‌ریزی انتشار", okr_level=WorkItem.OKR_INITIATIVE,
        )
        self.task = WorkItem.objects.create(
            workspace=self.workspace,
            title="آماده‌سازی انتشار",
            body="بازبینی، آماده‌سازی و انتشار نسخه",
            okr_level=WorkItem.OKR_TASK,
            parent=self.initiative,
            recurrence=WorkItem.RECUR_NONE,
        )
        WorkspaceFeatureFlag.objects.create(workspace=self.workspace, key="task_decomposition", enabled=True)

    @staticmethod
    def _set_context(user_id=None, staff=False):
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("SELECT set_config('app.user_id', %s, false)", [str(user_id or "")])
                cursor.execute("SELECT set_config('app.is_staff', %s, false)", ["1" if staff else "0"])

    def partly(self, key):
        self._set_context(self.user.pk)
        self.task.refresh_from_db()
        return self.client.post("/api/execution/checkins/", {
            "task_id": str(self.task.pk),
            "result": "partly",
            "expected_updated_at": self.task.updated_at.isoformat(),
            "idempotency_key": key,
        }, format="json")

    def reach_threshold(self):
        first = self.partly("partly-1")
        second = self.partly("partly-2")
        self.assertEqual(first.status_code, 201, first.data)
        self.assertEqual(second.status_code, 201, second.data)
        self._set_context(self.user.pk)
        self.assertEqual(consecutive_partly(self.task)[0], 2)

    def propose(self, key="decompose-propose-1"):
        self.task.refresh_from_db()
        response = self.client.post("/api/execution/decompositions/propose/", {
            "task_id": str(self.task.pk),
            "expected_updated_at": self.task.updated_at.isoformat(),
            "idempotency_key": key,
        }, format="json")
        self.assertEqual(response.status_code, 202, response.data)
        self._set_context(self.user.pk)
        queued = ProposalJob.objects.get(pk=response.data["job_id"])
        self.assertEqual(queued.source_revisions, {str(row["id"]): row["updated_at"].isoformat() for row in self.workspace.items.values("id", "updated_at")})
        self.assertEqual(_attachment_snapshot(self.workspace, self.task), queued.input_data["attachment_snapshot"])
        self.task.refresh_from_db()
        self.assertEqual(self.task.updated_at.isoformat(), queued.input_data["expected_updated_at"])
        self.assertEqual(consecutive_partly(self.task)[0], queued.input_data["partly_count"])
        self.assertEqual(str(self.task.parent_id), str(queued.parent_id))
        with patch("execution.decomposition.propose_task_decomposition", return_value={
            "action": "decompose",
            "source_task_id": str(self.task.pk),
            "initiative_id": str(self.initiative.pk),
            "tasks": ["آماده‌سازی نسخه", "بررسی نهایی", "انتشار نسخه"],
            "reasoning": "سه خروجی مستقل",
            "model": "test-model",
            "reasoning_effort": "medium",
            "partly_count": 2,
        }), patch("jobs.services.reserve_ai_attempt", return_value=(True, "")):
            outcome = process_attach_job(response.data["job_id"], str(self.workspace.pk), self.user.pk)
        job = ProposalJob.objects.get(pk=response.data["job_id"])
        self.assertEqual(outcome, "succeeded", f"job outcome={outcome}, error={job.error_code}")
        self._set_context(self.user.pk)
        job.refresh_from_db()
        self.assertEqual(job.status, ProposalJob.STATUS_SUCCEEDED)
        decomposition = Decomposition.objects.get(proposal_draft=job.result_draft)
        return job.result_draft, decomposition

    def apply(self, decomposition, *, key="decompose-apply-1", confirm=False, tasks=None):
        return self.client.post(f"/api/execution/decompositions/{decomposition.pk}/apply/", {
            "tasks": tasks or ["آماده‌سازی نسخه", "بررسی نهایی", "انتشار نسخه"],
            "confirm_source_plan_handling": confirm,
            "idempotency_key": key,
        }, format="json")

    def test_default_threshold_is_two_configurable_and_continue_does_not_block_checkins(self):
        self.assertEqual(self.client.get("/api/execution/decompositions/settings/").data["partly_threshold"], 2)
        self.assertEqual(self.client.put("/api/execution/decompositions/settings/", {"partly_threshold": 3}, format="json").status_code, 200)
        first = self.partly("threshold-1")
        self.assertEqual(first.status_code, 201)
        suggestion = self.client.get(f"/api/execution/decompositions/suggestion/?task_id={self.task.pk}")
        self.assertEqual(suggestion.data["consecutive_partly"], 1)
        self.assertEqual(suggestion.data["threshold"], 3)
        self.assertFalse(suggestion.data["eligible"])
        second = self.partly("threshold-2")
        self.assertEqual(second.status_code, 201)
        self.assertEqual(self.client.post("/api/execution/decompositions/propose/", {
            "task_id": str(self.task.pk), "expected_updated_at": self.task.updated_at.isoformat(), "idempotency_key": "too-early",
        }, format="json").data["code"], "threshold_not_reached")

    def test_continue_as_is_is_bound_to_latest_evidence_and_new_partly_reopens_suggestion(self):
        self.reach_threshold()
        current = self.client.get(f"/api/execution/decompositions/suggestion/?task_id={self.task.pk}").data
        self._set_context(self.user.pk)
        self.task.refresh_from_db()
        continued = self.client.post("/api/execution/decompositions/continue/", {
            "task_id": str(self.task.pk),
            "evidence_id": current["latest_evidence_id"],
            "expected_updated_at": self.task.updated_at.isoformat(),
        }, format="json")
        self.assertEqual(continued.status_code, 200, continued.data)
        dismissed = self.client.get(f"/api/execution/decompositions/suggestion/?task_id={self.task.pk}")
        self.assertTrue(dismissed.data["continued"])
        self.assertEqual(self.partly("partly-after-continue").status_code, 201)
        offered_again = self.client.get(f"/api/execution/decompositions/suggestion/?task_id={self.task.pk}")
        self.assertEqual(offered_again.data["consecutive_partly"], 3)
        self.assertFalse(offered_again.data["continued"])

    def test_streak_tracks_effective_corrections_and_undo(self):
        self.reach_threshold()
        latest = ExecutionRecord.objects.filter(task=self.task, kind=ExecutionRecord.KIND_CHECKIN).order_by("-reported_at").first()
        self.task.refresh_from_db()
        corrected = self.client.post("/api/execution/checkins/", {
            "task_id": str(self.task.pk),
            "result": "did_not_start",
            "expected_updated_at": self.task.updated_at.isoformat(),
            "corrects_id": str(latest.pk),
            "idempotency_key": "correct-last-partly",
        }, format="json")
        self.assertEqual(corrected.status_code, 201, corrected.data)
        count = self.client.get(f"/api/execution/decompositions/suggestion/?task_id={self.task.pk}")
        self.assertEqual(count.data["consecutive_partly"], 0)

        self._set_context(self.user.pk)
        self.task.refresh_from_db()
        undone = self.client.post(f"/api/execution/checkins/{corrected.data['record']['id']}/undo/", {
            "expected_updated_at": self.task.updated_at.isoformat(),
            "idempotency_key": "undo-correction",
        }, format="json")
        self.assertEqual(undone.status_code, 201, undone.data)
        restored = self.client.get(f"/api/execution/decompositions/suggestion/?task_id={self.task.pk}")
        self.assertEqual(restored.data["consecutive_partly"], 2)

    def test_apply_creates_sibling_tasks_and_preserves_source_history_atomically(self):
        self.reach_threshold()
        self.task.recurrence = WorkItem.RECUR_DAILY
        self.task.save(update_fields=["recurrence", "updated_at"])
        commitment = StrategicCommitment.objects.create(
            workspace=self.workspace, task=self.task, date=timezone.localdate(),
            status=StrategicCommitment.STATUS_ACTIVE,
            source=StrategicCommitment.SOURCE_DAILY_RECOMMENDATION,
            planned_at=timezone.now(),
        )
        block = FocusBlock.objects.create(
            workspace=self.workspace, task=self.task,
            scheduled_start=timezone.now() + timedelta(days=1),
            scheduled_end=timezone.now() + timedelta(days=1, hours=1),
            timezone_name="Asia/Tehran",
        )
        draft, decomposition = self.propose()

        unconfirmed = self.apply(decomposition)
        self.assertEqual(unconfirmed.status_code, 400, unconfirmed.data)
        self.assertEqual(unconfirmed.data["code"], "source_plan_confirmation_required")
        self._set_context(self.user.pk)
        self.assertEqual(WorkItem.objects.filter(workspace=self.workspace, title="آماده‌سازی نسخه").count(), 0)
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, WorkItem.STATUS_IN_PROGRESS)

        response = self.apply(decomposition, confirm=True, tasks=["آماده‌سازی نسخه", "بازبینی انتشار"])
        self.assertEqual(response.status_code, 201, response.data)
        replay = self.apply(decomposition, confirm=True, tasks=["آماده‌سازی نسخه", "بازبینی انتشار"])
        self.assertEqual(replay.status_code, 201)
        self.assertEqual(replay.data["task_ids"], response.data["task_ids"])

        self._set_context(self.user.pk)
        self.task.refresh_from_db()
        commitment.refresh_from_db()
        block.refresh_from_db()
        draft.refresh_from_db()
        decomposition.refresh_from_db()
        self.assertEqual(self.task.status, WorkItem.STATUS_DECOMPOSED)
        self.assertEqual(self.task.recurrence, WorkItem.RECUR_DAILY)
        self.assertEqual(commitment.task_id, self.task.pk)
        self.assertEqual(commitment.status, StrategicCommitment.STATUS_CANCELLED)
        self.assertEqual(block.status, FocusBlock.STATUS_CANCELLED)
        self.assertIsNotNone(draft.applied_at)
        self.assertEqual(decomposition.status, Decomposition.STATUS_ACCEPTED)
        self.assertEqual(ExecutionRecord.objects.filter(task=self.task).count(), 2)
        generated = list(WorkItem.objects.filter(pk__in=response.data["task_ids"]).order_by("title"))
        self.assertEqual({row.parent_id for row in generated}, {self.initiative.pk})
        self.assertTrue(all(row.okr_level == WorkItem.OKR_TASK for row in generated))
        self.assertTrue(all(row.recurrence == WorkItem.RECUR_NONE for row in generated))
        self.assertEqual(DecompositionResult.objects.filter(decomposition=decomposition).count(), 2)

    def test_rejection_expiration_and_stale_source_are_safe(self):
        self.reach_threshold()
        draft, rejected = self.propose("proposal-rejected")
        generic_reject = self.client.post(f"/api/drafts/{draft.pk}/reject/", {}, format="json")
        self.assertEqual(generic_reject.status_code, 409, generic_reject.data)
        self.assertEqual(generic_reject.data["code"], "decomposition_reject_required")
        self._set_context(self.user.pk)
        draft.refresh_from_db()
        rejected.refresh_from_db()
        self.assertIsNone(draft.applied_at)
        self.assertEqual(rejected.status, Decomposition.STATUS_PROPOSED)
        response = self.client.post(f"/api/execution/decompositions/{rejected.pk}/reject/", {}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["status"], Decomposition.STATUS_REJECTED)
        self.assertEqual(self.apply(rejected).status_code, 409)

        self._set_context(self.user.pk)
        self.task.refresh_from_db()
        self.task.body = "تغییر هم‌زمان"
        self.task.save(update_fields=["body", "updated_at"])
        # A new proposal snapshots the current source revision, then expiry blocks apply.
        _draft2, expired = self.propose("proposal-expired")
        expired.proposal_draft.expires_at = timezone.now() - timedelta(seconds=1)
        expired.proposal_draft.save(update_fields=["expires_at"])
        self.assertEqual(self.apply(expired).data["code"], "proposal_expired")

        self._set_context(self.user.pk)
        self.task.refresh_from_db()
        _draft3, stale = self.propose("proposal-stale")
        self.task.title = "تغییر پس از پیشنهاد"
        self.task.save(update_fields=["title", "updated_at"])
        response = self.apply(stale)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data["code"], "stale_revision")
        self._set_context(self.user.pk)
        self.assertEqual(WorkItem.objects.filter(workspace=self.workspace, parent=self.initiative).count(), 1)

        self._set_context(self.user.pk)
        self.task.refresh_from_db()
        _draft4, parent_stale = self.propose("proposal-parent-stale")
        self.initiative.status = WorkItem.STATUS_DONE
        self.initiative.save(update_fields=["status", "updated_at"])
        response = self.apply(parent_stale)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data["code"], "initiative_inactive")

    def test_apply_rolls_back_all_generated_items_if_a_late_write_fails(self):
        self.reach_threshold()
        _draft, decomposition = self.propose("proposal-rollback")
        self._set_context(self.user.pk)
        with patch("execution.decomposition.record_product_event", side_effect=RuntimeError("event store unavailable")):
            with self.assertRaises(RuntimeError):
                apply_decomposition(
                    workspace=self.workspace,
                    user=self.user,
                    decomposition_id=decomposition.pk,
                    values={"tasks": ["کار اول", "کار دوم"], "confirm_source_plan_handling": False},
                    key="rollback-apply",
                    request=None,
                )
        self._set_context(self.user.pk)
        self.task.refresh_from_db()
        decomposition.refresh_from_db()
        self.assertEqual(self.task.status, WorkItem.STATUS_IN_PROGRESS)
        self.assertEqual(decomposition.status, Decomposition.STATUS_PROPOSED)
        self.assertEqual(WorkItem.objects.filter(workspace=self.workspace, parent=self.initiative).count(), 1)

    def test_direct_status_patch_and_decomposed_checkin_are_rejected(self):
        self.task.status = WorkItem.STATUS_DECOMPOSED
        self.task.save(update_fields=["status", "updated_at"])
        response = self.client.patch(f"/api/items/{self.task.pk}/", {"status": "in_progress"}, format="json")
        self.assertNotEqual(response.status_code, 200)
        response = self.client.post("/api/execution/checkins/", {
            "task_id": str(self.task.pk), "result": "partly", "expected_updated_at": self.task.updated_at.isoformat(), "idempotency_key": "decomposed-checkin",
        }, format="json")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data["code"], "task_decomposed")

    def test_workspace_feature_is_default_off(self):
        WorkspaceFeatureFlag.objects.filter(workspace=self.workspace).delete()
        response = self.client.get("/api/execution/decompositions/settings/")
        self.assertEqual(response.status_code, 404)

    @skipUnless(connection.vendor == "postgresql", "FORCE RLS needs PostgreSQL")
    def test_decomposition_and_result_rows_obey_force_rls(self):
        self.reach_threshold()
        _draft, decomposition = self.propose("proposal-rls")
        applied = self.apply(decomposition)
        self.assertEqual(applied.status_code, 201, applied.data)
        self._set_context(self.user.pk)
        self.assertGreater(DecompositionResult.objects.filter(decomposition=decomposition).count(), 0)

        self._set_context(staff=True)
        other = User.objects.create_user(username="other-decompose@example.com", email="other-decompose@example.com")
        other_workspace = Workspace.objects.create(owner=other)
        other_initiative = WorkItem.objects.create(
            workspace=other_workspace, title="ابتکار دیگر", okr_level=WorkItem.OKR_INITIATIVE,
        )
        other_task = WorkItem.objects.create(
            workspace=other_workspace, title="کار دیگر", okr_level=WorkItem.OKR_TASK, parent=other_initiative,
        )
        self._set_context(other.pk)
        self.assertFalse(Decomposition.objects.filter(pk=decomposition.pk).exists())
        self.assertFalse(DecompositionResult.objects.filter(decomposition_id=decomposition.pk).exists())
        self.assertEqual(Decomposition.objects.filter(workspace=other_workspace, source_task=other_task).count(), 0)
