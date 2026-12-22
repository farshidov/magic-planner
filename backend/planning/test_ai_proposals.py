from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TransactionTestCase, override_settings
from django.utils import timezone
from rest_framework_simplejwt.tokens import RefreshToken

from accounts.models import Profile
from analytics.models import WorkspaceFeatureFlag
from graph.models import Draft, WorkItem, Workspace
from graph.tests import TenantContextAPIClient, _set_test_tenant
from planning.models import StrategicCommitment


@override_settings(OPENAI_API_KEY="test")
class WeeklyAIProposalTests(TransactionTestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="weekly-ai", email="weekly-ai@example.test")
        Profile.objects.create(user=self.user, email_verified_at=timezone.now())
        self.client = TenantContextAPIClient()
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(self.user).access_token}")
        _set_test_tenant(self.user.pk)
        self.workspace = Workspace.objects.create(owner=self.user)
        WorkspaceFeatureFlag.objects.create(workspace=self.workspace, key="weekly_planning", enabled=True)
        parent = None
        for level in (WorkItem.OKR_OBJECTIVE, WorkItem.OKR_KEY_RESULT, WorkItem.OKR_INITIATIVE, WorkItem.OKR_TASK):
            parent = WorkItem.objects.create(workspace=self.workspace, title=level, okr_level=level, parent=parent)
        self.task = parent
        today = timezone.localdate()
        self.week = today - timedelta(days=(today.weekday() - 5) % 7)
        self.day = self.week + timedelta(days=7)

    def _fixture_teardown(self):
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("SELECT set_config('app.is_staff', '1', false)")
        super()._fixture_teardown()

    def test_explicit_proposal_does_not_write_and_replays(self):
        def provider(**kwargs):
            self.assertFalse(connection.in_atomic_block)
            return kwargs["validator"]({"adjustments": [{"date": self.day.isoformat(), "task_id": str(self.task.pk), "expected_commitment_id": None}]})

        body = {"week_start": self.week.isoformat(), "instructions": "برنامه‌ریزی کن", "idempotency_key": "one"}
        with patch("planning.ai_proposals.propose_json", side_effect=provider) as call, patch("planning.ai_proposals.reserve_ai_attempt", return_value=(True, "")):
            response = self.client.post("/api/planning/weekly-adjustments/propose/", body, format="json")
            replay = self.client.post("/api/planning/weekly-adjustments/propose/", body, format="json")
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(replay.data, response.data)
        self.assertEqual(call.call_count, 1)
        self.assertEqual(Draft.objects.count(), 1)
        self.assertFalse(StrategicCommitment.objects.exists())

    def test_source_change_during_provider_returns_conflict(self):
        def provider(**kwargs):
            self.task.title = "changed"
            self.task.save()
            return {"adjustments": [{"date": self.day.isoformat(), "task_id": str(self.task.pk), "expected_commitment_id": None}]}
        with patch("planning.ai_proposals.propose_json", side_effect=provider), patch("planning.ai_proposals.reserve_ai_attempt", return_value=(True, "")):
            response = self.client.post("/api/planning/weekly-adjustments/propose/", {"week_start": self.week.isoformat(), "idempotency_key": "stale"}, format="json")
        self.assertEqual(response.status_code, 409)
        self.assertFalse(Draft.objects.exists())

    def test_invalid_ids_and_extra_fields_are_rejected(self):
        from planning.ai_proposals import _snapshot, _validate
        snapshot, _ = _snapshot(self.workspace, self.week)
        for row in (
            {"date": self.day.isoformat(), "task_id": "unknown", "expected_commitment_id": None},
            {"date": self.day.isoformat(), "task_id": str(self.task.pk), "expected_commitment_id": None, "status": "done"},
        ):
            with self.assertRaises(ValueError):
                _validate({"adjustments": [row]}, snapshot)

    def test_quota_failure_is_replayed_without_another_reservation(self):
        body = {"week_start": self.week.isoformat(), "idempotency_key": "quota"}
        with patch("planning.ai_proposals.reserve_ai_attempt", return_value=(False, "limit")) as reserve:
            response = self.client.post("/api/planning/weekly-adjustments/propose/", body, format="json")
            replay = self.client.post("/api/planning/weekly-adjustments/propose/", body, format="json")
        self.assertEqual(response.status_code, 429)
        self.assertEqual(replay.status_code, 429)
        reserve.assert_called_once()

    @override_settings(DECISION_REGISTRY_SHADOW=False, DECISION_REGISTRY_JEV_ENABLED=False)
    def test_invalid_provider_candidates_exhaust_retries_into_blocked_draft(self):
        body = {"week_start": self.week.isoformat(), "idempotency_key": "blocked"}
        with patch("graph.attach_llm.complete_json_result", return_value='{"adjustments": [{"date": "bad", "task_id": "bad", "expected_commitment_id": null}]}') as provider, patch("planning.ai_proposals.reserve_ai_attempt", return_value=(True, "")), patch("jobs.services.reserve_ai_attempt", return_value=(True, "")):
            response = self.client.post("/api/planning/weekly-adjustments/propose/", body, format="json")
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(provider.call_count, 3)
        self.assertTrue(response.data["decision"]["code_blocked"])
        self.assertEqual(response.data["proposal"]["adjustments"], [])
        self.assertFalse(StrategicCommitment.objects.exists())

    @override_settings(DECISION_REGISTRY_SHADOW=False, DECISION_REGISTRY_JEV_ENABLED=False)
    def test_real_pipeline_proposal_can_be_confirmed(self):
        import json
        candidate = {"adjustments": [{"date": self.day.isoformat(), "task_id": str(self.task.pk), "expected_commitment_id": None}]}
        with patch("graph.attach_llm.complete_json_result", return_value=json.dumps(candidate)), patch("planning.ai_proposals.reserve_ai_attempt", return_value=(True, "")):
            response = self.client.post("/api/planning/weekly-adjustments/propose/", {"week_start": self.week.isoformat(), "idempotency_key": "valid"}, format="json")
        self.assertEqual(response.status_code, 201, response.data)
        self.assertFalse(response.data["decision"]["code_blocked"])
        self.assertFalse(StrategicCommitment.objects.exists())
        applied = self.client.post(f"/api/drafts/{response.data['draft_id']}/apply/", {"accepted": response.data["proposal"], "idempotency_key": "apply"}, format="json")
        self.assertEqual(applied.status_code, 200, applied.data)
        self.assertTrue(StrategicCommitment.objects.filter(task=self.task, date=self.day).exists())
        from semantic_judgments.models import DecisionAttempt
        self.assertTrue(DecisionAttempt.objects.filter(draft_id=response.data["draft_id"], user_action="accept").exists())

    @override_settings(DECISION_REGISTRY_SHADOW=False, DECISION_REGISTRY_JEV_ENABLED=False)
    def test_reject_records_outcome_without_commitment(self):
        import json
        candidate = {"adjustments": [{"date": self.day.isoformat(), "task_id": str(self.task.pk), "expected_commitment_id": None}]}
        with patch("graph.attach_llm.complete_json_result", return_value=json.dumps(candidate)), patch("planning.ai_proposals.reserve_ai_attempt", return_value=(True, "")):
            response = self.client.post("/api/planning/weekly-adjustments/propose/", {"week_start": self.week.isoformat(), "idempotency_key": "reject"}, format="json")
        rejected = self.client.post(f"/api/drafts/{response.data['draft_id']}/reject/", {}, format="json")
        self.assertEqual(rejected.status_code, 200, rejected.data)
        from semantic_judgments.models import DecisionAttempt
        self.assertTrue(DecisionAttempt.objects.filter(draft_id=response.data["draft_id"], user_action="reject").exists())
        self.assertFalse(StrategicCommitment.objects.exists())

    def test_unknown_failure_is_tombstoned(self):
        body = {"week_start": self.week.isoformat(), "idempotency_key": "unknown"}
        with patch("planning.ai_proposals.propose_json", side_effect=RuntimeError("delivery unknown")) as provider, patch("planning.ai_proposals.reserve_ai_attempt", return_value=(True, "")) as reserve:
            response = self.client.post("/api/planning/weekly-adjustments/propose/", body, format="json")
            replay = self.client.post("/api/planning/weekly-adjustments/propose/", body, format="json")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(replay.data, response.data)
        provider.assert_called_once()
        reserve.assert_called_once()

    @override_settings(DECISION_REGISTRY_SHADOW=False, DECISION_REGISTRY_JEV_ENABLED=False)
    def test_idempotency_is_scoped_to_workspace(self):
        other = get_user_model().objects.create_user(username="other-weekly", email="other-weekly@example.test")
        Profile.objects.create(user=other, email_verified_at=timezone.now())
        _set_test_tenant(other.pk)
        workspace = Workspace.objects.create(owner=other)
        WorkspaceFeatureFlag.objects.create(workspace=workspace, key="weekly_planning", enabled=True)
        _set_test_tenant(self.user.pk)
        body = {"week_start": self.week.isoformat(), "idempotency_key": "shared"}
        with patch("graph.attach_llm.complete_json_result", return_value='{"invalid": true}') as provider, patch("planning.ai_proposals.reserve_ai_attempt", return_value=(True, "")), patch("jobs.services.reserve_ai_attempt", return_value=(True, "")):
            first = self.client.post("/api/planning/weekly-adjustments/propose/", body, format="json")
            self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(other).access_token}")
            second = self.client.post("/api/planning/weekly-adjustments/propose/", body, format="json")
        self.assertEqual(first.status_code, 201, first.data)
        self.assertEqual(second.status_code, 201, second.data)
        self.assertNotEqual(first.data["draft_id"], second.data["draft_id"])
        self.assertEqual(provider.call_count, 6)

    def test_expected_commitment_id_must_match_including_null(self):
        from planning.ai_proposals import _snapshot, _validate
        commitment = StrategicCommitment.objects.create(workspace=self.workspace, task=self.task, date=self.day, status=StrategicCommitment.STATUS_PLANNED, source=StrategicCommitment.SOURCE_WEEKLY_PLAN, planned_at=timezone.now())
        snapshot, _ = _snapshot(self.workspace, self.week)
        with self.assertRaises(ValueError):
            _validate({"adjustments": [{"date": self.day.isoformat(), "task_id": None, "expected_commitment_id": None}]}, snapshot)
        self.assertEqual(_validate({"adjustments": [{"date": self.day.isoformat(), "task_id": None, "expected_commitment_id": str(commitment.pk)}]}, snapshot)["adjustments"][0]["expected_commitment_id"], str(commitment.pk))

    def test_same_commitment_revision_change_during_provider_is_stale(self):
        commitment = StrategicCommitment.objects.create(workspace=self.workspace, task=self.task, date=self.day, status=StrategicCommitment.STATUS_PLANNED, source=StrategicCommitment.SOURCE_WEEKLY_PLAN, planned_at=timezone.now())
        def provider(**kwargs):
            commitment.save()
            return {"adjustments": [{"date": self.day.isoformat(), "task_id": None, "expected_commitment_id": str(commitment.pk)}]}
        with patch("planning.ai_proposals.propose_json", side_effect=provider), patch("planning.ai_proposals.reserve_ai_attempt", return_value=(True, "")):
            response = self.client.post("/api/planning/weekly-adjustments/propose/", {"week_start": self.week.isoformat(), "idempotency_key": "commitment-stale"}, format="json")
        self.assertEqual(response.status_code, 409)
        self.assertFalse(Draft.objects.exists())
