from datetime import timedelta
from unittest.mock import patch

from workgraph.testing import bind_fixture_owner
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from accounts.models import Profile
from analytics.models import WorkspaceFeatureFlag
from billing.models import UsageDay
from graph.models import Draft, WorkItem, Workspace

from .models import OutboxEvent, ProposalJob
from .services import process_attach_job, reserve_ai_attempt
from .tasks import publish_outbox

User = get_user_model()


def set_tenant(user_id=None, *, staff=False):
    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute("SELECT set_config('app.user_id', %s, false)", [str(user_id or "")])
            cursor.execute("SELECT set_config('app.is_staff', %s, false)", ["1" if staff else "0"])


@override_settings(
    ASYNC_PROPOSALS_ENABLED=True,
    ENFORCE_PLAN_LIMITS=False,
    GLOBAL_AI_DAILY_CAP=20,
    OPENAI_API_KEY="test-server-key",
)
class DurableProposalTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(username="jobs@example.com", email="jobs@example.com")
        Profile.objects.update_or_create(
            user=self.user, defaults={"email_verified_at": timezone.now()}
        )
        bind_fixture_owner(self.user)
        self.workspace = Workspace.objects.create(owner=self.user)
        set_tenant(self.user.pk)
        self.parent = WorkItem.objects.create(
            workspace=self.workspace, title="Objective", okr_level=WorkItem.OKR_OBJECTIVE
        )
        self.child = WorkItem.objects.create(
            workspace=self.workspace, title="Task", okr_level=WorkItem.OKR_TASK
        )
        WorkspaceFeatureFlag.objects.create(
            workspace=self.workspace, key="durable_proposals", enabled=True
        )
        self.client = APIClient()
        token = str(RefreshToken.for_user(self.user).access_token)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

    def payload(self, **overrides):
        return {
            "child_id": str(self.child.pk),
            "parent_id": str(self.parent.pk),
            "idempotency_key": "job-create-1",
            **overrides,
        }

    def create_job(self, **overrides):
        response = self.client.post(
            "/api/hierarchy/propose-attach/", self.payload(**overrides), format="json"
        )
        set_tenant(self.user.pk)
        return response

    def proposal_payload(self):
        return {
            "action": "batch",
            "child_id": str(self.child.pk),
            "parent_id": str(self.parent.pk),
            "reject_count": 0,
            "model": "gpt-6-luna",
            "reasoning_effort": "medium",
            "messages": [],
            "assistant_content": "{}",
            "ops": [
                {
                    "op": "create",
                    "temp_id": "new_kr",
                    "okr_level": "key_result",
                    "title": "New result",
                    "parent_id": str(self.parent.pk),
                },
                {
                    "op": "create",
                    "temp_id": "new_initiative",
                    "okr_level": "initiative",
                    "title": "New initiative",
                    "parent_id": "new_kr",
                },
                {
                    "op": "reparent",
                    "item_id": str(self.child.pk),
                    "parent_id": "new_initiative",
                },
            ],
            "reasoning": "A validated explanation.",
        }

    def test_enqueue_is_transactional_idempotent_and_conflict_checked(self):
        first = self.create_job()
        self.assertEqual(first.status_code, 202, first.data)
        second = self.create_job()
        self.assertEqual(second.status_code, 202, second.data)
        self.assertEqual(first.data["job_id"], second.data["job_id"])
        self.assertEqual(ProposalJob.objects.count(), 1)
        self.assertEqual(OutboxEvent.objects.count(), 1)
        self.assertFalse(Draft.objects.exists())
        self.child.refresh_from_db()
        self.assertIsNone(self.child.parent_id)
        self.assertEqual(UsageDay.objects.get(user=self.user).ai_count, 0)

        other_parent = WorkItem.objects.create(
            workspace=self.workspace, title="Other Objective", okr_level=WorkItem.OKR_OBJECTIVE
        )
        conflict = self.create_job(parent_id=str(other_parent.pk))
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(ProposalJob.objects.count(), 1)

    def test_duplicate_delivery_creates_one_draft_and_keeps_hold(self):
        started = self.create_job()
        job = ProposalJob.objects.get(pk=started.data["job_id"])
        with patch("jobs.services.propose_attach", return_value=self.proposal_payload()) as provider:
            first = process_attach_job(str(job.pk), str(self.workspace.pk), self.user.pk)
            second = process_attach_job(str(job.pk), str(self.workspace.pk), self.user.pk)
        self.assertEqual(first, "succeeded")
        self.assertEqual(second, "succeeded")
        self.assertEqual(provider.call_count, 1)
        self.assertEqual(Draft.objects.filter(workspace=self.workspace).count(), 1)
        draft = Draft.objects.get(workspace=self.workspace)
        job.refresh_from_db()
        self.assertEqual(job.status, ProposalJob.STATUS_SUCCEEDED)
        self.assertEqual(draft.schema_version, 1)
        self.assertEqual(draft.source, "hierarchy")
        self.assertTrue(draft.validation["valid"])
        self.assertEqual(draft.provenance["job_id"], str(job.pk))
        self.assertEqual(draft.source_revisions, job.source_revisions)
        self.assertIsNone(draft.applied_at)

    def test_stale_source_fails_before_provider_call(self):
        started = self.create_job()
        job = ProposalJob.objects.get(pk=started.data["job_id"])
        self.child.title = "Changed while queued"
        self.child.save(update_fields=["title", "updated_at"])
        with patch("jobs.services.propose_attach") as provider:
            state = process_attach_job(str(job.pk), str(self.workspace.pk), self.user.pk)
        self.assertEqual(state, "failed")
        provider.assert_not_called()
        job.refresh_from_db()
        self.assertEqual(job.error_code, "stale_source")
        self.assertFalse(Draft.objects.exists())

    def test_expired_worker_lease_recovers_a_crash_before_provider_call(self):
        started = self.create_job()
        job = ProposalJob.objects.get(pk=started.data["job_id"])
        job.status = ProposalJob.STATUS_RUNNING
        job.attempts = 1
        job.lease_expires_at = timezone.now() - timedelta(seconds=1)
        job.save(update_fields=["status", "attempts", "lease_expires_at"])
        with patch("jobs.services.propose_attach", return_value=self.proposal_payload()) as provider:
            state = process_attach_job(str(job.pk), str(self.workspace.pk), self.user.pk)
        self.assertEqual(state, "succeeded")
        provider.assert_called_once()
        self.assertEqual(Draft.objects.filter(workspace=self.workspace).count(), 1)

    def test_provider_success_then_worker_crash_is_quarantined(self):
        started = self.create_job()
        job = ProposalJob.objects.get(pk=started.data["job_id"])
        with patch("jobs.services.propose_attach", side_effect=[self.proposal_payload(), self.proposal_payload()]) as provider:
            with patch("jobs.services.Draft.objects.create", side_effect=RuntimeError("simulated worker loss")):
                with self.assertRaises(RuntimeError):
                    process_attach_job(str(job.pk), str(self.workspace.pk), self.user.pk)
            job.refresh_from_db()
            self.assertEqual(job.status, ProposalJob.STATUS_RUNNING)
            ProposalJob.objects.filter(pk=job.pk).update(lease_expires_at=timezone.now() - timedelta(seconds=1))
            state = process_attach_job(str(job.pk), str(self.workspace.pk), self.user.pk)
        self.assertEqual(state, "failed")
        self.assertEqual(provider.call_count, 1)
        job.refresh_from_db()
        self.assertEqual(job.error_code, "provider_delivery_unknown")
        self.assertFalse(Draft.objects.exists())

    def test_transient_provider_failure_does_not_retry_delivery(self):
        started = self.create_job()
        job = ProposalJob.objects.get(pk=started.data["job_id"])
        from graph.attach import AttachError

        with patch("jobs.services.propose_attach", side_effect=AttachError("ignored provider detail", 502)):
            states = []
            for _ in range(3):
                job.refresh_from_db()
                ProposalJob.objects.filter(pk=job.pk).update(available_at=timezone.now())
                states.append(process_attach_job(str(job.pk), str(self.workspace.pk), self.user.pk))
        job.refresh_from_db()
        outbox = OutboxEvent.objects.get(aggregate_id=job.pk)
        self.assertEqual(states, ["failed", "dead", "dead"])
        self.assertEqual(job.attempts, 1)
        self.assertEqual(job.status, ProposalJob.STATUS_DEAD)
        self.assertEqual(job.error_code, "provider_delivery_unknown")
        self.assertEqual(outbox.status, OutboxEvent.STATUS_DEAD)
        self.assertFalse(Draft.objects.exists())

    def test_invalid_partial_output_is_never_persisted(self):
        started = self.create_job()
        job = ProposalJob.objects.get(pk=started.data["job_id"])
        malformed = self.proposal_payload()
        malformed["ops"] = [{"op": "create", "temp_id": "unused", "okr_level": "task", "title": "partial"}]
        with patch("jobs.services.propose_attach", return_value=malformed):
            state = process_attach_job(str(job.pk), str(self.workspace.pk), self.user.pk)
        self.assertEqual(state, "failed")
        self.assertFalse(Draft.objects.exists())
        job.refresh_from_db()
        self.assertEqual(job.error_code, "invalid_proposal")

    def test_apply_rejects_draft_after_any_source_revision_changes(self):
        started = self.create_job()
        job = ProposalJob.objects.get(pk=started.data["job_id"])
        with patch("jobs.services.propose_attach", return_value=self.proposal_payload()):
            self.assertEqual(process_attach_job(str(job.pk), str(self.workspace.pk), self.user.pk), "succeeded")
        draft = Draft.objects.get(workspace=self.workspace)
        self.child.refresh_from_db()
        self.child.title = "Edited after proposal"
        self.child.save(update_fields=["title", "updated_at"])
        response = self.client.post(
            f"/api/drafts/{draft.pk}/apply/",
            {"accepted": draft.payload, "idempotency_key": "apply-after-stale"},
            format="json",
        )
        set_tenant(self.user.pk)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data["code"], "stale_revision")
        self.assertIsNone(Draft.objects.get(pk=draft.pk).applied_at)

    @override_settings(GLOBAL_AI_DAILY_CAP=1)
    def test_worker_reserves_each_provider_attempt_against_daily_cap(self):
        accepted, code = reserve_ai_attempt(self.user.pk)
        self.assertTrue(accepted)
        self.assertEqual(code, "")
        rejected, code = reserve_ai_attempt(self.user.pk)
        self.assertFalse(rejected)
        self.assertEqual(code, "ai_daily")
        self.assertEqual(UsageDay.objects.get(user=self.user).ai_count, 1)

    def test_status_and_force_rls_are_workspace_scoped(self):
        started = self.create_job()
        stranger = User.objects.create_user(username="stranger@example.com", email="stranger@example.com")
        Profile.objects.update_or_create(
            user=stranger, defaults={"email_verified_at": timezone.now()}
        )
        token = str(RefreshToken.for_user(stranger).access_token)
        other_client = APIClient()
        other_client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
        hidden = other_client.get(f"/api/jobs/proposals/{started.data['job_id']}/")
        set_tenant(self.user.pk)
        self.assertEqual(hidden.status_code, 404)
        visible = self.client.get(f"/api/jobs/proposals/{started.data['job_id']}/")
        set_tenant(self.user.pk)
        self.assertEqual(visible.status_code, 200, visible.data)
        self.assertEqual(visible.data["status"], ProposalJob.STATUS_QUEUED)
        if connection.vendor == "postgresql":
            set_tenant(stranger.pk)
            self.assertFalse(ProposalJob.objects.filter(pk=started.data["job_id"]).exists())
            set_tenant(self.user.pk)
            self.assertTrue(ProposalJob.objects.filter(pk=started.data["job_id"]).exists())

    @patch("jobs.tasks.process_attach_job_task.apply_async")
    def test_outbox_dispatch_sends_only_identifiers_and_republishes_pending_work(self, send):
        started = self.create_job()
        job = ProposalJob.objects.get(pk=started.data["job_id"])
        event = OutboxEvent.objects.get(aggregate_id=job.pk)
        self.assertEqual(publish_outbox(), 1)
        send.assert_called_once()
        args = send.call_args.kwargs["args"]
        self.assertEqual(args, [str(job.pk), str(self.workspace.pk), self.user.pk])
        self.assertEqual(set(event.payload), {"job_id", "workspace_id", "requested_by_id"})
        event.refresh_from_db()
        self.assertEqual(event.attempt_count, 0)
        self.assertEqual(publish_outbox(), 0)
        event.last_published_at = timezone.now() - timedelta(minutes=1)
        event.available_at = timezone.now()
        event.save(update_fields=["last_published_at", "available_at"])
        self.assertEqual(publish_outbox(), 1)
        self.assertEqual(send.call_count, 2)

    @patch("jobs.tasks.process_attach_job_task.apply_async", side_effect=RuntimeError("broker unavailable"))
    def test_outbox_broker_failure_is_bounded_and_inspectable(self, _send):
        started = self.create_job()
        job = ProposalJob.objects.get(pk=started.data["job_id"])
        event = OutboxEvent.objects.get(aggregate_id=job.pk)
        for _ in range(12):
            OutboxEvent.objects.filter(pk=event.pk).update(
                available_at=timezone.now(),
                last_published_at=timezone.now() - timedelta(minutes=1),
            )
            publish_outbox()
        event.refresh_from_db()
        job.refresh_from_db()
        self.assertEqual(event.status, OutboxEvent.STATUS_DEAD)
        self.assertEqual(event.attempt_count, 12)
        self.assertEqual(event.last_error_code, "broker_publish_failed")
        self.assertEqual(job.status, ProposalJob.STATUS_DEAD)
        self.assertEqual(job.error_code, "broker_unavailable")
