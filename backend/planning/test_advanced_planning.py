from datetime import timedelta
from unittest import skipIf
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
from planning.models import (
    ExperimentAction,
    StrategicCommitment,
    StrategyExperiment,
    StrategyExperimentEvaluation,
)

User = get_user_model()


class AdvancedPlanningTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="advanced@example.test", email="advanced@example.test")
        Profile.objects.create(user=self.user, email_verified_at=timezone.now())
        self.client = APIClient()
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(self.user).access_token}")
        self.set_context(self.user.pk)
        self.workspace = Workspace.objects.create(owner=self.user)
        WorkspaceFeatureFlag.objects.create(workspace=self.workspace, key="weekly_planning", enabled=True)
        WorkspaceFeatureFlag.objects.create(workspace=self.workspace, key="strategy_experiments", enabled=True)
        self.objective = WorkItem.objects.create(
            workspace=self.workspace, title="بهبود فروش", okr_level=WorkItem.OKR_OBJECTIVE
        )
        self.kr = WorkItem.objects.create(
            workspace=self.workspace, title="افزایش نرخ تبدیل", okr_level=WorkItem.OKR_KEY_RESULT,
            parent=self.objective, metric_current=10, metric_target=20,
        )
        self.initiative = WorkItem.objects.create(
            workspace=self.workspace, title="آزمایش پیشنهاد فروش", okr_level=WorkItem.OKR_INITIATIVE,
            parent=self.kr,
        )
        self.task_a = WorkItem.objects.create(
            workspace=self.workspace, title="تعریف پیشنهاد آزمایشی", okr_level=WorkItem.OKR_TASK,
            parent=self.initiative,
        )
        self.task_b = WorkItem.objects.create(
            workspace=self.workspace, title="ارسال پیشنهاد به مشتریان", okr_level=WorkItem.OKR_TASK,
            parent=self.initiative,
        )
        self.task_c = WorkItem.objects.create(
            workspace=self.workspace, title="اندازه‌گیری پاسخ مشتریان", okr_level=WorkItem.OKR_TASK,
            parent=self.initiative,
        )

    @staticmethod
    def set_context(user_id=None, staff=False):
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("SELECT set_config('app.user_id', %s, false)", [str(user_id or "")])
                cursor.execute("SELECT set_config('app.is_staff', %s, false)", ["1" if staff else "0"])

    def _review_start(self):
        today = timezone.localdate()
        return today - timedelta(days=(today.weekday() - 5) % 7) - timedelta(days=7)

    def _experiment_draft_body(self, *, key="create-experiment-1", action_ids=None):
        action_ids = action_ids or [self.task_a.pk, self.task_b.pk]
        return {
            "key_result_id": str(self.kr.pk),
            "title": "آزمایش پیشنهاد شخصی",
            "hypothesis": "ارسال پیشنهاد شخصی نرخ تبدیل را افزایش می‌دهد.",
            "success_signal_text": "دست‌کم دو نفر به جلسهٔ بعدی برسند.",
            "review_at": (timezone.now() + timedelta(days=2)).isoformat(),
            "actions": [
                {"work_item_id": str(action_ids[0]), "role": "action"},
                {"work_item_id": str(action_ids[1]), "role": "measurement"},
            ],
            "idempotency_key": key,
        }

    def _create_experiment_draft(self, *, key="create-experiment-1"):
        response = self.client.post(
            "/api/planning/experiments/drafts/", self._experiment_draft_body(key=key), format="json"
        )
        self.assertEqual(response.status_code, 201, response.data)
        return response.data

    def _apply_draft(self, receipt, key="experiment-apply-1", accepted=None):
        return self.client.post(
            f"/api/drafts/{receipt['draft_id']}/apply/",
            {"accepted": accepted or receipt["proposal"], "idempotency_key": key},
            format="json",
        )

    def test_experiment_draft_reuses_existing_tasks_and_requires_confirmed_apply(self):
        receipt = self._create_experiment_draft()
        self.assertEqual(receipt["kind"], Draft.KIND_EXPERIMENT)
        self.assertTrue(receipt["needs_confirm"])
        self.set_context(self.user.pk)
        self.assertFalse(StrategyExperiment.objects.exists())
        before_items = WorkItem.objects.filter(workspace=self.workspace).count()
        applied = self._apply_draft(receipt)
        self.assertEqual(applied.status_code, 201, applied.data)
        self.set_context(self.user.pk)
        experiment = StrategyExperiment.objects.get(workspace=self.workspace)
        self.assertEqual(experiment.lifecycle, StrategyExperiment.LIFECYCLE_DRAFT)
        self.assertEqual(experiment.evaluation, StrategyExperiment.EVALUATION_NOT_EVALUATED)
        self.assertEqual(experiment.actions.count(), 2)
        self.assertEqual(WorkItem.objects.filter(workspace=self.workspace).count(), before_items)
        replay = self._apply_draft(receipt)
        self.assertEqual(replay.status_code, 201)
        self.assertEqual(replay.data["experiment"]["id"], applied.data["experiment"]["id"])
        self.set_context(self.user.pk)
        self.assertEqual(StrategyExperiment.objects.filter(workspace=self.workspace).count(), 1)

    def test_experiment_draft_rejects_foreign_tasks_wrong_result_and_invalid_action_count(self):
        foreign_user = User.objects.create_user(username="foreign@example.test", email="foreign@example.test")
        Profile.objects.create(user=foreign_user, email_verified_at=timezone.now())
        self.set_context(foreign_user.pk)
        foreign_workspace = Workspace.objects.create(owner=foreign_user)
        foreign_task = WorkItem.objects.create(
            workspace=foreign_workspace, title="کار محرمانه", okr_level=WorkItem.OKR_TASK
        )
        self.set_context(self.user.pk)
        body = self._experiment_draft_body(action_ids=[self.task_a.pk, foreign_task.pk])
        response = self.client.post("/api/planning/experiments/drafts/", body, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data["code"], "task_unavailable")
        body = self._experiment_draft_body(action_ids=[self.task_a.pk, self.task_b.pk])
        body["key_result_id"] = str(uuid_for_nonexistent())
        body["idempotency_key"] = "bad-key-result"
        response = self.client.post("/api/planning/experiments/drafts/", body, format="json")
        self.assertEqual(response.status_code, 400)
        body = self._experiment_draft_body()
        body["actions"] = body["actions"][:1]
        body["idempotency_key"] = "one-action-only"
        response = self.client.post("/api/planning/experiments/drafts/", body, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertFalse(StrategyExperiment.objects.exists())

    def test_stale_experiment_draft_and_rejected_draft_never_create_an_experiment(self):
        stale_receipt = self._create_experiment_draft(key="stale-experiment")
        self.set_context(self.user.pk)
        self.task_a.title = "کار پس از پیشنهاد ویرایش شد"
        self.task_a.save(update_fields=["title", "updated_at"])
        stale = self._apply_draft(stale_receipt, key="stale-apply")
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(stale.data["code"], "stale_revision")

        rejected_receipt = self._create_experiment_draft(key="rejected-experiment")
        rejected = self.client.post(f"/api/drafts/{rejected_receipt['draft_id']}/reject/", {}, format="json")
        self.assertEqual(rejected.status_code, 200)
        apply_rejected = self._apply_draft(rejected_receipt, key="apply-rejected")
        self.assertEqual(apply_rejected.status_code, 409)
        self.set_context(self.user.pk)
        self.assertFalse(StrategyExperiment.objects.exists())

    def test_lifecycle_evaluation_and_evidence_history_are_independent_and_append_only(self):
        receipt = self._create_experiment_draft()
        applied = self._apply_draft(receipt)
        experiment_data = applied.data["experiment"]
        experiment_id = experiment_data["id"]
        active = self.client.post(
            f"/api/planning/experiments/{experiment_id}/lifecycle/",
            {
                "lifecycle": "active",
                "expected_updated_at": experiment_data["updated_at"],
                "idempotency_key": "activate-experiment",
            },
            format="json",
        )
        self.assertEqual(active.status_code, 200, active.data)
        self.assertEqual(active.data["experiment"]["lifecycle"], "active")
        self.assertEqual(active.data["experiment"]["evaluation"], "not_evaluated")
        too_early = self.client.post(
            f"/api/planning/experiments/{experiment_id}/evaluation/",
            {
                "evaluation": "supported",
                "evidence_summary": "The signal increased after we completed the actions.",
                "expected_updated_at": active.data["experiment"]["updated_at"],
                "idempotency_key": "early-evaluation",
            },
            format="json",
        )
        self.assertEqual(too_early.status_code, 409)
        self.assertEqual(too_early.data["code"], "experiment_review_not_due")

        self.set_context(self.user.pk)
        self.kr.metric_current = 13
        self.kr.save(update_fields=["metric_current", "metric_current_changed_at", "updated_at"])
        evaluation_time = timezone.now() + timedelta(days=3)
        with patch("planning.advanced_services.timezone.now", return_value=evaluation_time):
            evaluated = self.client.post(
                f"/api/planning/experiments/{experiment_id}/evaluation/",
                {
                    "evaluation": "supported",
                    "evidence_summary": "سه نفر به جلسهٔ بعدی رسیدند؛ این با نشانهٔ تعیین‌شده سازگار است.",
                    "expected_updated_at": active.data["experiment"]["updated_at"],
                    "idempotency_key": "evaluation-one",
                },
                format="json",
            )
        self.assertEqual(evaluated.status_code, 200, evaluated.data)
        data = evaluated.data["experiment"]
        self.assertEqual(data["lifecycle"], "active")
        self.assertEqual(data["evaluation"], "supported")
        self.assertEqual(len(data["evaluation_history"]), 1)
        evidence = data["evaluation_history"][0]["evidence_snapshot"]
        self.assertEqual(evidence["key_result_current_at_start"], 10.0)
        self.assertEqual(evidence["key_result_change_since_start"], 3.0)
        self.assertIn("do not establish", evidence["note"])

        with patch("planning.advanced_services.timezone.now", return_value=evaluation_time + timedelta(days=1)):
            evaluated_again = self.client.post(
                f"/api/planning/experiments/{experiment_id}/evaluation/",
                {
                    "evaluation": "inconclusive",
                    "evidence_summary": "تعداد پاسخ‌ها برای قضاوت دربارهٔ تغییر نرخ کافی نیست.",
                    "expected_updated_at": data["updated_at"],
                    "idempotency_key": "evaluation-two",
                },
                format="json",
            )
        self.assertEqual(evaluated_again.status_code, 200, evaluated_again.data)
        self.assertEqual(evaluated_again.data["experiment"]["lifecycle"], "active")
        self.assertEqual(evaluated_again.data["experiment"]["evaluation"], "inconclusive")
        self.assertEqual([row["sequence"] for row in evaluated_again.data["experiment"]["evaluation_history"]], [2, 1])

        ended = self.client.post(
            f"/api/planning/experiments/{experiment_id}/lifecycle/",
            {
                "lifecycle": "completed",
                "expected_updated_at": evaluated_again.data["experiment"]["updated_at"],
                "idempotency_key": "complete-experiment",
            },
            format="json",
        )
        self.assertEqual(ended.status_code, 200)
        self.assertEqual(ended.data["experiment"]["lifecycle"], "completed")
        self.assertEqual(ended.data["experiment"]["evaluation"], "inconclusive")

    def test_experiment_edits_are_drafted_confirmed_idempotent_and_archiving_preserves_history(self):
        created_receipt = self._create_experiment_draft()
        created = self._apply_draft(created_receipt).data["experiment"]
        self.assertEqual(created["title"], "آزمایش پیشنهاد شخصی")
        update_body = {
            "title": "آزمایش بازنویسی‌شده",
            "hypothesis": "تغییر متن پیشنهاد، پاسخ‌های واجد شرایط را بیشتر می‌کند.",
            "success_signal_text": "دو مشتری برای گفتگوی بعدی زمان انتخاب می‌کنند.",
            "review_at": (timezone.now() + timedelta(days=4)).isoformat(),
            "actions": [
                {"work_item_id": str(self.task_b.pk), "role": "action"},
                {"work_item_id": str(self.task_c.pk), "role": "measurement"},
            ],
            "expected_updated_at": created["updated_at"],
            "idempotency_key": "edit-experiment-draft",
        }
        update_receipt = self.client.post(
            f"/api/planning/experiments/{created['id']}/draft/", update_body, format="json"
        )
        self.assertEqual(update_receipt.status_code, 201, update_receipt.data)
        self.set_context(self.user.pk)
        experiment = StrategyExperiment.objects.get(pk=created["id"])
        self.assertEqual(experiment.title, "آزمایش پیشنهاد شخصی")

        edited = self.client.post(
            f"/api/drafts/{update_receipt.data['draft_id']}/apply/",
            {"accepted": update_receipt.data["proposal"], "idempotency_key": "apply-edit-experiment"},
            format="json",
        )
        self.assertEqual(edited.status_code, 200, edited.data)
        self.assertEqual(edited.data["experiment"]["title"], "آزمایش بازنویسی‌شده")
        self.assertEqual(
            [row["work_item"]["id"] for row in edited.data["experiment"]["actions"]],
            [str(self.task_b.pk), str(self.task_c.pk)],
        )
        replay = self.client.post(
            f"/api/drafts/{update_receipt.data['draft_id']}/apply/",
            {"accepted": update_receipt.data["proposal"], "idempotency_key": "apply-edit-experiment"},
            format="json",
        )
        self.assertEqual(replay.data, edited.data)

        abandoned = self.client.post(
            f"/api/planning/experiments/{created['id']}/lifecycle/",
            {
                "lifecycle": "abandoned",
                "expected_updated_at": edited.data["experiment"]["updated_at"],
                "idempotency_key": "archive-experiment",
            },
            format="json",
        )
        self.assertEqual(abandoned.status_code, 200, abandoned.data)
        self.assertEqual(abandoned.data["experiment"]["lifecycle"], "abandoned")
        self.set_context(self.user.pk)
        self.assertEqual(StrategyExperiment.objects.filter(pk=created["id"]).count(), 1)
        self.assertEqual(ExperimentAction.objects.filter(experiment_id=created["id"]).count(), 2)

    def test_evaluation_requires_concrete_user_evidence_and_stale_lifecycle_is_rejected(self):
        receipt = self._create_experiment_draft()
        created = self._apply_draft(receipt).data["experiment"]
        active = self.client.post(
            f"/api/planning/experiments/{created['id']}/lifecycle/",
            {"lifecycle": "active", "expected_updated_at": created["updated_at"], "idempotency_key": "activate"},
            format="json",
        ).data["experiment"]
        invalid = self.client.post(
            f"/api/planning/experiments/{created['id']}/evaluation/",
            {"evaluation": "supported", "evidence_summary": "looks good", "expected_updated_at": active["updated_at"], "idempotency_key": "no-evidence"},
            format="json",
        )
        self.assertEqual(invalid.status_code, 400)
        stale = self.client.post(
            f"/api/planning/experiments/{created['id']}/lifecycle/",
            {"lifecycle": "abandoned", "expected_updated_at": created["updated_at"], "idempotency_key": "stale-transition"},
            format="json",
        )
        self.assertEqual(stale.status_code, 409)
        self.set_context(self.user.pk)
        self.assertFalse(StrategyExperimentEvaluation.objects.exists())

    def test_weekly_adjustments_are_individually_rejectable_and_write_only_through_draft(self):
        # Keep the two selected days safely inside a future week even when the
        # suite runs on the last day of the current Saturday-Friday window.
        week_start = self._review_start() + timedelta(days=7)
        day_one = week_start + timedelta(days=7)
        day_two = day_one + timedelta(days=1)
        direct = self.client.post(
            "/api/planning/weekly-review/",
            {
                "week_start": week_start.isoformat(),
                "status": "completed",
                "selections": [{"date": day_one.isoformat(), "task_id": str(self.task_a.pk), "expected_commitment_id": None}],
                "idempotency_key": "direct-week-change",
            },
            format="json",
        )
        self.assertEqual(direct.status_code, 409)
        self.assertEqual(direct.data["code"], "weekly_adjustment_draft_required")
        self.set_context(self.user.pk)
        self.assertFalse(StrategicCommitment.objects.filter(workspace=self.workspace).exists())

        review = self.client.post(
            "/api/planning/weekly-review/",
            {"week_start": week_start.isoformat(), "status": "completed", "idempotency_key": "review-only"},
            format="json",
        )
        self.assertEqual(review.status_code, 200)
        draft = self.client.post(
            "/api/planning/weekly-adjustments/drafts/",
            {
                "week_start": week_start.isoformat(),
                "adjustments": [
                    {"date": day_one.isoformat(), "task_id": str(self.task_a.pk), "expected_commitment_id": None},
                    {"date": day_two.isoformat(), "task_id": str(self.task_b.pk), "expected_commitment_id": None},
                ],
                "idempotency_key": "weekly-draft",
            },
            format="json",
        )
        self.assertEqual(draft.status_code, 201, draft.data)
        self.set_context(self.user.pk)
        self.assertFalse(StrategicCommitment.objects.filter(workspace=self.workspace).exists())
        selected = draft.data["proposal"]
        selected["adjustments"] = selected["adjustments"][:1]
        applied = self.client.post(
            f"/api/drafts/{draft.data['draft_id']}/apply/",
            {"accepted": selected, "idempotency_key": "weekly-apply-one-day"},
            format="json",
        )
        self.assertEqual(applied.status_code, 200, applied.data)
        self.assertEqual(len(applied.data["adjustments"]), 1)
        replay = self.client.post(
            f"/api/drafts/{draft.data['draft_id']}/apply/",
            {"accepted": selected, "idempotency_key": "weekly-apply-one-day"},
            format="json",
        )
        self.assertEqual(replay.data, applied.data)
        self.set_context(self.user.pk)
        self.assertTrue(StrategicCommitment.objects.filter(
            workspace=self.workspace, date=day_one, task=self.task_a, status=StrategicCommitment.STATUS_PLANNED
        ).exists())
        self.assertFalse(StrategicCommitment.objects.filter(workspace=self.workspace, date=day_two).exists())

    def test_weekly_adjustment_stale_revision_rolls_back_every_change(self):
        # Keep both fixture dates in the service's next-week window on every
        # weekday, including Friday when the current window has one day left.
        week_start = self._review_start() + timedelta(days=7)
        day_one = week_start + timedelta(days=7)
        day_two = day_one + timedelta(days=1)
        draft = self.client.post(
            "/api/planning/weekly-adjustments/drafts/",
            {
                "week_start": week_start.isoformat(),
                "adjustments": [
                    {"date": day_one.isoformat(), "task_id": str(self.task_a.pk), "expected_commitment_id": None},
                    {"date": day_two.isoformat(), "task_id": str(self.task_b.pk), "expected_commitment_id": None},
                ],
                "idempotency_key": "weekly-stale-draft",
            },
            format="json",
        )
        self.assertEqual(draft.status_code, 201, draft.data)
        self.set_context(self.user.pk)
        self.task_a.title = "عنوان تغییر کرد"
        self.task_a.save(update_fields=["title", "updated_at"])
        applied = self.client.post(
            f"/api/drafts/{draft.data['draft_id']}/apply/",
            {"accepted": draft.data["proposal"], "idempotency_key": "weekly-stale-apply"},
            format="json",
        )
        self.assertEqual(applied.status_code, 409)
        self.assertEqual(applied.data["code"], "stale_revision")
        self.set_context(self.user.pk)
        self.assertFalse(StrategicCommitment.objects.filter(workspace=self.workspace).exists())

    def test_second_commitment_conflict_rolls_back_first_adjustment_and_receipt(self):
        from graph.models import IdempotencyRecord

        week_start = self._review_start() + timedelta(days=7)
        day_one = week_start + timedelta(days=7)
        day_two = day_one + timedelta(days=1)
        receipt = self.client.post("/api/planning/weekly-adjustments/drafts/", {
            "week_start": week_start.isoformat(),
            "adjustments": [
                {"date": day_one.isoformat(), "task_id": str(self.task_a.pk)},
                {"date": day_two.isoformat(), "task_id": str(self.task_b.pk)},
            ],
            "idempotency_key": "weekly-conflict-draft",
        }, format="json")
        self.assertEqual(receipt.status_code, 201, receipt.data)
        self.set_context(self.user.pk)
        StrategicCommitment.objects.create(
            workspace=self.workspace, task=self.task_c, date=day_two,
            source=StrategicCommitment.SOURCE_WEEKLY_PLAN, planned_at=timezone.now(),
        )
        applied = self._apply_draft(receipt.data, key="weekly-conflict-apply")
        self.assertEqual(applied.status_code, 409, applied.data)
        self.set_context(self.user.pk)
        self.assertFalse(StrategicCommitment.objects.filter(workspace=self.workspace, date=day_one).exists())
        self.assertIsNone(Draft.objects.get(pk=receipt.data["draft_id"]).applied_at)
        self.assertFalse(IdempotencyRecord.objects.filter(workspace=self.workspace, key="weekly-conflict-apply").exists())

    def test_weekly_adjustment_fails_closed_if_a_parent_changes_after_preview(self):
        week_start = self._review_start()
        day = max(timezone.localdate(), week_start + timedelta(days=7))
        draft = self.client.post(
            "/api/planning/weekly-adjustments/drafts/",
            {
                "week_start": week_start.isoformat(),
                "adjustments": [{"date": day.isoformat(), "task_id": str(self.task_a.pk), "expected_commitment_id": None}],
                "idempotency_key": "parent-change-weekly-draft",
            },
            format="json",
        )
        self.assertEqual(draft.status_code, 201, draft.data)
        self.set_context(self.user.pk)
        self.initiative.status = WorkItem.STATUS_DROPPED
        self.initiative.save(update_fields=["status", "updated_at"])
        applied = self.client.post(
            f"/api/drafts/{draft.data['draft_id']}/apply/",
            {"accepted": draft.data["proposal"], "idempotency_key": "parent-change-weekly-apply"},
            format="json",
        )
        self.assertEqual(applied.status_code, 409, applied.data)
        self.set_context(self.user.pk)
        self.assertFalse(StrategicCommitment.objects.filter(workspace=self.workspace).exists())

    def test_review_reports_mismatch_as_observation_without_a_causal_claim(self):
        week_start = self._review_start()
        day = week_start + timedelta(days=1)
        self.set_context(self.user.pk)
        StrategicCommitment.objects.create(
            workspace=self.workspace,
            date=day,
            task=self.task_a,
            status=StrategicCommitment.STATUS_COMPLETED,
            source=StrategicCommitment.SOURCE_WEEKLY_PLAN,
            planned_at=timezone.now(),
            completed_at=timezone.now(),
        )
        response = self.client.get(f"/api/planning/weekly-review/?week_start={week_start.isoformat()}")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(response.data["execution_outcome_mismatch"]["detected"])
        self.assertEqual(response.data["execution_outcome_mismatch"]["linked_key_results"], 1)
        self.assertIn("علت را مشخص نمی‌کند", response.data["execution_outcome_mismatch"]["statement"])
        self.assertEqual(response.data["summary"]["source"], "computed_facts")
        self.assertIn("تعهد راهبردی", response.data["summary"]["text"])
        self.assertTrue(response.data["reflection"]["useful"])

    @skipIf(connection.vendor != "postgresql", "FORCE RLS is PostgreSQL-specific")
    def test_experiment_models_are_tenant_isolated_under_forced_rls(self):
        with connection.cursor() as cursor:
            cursor.execute("SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user")
            if cursor.fetchone()[0]:
                self.skipTest("RLS must run with the NOBYPASSRLS application role")
        draft = self._create_experiment_draft()
        applied = self._apply_draft(draft)
        self.assertEqual(applied.status_code, 201, applied.data)
        experiment_id = applied.data["experiment"]["id"]
        other_user = User.objects.create_user(username="other-advanced@example.test", email="other-advanced@example.test")
        Profile.objects.create(user=other_user, email_verified_at=timezone.now())
        other_client = APIClient()
        other_client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(other_user).access_token}")
        response = other_client.get("/api/planning/experiments/")
        self.assertEqual(response.status_code, 404)
        response = other_client.post(
            f"/api/planning/experiments/{experiment_id}/lifecycle/",
            {"lifecycle": "active", "expected_updated_at": applied.data["experiment"]["updated_at"], "idempotency_key": "foreign-transition"},
            format="json",
        )
        self.assertEqual(response.status_code, 404)


def uuid_for_nonexistent():
    return "00000000-0000-0000-0000-000000000001"
