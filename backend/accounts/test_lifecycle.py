from __future__ import annotations

from datetime import datetime, timedelta

from workgraph.testing import bind_fixture_owner
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient, APIRequestFactory

from accounts.lifecycle import process_due_account_deletions
from accounts.models import AccountDeletionRequest, Profile
from billing.models import BillingProviderEvent
from calendar_sync.models import CalendarConnection
from execution.models import Decomposition, DecompositionResult, ExecutionRecord, FocusBlock
from graph.models import Memory, WorkItem, Workspace
from graph.packs import OKR_PLACEHOLDER_TITLE
from accounts.services import ensure_workspace, issue_tokens
from planning.models import (
    ExperimentAction,
    PrimaryFocusAssignment,
    StrategyExperiment,
    StrategyExperimentEvaluation,
    StrategicCommitment,
)

User = get_user_model()


def authenticate(client, user):
    tokens = issue_tokens(user, APIRequestFactory().get("/api/auth/me/"))
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {tokens['access']}")


class AccountExportTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="export@example.test", email="export@example.test", password="Strong-Export-Pass-1"
        )
        self.other = User.objects.create_user(
            username="other-export@example.test", email="other-export@example.test", password="Strong-Export-Pass-1"
        )
        bind_fixture_owner(self.user)
        self.workspace = ensure_workspace(self.user)
        self.other_workspace = ensure_workspace(self.other)
        Profile.objects.create(user=self.user, phone="+989120000000", timezone="Asia/Tehran")
        self.own_item = WorkItem.objects.create(workspace=self.workspace, title="Own task", okr_level="task")
        bind_fixture_owner(self.other)
        self.other_item = WorkItem.objects.create(workspace=self.other_workspace, title="Other task", okr_level="task")
        bind_fixture_owner(self.user)
        Memory.objects.create(workspace=self.workspace, content="User-authored preference", status="active")
        self.client = APIClient()
        authenticate(self.client, self.user)

    def test_export_includes_owned_domain_data_and_excludes_secrets_and_other_tenant(self):
        response = self.client.get("/api/auth/account/export/")

        self.assertEqual(response.status_code, 200)
        self.assertIn("attachment;", response["Content-Disposition"])
        self.assertEqual(response["Cache-Control"], "no-store")
        self.assertEqual(response.json()["account"]["email"], self.user.email)
        self.assertCountEqual(
            [row["title"] for row in response.json()["domain"]["work_items"]],
            [OKR_PLACEHOLDER_TITLE, "Own task"],
        )
        self.assertEqual(response.json()["domain"]["memories"][0]["content"], "User-authored preference")
        encoded = response.content.decode()
        for secret_field in ('"password":', '"access_token":', '"refresh_token":', '"token_hash":', '"endpoint":', '"provider_event_id":'):
            self.assertNotIn(secret_field, encoded)
        self.assertNotIn(str(self.other_item.pk), encoded)

    def test_ai_usage_export_has_monthly_groups_without_private_metadata(self):
        from billing.ai_usage import record_usage_event

        record_usage_event(user=self.user, workspace=self.workspace, provider="openai", service="llm",
                           model="unpriced-model", request_id="export-receipt", usage=None,
                           metadata={"secret_context": "private-prompt"})
        bind_fixture_owner(self.other)
        record_usage_event(user=self.other, workspace=self.other_workspace, provider="openai", service="llm",
                           model="other-model", request_id="other-receipt", usage={"input_tokens": 1})
        response = self.client.get("/api/auth/account/export/")
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["billing"]["ai_usage_monthly"][0]["unpriced_requests"], 1)
        self.assertIsNone(payload["billing"]["ai_usage_monthly"][0]["cost_microusd"])
        self.assertIn("month", payload["billing"]["ai_usage_monthly"][0])
        self.assertNotIn("private-prompt", response.content.decode())
        self.assertNotIn("other-receipt", response.content.decode())

    def test_mixed_known_and_unknown_usage_is_labeled_as_partial(self):
        from billing.ai_usage import record_usage_event

        for ordinal, usage in enumerate(({"input_tokens": 100, "output_tokens": 20, "cached_input_tokens": 0, "cache_write_tokens": 0}, None)):
            record_usage_event(user=self.user, workspace=self.workspace, provider="openai", service="llm", model="gpt-6-luna", request_id=f"partial-{ordinal}", usage=usage)
        row = self.client.get("/api/auth/account/export/").json()["billing"]["ai_usage_monthly"][0]
        self.assertEqual(row["input_tokens"], 100)
        self.assertEqual(row["input_tokens_unknown_requests"], 1)
        self.assertEqual(row["cost_microusd_unknown_requests"], 1)


@override_settings(ACCOUNT_DELETION_EXECUTION_ENABLED=True, ACCOUNT_DELETION_GRACE_DAYS=7)
class AccountDeletionLifecycleTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="delete@example.test", email="delete@example.test", password="Strong-Delete-Pass-1"
        )
        Profile.objects.create(user=self.user)
        bind_fixture_owner(self.user)
        self.workspace = ensure_workspace(self.user)
        self.client = APIClient()
        authenticate(self.client, self.user)

    def test_deletion_requires_reauthentication_exact_confirmation_and_is_cancellable(self):
        wrong_password = self.client.post(
            "/api/auth/account/deletion/",
            {"password": "wrong-password", "confirmation": "حذف حساب"},
            format="json",
        )
        self.assertEqual(wrong_password.status_code, 403)
        wrong_phrase = self.client.post(
            "/api/auth/account/deletion/",
            {"password": "Strong-Delete-Pass-1", "confirmation": "حذف"},
            format="json",
        )
        self.assertEqual(wrong_phrase.status_code, 400)

        payload = {"password": "Strong-Delete-Pass-1", "confirmation": "حذف حساب"}
        requested = self.client.post("/api/auth/account/deletion/", payload, format="json")
        self.assertEqual(requested.status_code, 201, requested.data)
        self.assertEqual(requested.data["request"]["status"], AccountDeletionRequest.STATUS_SCHEDULED)
        first_id = requested.data["request"]["id"]
        due_raw = requested.data["request"]["scheduled_for"]
        due = datetime.fromisoformat(due_raw) if isinstance(due_raw, str) else due_raw
        self.assertGreaterEqual(due, timezone.now() + timedelta(days=6, hours=23))

        repeated = self.client.post("/api/auth/account/deletion/", payload, format="json")
        self.assertEqual(repeated.status_code, 201)
        self.assertEqual(repeated.data["request"]["id"], first_id)
        cancelled = self.client.delete("/api/auth/account/deletion/")
        self.assertEqual(cancelled.status_code, 200)
        self.assertEqual(cancelled.data["request"]["status"], AccountDeletionRequest.STATUS_CANCELLED)
        self.assertTrue(User.objects.filter(pk=self.user.pk).exists())

    @override_settings(ACCOUNT_DELETION_EXECUTION_ENABLED=False)
    def test_disabled_execution_rejects_requests_and_worker_is_a_noop(self):
        response = self.client.post(
            "/api/auth/account/deletion/",
            {"password": "Strong-Delete-Pass-1", "confirmation": "حذف حساب"},
            format="json",
        )
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.data["code"], "deletion_not_enabled")
        self.assertEqual(process_due_account_deletions(), {"enabled": False, "completed": 0, "blocked": 0})
        self.assertTrue(User.objects.filter(pk=self.user.pk).exists())

    def test_google_connection_blocks_cleanup_without_touching_provider_or_workspace(self):
        request = AccountDeletionRequest.objects.create(
            user=self.user,
            workspace_id_snapshot=self.workspace.pk,
            scheduled_for=timezone.now() - timedelta(minutes=1),
        )
        CalendarConnection.objects.create(
            workspace=self.workspace,
            provider_account_id="provider-account",
            access_token_encrypted="encrypted-access",
            refresh_token_encrypted="encrypted-refresh",
        )

        result = process_due_account_deletions()

        self.assertEqual(result["blocked"], 1)
        request.refresh_from_db()
        self.assertEqual(request.status, AccountDeletionRequest.STATUS_BLOCKED)
        self.assertEqual(request.blocker_code, "calendar_connection_active")
        self.assertTrue(User.objects.filter(pk=self.user.pk).exists())
        self.assertTrue(Workspace.objects.filter(pk=self.workspace.pk).exists())
        self.assertTrue(CalendarConnection.objects.filter(workspace=self.workspace).exists())

    def test_billing_provider_history_blocks_cleanup_for_retention_review(self):
        request = AccountDeletionRequest.objects.create(
            user=self.user,
            workspace_id_snapshot=self.workspace.pk,
            scheduled_for=timezone.now() - timedelta(minutes=1),
        )
        BillingProviderEvent.objects.create(
            event_id="evt-retain", event_type="customer.subscription.updated", user=self.user
        )

        result = process_due_account_deletions()

        self.assertEqual(result["blocked"], 1)
        request.refresh_from_db()
        self.assertEqual(request.blocker_code, "billing_retention_review")
        self.assertTrue(BillingProviderEvent.objects.filter(user=self.user).exists())
        self.assertTrue(User.objects.filter(pk=self.user.pk).exists())

    def test_due_cleanup_is_two_phase_resumable_and_tenant_isolated(self):
        other = User.objects.create_user(username="other-delete@example.test", email="other-delete@example.test")
        other_workspace = ensure_workspace(other)
        own_parent = WorkItem.objects.create(workspace=self.workspace, title="Parent", okr_level="objective")
        own_child = WorkItem.objects.create(workspace=self.workspace, title="Child", okr_level="task", parent=own_parent)
        bind_fixture_owner(other)
        other_item = WorkItem.objects.create(workspace=other_workspace, title="Neighbor", okr_level="task")
        bind_fixture_owner(self.user)
        request = AccountDeletionRequest.objects.create(
            user=self.user,
            workspace_id_snapshot=self.workspace.pk,
            scheduled_for=timezone.now() - timedelta(minutes=2),
        )

        first = process_due_account_deletions()
        request.refresh_from_db()
        self.assertEqual(first["completed"], 0)
        self.assertEqual(request.status, AccountDeletionRequest.STATUS_PROCESSING)
        self.assertFalse(User.objects.get(pk=self.user.pk).is_active)
        self.assertTrue(WorkItem.objects.filter(pk=own_child.pk).exists())

        request.processing_started_at = timezone.now() - timedelta(hours=2)
        request.save(update_fields=["processing_started_at"])
        second = process_due_account_deletions()

        self.assertEqual(second["completed"], 1)
        # Once the account is gone this retention receipt is visible only to the system.
        from jobs.services import database_context
        with database_context(staff=True):
            request.refresh_from_db()
        self.assertEqual(request.status, AccountDeletionRequest.STATUS_COMPLETED)
        self.assertIsNone(request.user_id)
        self.assertIsNone(request.workspace_id_snapshot)
        self.assertFalse(User.objects.filter(pk=self.user.pk).exists())
        self.assertFalse(Workspace.objects.filter(pk=self.workspace.pk).exists())
        self.assertFalse(WorkItem.objects.filter(pk__in=[own_parent.pk, own_child.pk]).exists())
        self.assertTrue(User.objects.filter(pk=other.pk).exists())
        bind_fixture_owner(other)
        self.assertTrue(WorkItem.objects.filter(pk=other_item.pk).exists())
        # Normal hierarchy deletion still uses PROTECT; this is an explicit account purge.
        self.assertEqual(own_child.parent_id, own_parent.pk)

    def test_purge_removes_protected_planning_execution_and_experiment_references(self):
        objective = WorkItem.objects.create(workspace=self.workspace, title="Objective", okr_level="objective")
        key_result = WorkItem.objects.create(workspace=self.workspace, title="KR", okr_level="key_result", parent=objective)
        task = WorkItem.objects.create(workspace=self.workspace, title="Task", okr_level="task", parent=key_result)
        assignment = PrimaryFocusAssignment.objects.create(
            workspace=self.workspace, objective=objective, started_at=timezone.now(), created_by=self.user
        )
        commitment = StrategicCommitment.objects.create(
            workspace=self.workspace, date=timezone.localdate(), task=task,
            primary_focus_assignment=assignment, source=StrategicCommitment.SOURCE_WEEKLY_PLAN,
            planned_at=timezone.now(),
        )
        block = FocusBlock.objects.create(
            workspace=self.workspace, task=task, strategic_commitment=commitment,
            scheduled_start=timezone.now() + timedelta(hours=1),
            scheduled_end=timezone.now() + timedelta(hours=2), timezone_name="Asia/Tehran",
        )
        evidence = ExecutionRecord.objects.create(
            workspace=self.workspace, task=task, commitment=commitment, focus_block=block,
            kind=ExecutionRecord.KIND_CHECKIN, result=ExecutionRecord.RESULT_DONE,
            reported_at=timezone.now(), expected_revision=timezone.now(), resulting_revision=timezone.now(),
            previous_status=WorkItem.STATUS_NOT_STARTED, idempotency_key="cleanup-evidence",
        )
        decomposition = Decomposition.objects.create(
            workspace=self.workspace, source_task=task, source_evidence=evidence,
            source_revision=task.updated_at,
        )
        generated = WorkItem.objects.create(workspace=self.workspace, title="Generated task", okr_level="task", parent=key_result)
        DecompositionResult.objects.create(decomposition=decomposition, generated_task=generated, ordinal=1)
        experiment = StrategyExperiment.objects.create(
            workspace=self.workspace, key_result=key_result, created_by=self.user,
            title="Experiment", hypothesis="Try a small change", success_signal_text="One useful signal",
            review_at=timezone.now() + timedelta(days=2),
        )
        ExperimentAction.objects.create(experiment=experiment, workspace=self.workspace, work_item=task, ordinal=1)
        StrategyExperimentEvaluation.objects.create(
            experiment=experiment, workspace=self.workspace, actor=self.user, sequence=1,
            evaluation=StrategyExperiment.EVALUATION_SUPPORTED, evidence_summary="Evidence",
            evidence_snapshot={}, evaluated_at=timezone.now(),
        )
        request = AccountDeletionRequest.objects.create(
            user=self.user, workspace_id_snapshot=self.workspace.pk,
            scheduled_for=timezone.now() - timedelta(minutes=2),
        )

        self.assertEqual(process_due_account_deletions()["completed"], 0)
        request.refresh_from_db()
        request.processing_started_at = timezone.now() - timedelta(hours=2)
        request.save(update_fields=["processing_started_at"])

        result = process_due_account_deletions()

        self.assertEqual(result["completed"], 1)
        self.assertFalse(User.objects.filter(pk=self.user.pk).exists())
        self.assertFalse(WorkItem.objects.filter(pk__in=[objective.pk, key_result.pk, task.pk, generated.pk]).exists())
        self.assertFalse(ExecutionRecord.objects.filter(pk=evidence.pk).exists())
        self.assertFalse(FocusBlock.objects.filter(pk=block.pk).exists())
        self.assertFalse(StrategicCommitment.objects.filter(pk=commitment.pk).exists())
        self.assertFalse(StrategyExperiment.objects.filter(pk=experiment.pk).exists())

    def test_purge_removes_trashed_hierarchy(self):
        objective = WorkItem.objects.create(workspace=self.workspace, title="Objective", okr_level="objective")
        key_result = WorkItem.objects.create(workspace=self.workspace, title="KR", okr_level="key_result", parent=objective)
        WorkItem.objects.create(workspace=self.workspace, title="Task", okr_level="task", parent=key_result)
        WorkItem.all_objects.filter(workspace=self.workspace).update(deleted_at=timezone.now())
        self.assertFalse(WorkItem.objects.filter(workspace=self.workspace).exists())
        request = AccountDeletionRequest.objects.create(
            user=self.user, workspace_id_snapshot=self.workspace.pk,
            scheduled_for=timezone.now() - timedelta(minutes=2),
        )
        process_due_account_deletions()
        request.refresh_from_db()
        request.processing_started_at = timezone.now() - timedelta(hours=2)
        request.save(update_fields=["processing_started_at"])

        result = process_due_account_deletions()

        self.assertEqual(result["completed"], 1)
        self.assertFalse(User.objects.filter(pk=self.user.pk).exists())
        self.assertFalse(WorkItem.all_objects.filter(workspace_id=self.workspace.pk).exists())

    def test_postgres_table_uses_force_rls(self):
        if connection.vendor != "postgresql":
            self.skipTest("PostgreSQL-only FORCE RLS assertion")
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT c.relrowsecurity, c.relforcerowsecurity FROM pg_class c WHERE c.relname = 'accounts_accountdeletionrequest'"
            )
            self.assertEqual(cursor.fetchone(), (True, True))
