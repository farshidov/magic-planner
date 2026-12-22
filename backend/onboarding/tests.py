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
from analytics.models import ProductEvent, WorkspaceFeatureFlag
from graph.models import Draft, WorkItem, Workspace
from graph.packs import OKR_PLACEHOLDER_TITLE
from jobs.models import OutboxEvent, ProposalJob
from jobs.services import process_attach_job
from planning.models import PrimaryFocusAssignment, StrategicCommitment

from .models import OnboardingSession
from .proposals import sanitize_onboarding_ops

User = get_user_model()


def set_tenant(user_id=None):
    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute("SELECT set_config('app.user_id', %s, false)", [str(user_id or "")])
            cursor.execute("SELECT set_config('app.is_staff', '0', false)")


@override_settings(ASYNC_PROPOSALS_ENABLED=True, ENFORCE_PLAN_LIMITS=False, OPENAI_API_KEY="server-test-key")
class OnboardingFlowTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(username="onboard@example.com", email="onboard@example.com")
        Profile.objects.update_or_create(user=self.user, defaults={"email_verified_at": timezone.now()})
        bind_fixture_owner(self.user)
        self.workspace = Workspace.objects.create(owner=self.user)
        set_tenant(self.user.pk)
        self.focus = WorkItem.objects.create(
            workspace=self.workspace, title=OKR_PLACEHOLDER_TITLE, okr_level=WorkItem.OKR_OBJECTIVE
        )
        WorkspaceFeatureFlag.objects.create(
            workspace=self.workspace, key="core_onboarding", enabled=True
        )
        self.client = APIClient()
        token = str(RefreshToken.for_user(self.user).access_token)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
        with self.captureOnCommitCallbacks(execute=True):
            self.state = self.client.get("/api/onboarding/")
        set_tenant(self.user.pk)
        self.assertEqual(self.state.status_code, 200, self.state.data)
        self.session_id = self.state.data["session"]["id"]

    def post(self, path, payload):
        response = self.client.post(path, payload, format="json")
        set_tenant(self.user.pk)
        return response

    def configure_focus(self):
        response = self.post(
            "/api/onboarding/focus/",
            {"title": "رشد کار مستقل", "idempotency_key": "focus-once"},
        )
        self.assertEqual(response.status_code, 200, response.data)
        return WorkItem.objects.get(pk=response.data["objective_id"])

    def submit_brain_dump(self):
        return self.post(
            "/api/onboarding/brain-dump/",
            {"text": "پیشنهاد برای مشتری\nپیگیری قرارداد\nآماده‌کردن نمونه‌کار", "idempotency_key": "dump-once"},
        )

    def manual_payload(self, key="manual-once"):
        return {
            "key_result": "افزایش گفت‌وگو با مشتری‌های مناسب",
            "initiative": "ساخت مسیر فروش ساده",
            "idempotency_key": key,
        }

    def generated_ops(self, focus_id):
        return [
            {"op": "create", "temp_id": "kr_one", "okr_level": "key_result", "title": "گفت‌وگوهای مناسب", "parent_id": focus_id},
            {"op": "create", "temp_id": "initiative_one", "okr_level": "initiative", "title": "مسیر فروش", "parent_id": "kr_one"},
            {"op": "create", "temp_id": "task_one", "okr_level": "task", "title": "پیشنهاد برای مشتری", "parent_id": "initiative_one"},
            {"op": "create", "temp_id": "task_two", "okr_level": "task", "title": "پیگیری قرارداد", "parent_id": "initiative_one"},
            {"op": "create", "temp_id": "task_three", "okr_level": "task", "title": "آماده‌کردن نمونه‌کار", "parent_id": "initiative_one"},
        ]

    def test_flag_off_keeps_onboarding_unavailable_by_default(self):
        WorkspaceFeatureFlag.objects.filter(workspace=self.workspace, key="core_onboarding").update(enabled=False)
        response = self.client.get("/api/onboarding/")
        set_tenant(self.user.pk)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.data["enabled"])

    def test_session_row_is_hidden_from_another_postgres_tenant(self):
        if connection.vendor != "postgresql":
            self.skipTest("FORCE RLS is PostgreSQL-specific")
        other = User.objects.create_user(username="other-onboard@example.com", email="other-onboard@example.com")
        set_tenant(other.pk)
        Workspace.objects.create(owner=other)
        self.assertFalse(OnboardingSession.objects.filter(pk=self.session_id).exists())
        set_tenant(self.user.pk)

    def test_focus_uses_placeholder_once_enables_only_this_workspace_planning_and_resumes(self):
        focus = self.configure_focus()
        retry = self.post(
            "/api/onboarding/focus/",
            {"title": "رشد کار مستقل", "idempotency_key": "focus-once"},
        )
        self.assertEqual(retry.status_code, 200, retry.data)
        focus.refresh_from_db()
        self.assertEqual(focus.title, "رشد کار مستقل")
        self.assertEqual(WorkItem.objects.filter(workspace=self.workspace, okr_level=WorkItem.OKR_OBJECTIVE).count(), 1)
        assignment = PrimaryFocusAssignment.objects.get(workspace=self.workspace, ended_at__isnull=True)
        self.assertEqual(assignment.objective_id, focus.pk)
        self.assertEqual(assignment.source, PrimaryFocusAssignment.SOURCE_ONBOARDING)
        enabled = set(WorkspaceFeatureFlag.objects.filter(workspace=self.workspace, enabled=True).values_list("key", flat=True))
        self.assertTrue({"core_onboarding", "today_primary_focus", "weekly_planning"}.issubset(enabled))

        resumed = self.client.get("/api/onboarding/")
        set_tenant(self.user.pk)
        self.assertEqual(resumed.data["session"]["id"], self.session_id)
        self.assertEqual(resumed.data["session"]["focus_objective_id"], str(focus.pk))
        self.assertEqual(resumed.data["session"]["step"], "brain_dump")

    def test_brain_dump_requires_three_to_five_lines_and_keeps_content_out_of_analytics(self):
        self.configure_focus()
        short = self.post(
            "/api/onboarding/brain-dump/",
            {"text": "فقط یک کار", "idempotency_key": "bad-dump"},
        )
        self.assertEqual(short.status_code, 400)
        with self.captureOnCommitCallbacks(execute=True):
            saved = self.submit_brain_dump()
        self.assertEqual(saved.status_code, 200, saved.data)
        session = OnboardingSession.objects.get(pk=self.session_id)
        self.assertEqual(session.brain_dump.count("\n"), 2)
        event = ProductEvent.objects.get(workspace=self.workspace, event_name="brain_dump_submitted")
        self.assertNotIn("پیشنهاد برای مشتری", str(event.properties))
        self.assertEqual(event.properties["count"], 3)

    def test_manual_fallback_builds_one_confirmed_batch_and_reaches_today(self):
        focus = self.configure_focus()
        self.assertEqual(self.submit_brain_dump().status_code, 200)
        ai_off = self.post("/api/onboarding/proposal/", {"idempotency_key": "ai-off"})
        self.assertEqual(ai_off.status_code, 503)
        self.assertEqual(ai_off.data["code"], "ai_unavailable")

        draft_response = self.post("/api/onboarding/proposal/manual/", self.manual_payload())
        self.assertEqual(draft_response.status_code, 201, draft_response.data)
        self.assertFalse(WorkItem.objects.filter(workspace=self.workspace, okr_level=WorkItem.OKR_TASK).exists())
        draft = Draft.objects.get(pk=draft_response.data["draft_id"])
        self.assertEqual(draft.source, "manual")
        self.assertEqual(draft.kind, Draft.KIND_ONBOARDING)
        self.assertEqual(len(draft.payload["ops"]), 5)
        duplicate_draft = self.post(
            "/api/onboarding/proposal/manual/", self.manual_payload(key="manual-second-key")
        )
        self.assertEqual(duplicate_draft.status_code, 409)
        self.assertEqual(Draft.objects.filter(workspace=self.workspace, kind=Draft.KIND_ONBOARDING).count(), 1)

        applied = self.post(
            f"/api/drafts/{draft.pk}/apply/",
            {"accepted": draft.payload, "idempotency_key": "apply-manual-onboarding"},
        )
        self.assertEqual(applied.status_code, 201, applied.data)
        session = OnboardingSession.objects.get(pk=self.session_id)
        self.assertEqual(session.step, OnboardingSession.STEP_COMMITMENT)
        self.assertIsNone(session.proposal_draft_id)
        self.assertEqual(WorkItem.objects.filter(workspace=self.workspace, okr_level=WorkItem.OKR_TASK).count(), 3)

        today = self.client.get("/api/planning/today/")
        set_tenant(self.user.pk)
        self.assertEqual(today.status_code, 200, today.data)
        task_id = today.data["must_win"]["task"]["id"]
        self.assertEqual(today.data["primary_focus"]["objective"]["id"], str(focus.pk))
        with self.captureOnCommitCallbacks(execute=True):
            visible = self.post("/api/onboarding/first-must-win-visible/", {})
        self.assertEqual(visible.status_code, 200, visible.data)
        start = self.post(
            "/api/planning/commitments/start/",
            {"task_id": task_id, "date": today.data["date"], "source": "onboarding", "expected_commitment_id": None, "idempotency_key": "start-onboarding"},
        )
        self.assertEqual(start.status_code, 201, start.data)
        complete = self.post("/api/onboarding/complete/", {})
        self.assertEqual(complete.status_code, 200, complete.data)
        session.refresh_from_db()
        self.assertEqual(session.status, OnboardingSession.STATUS_COMPLETED)
        self.assertEqual(session.brain_dump, "")
        self.assertEqual(StrategicCommitment.objects.filter(workspace=self.workspace, source="onboarding").count(), 1)
        self.assertEqual(ProductEvent.objects.filter(workspace=self.workspace, event_name="first_must_win_visible").count(), 1)
        started_event = ProductEvent.objects.get(workspace=self.workspace, event_name="onboarding_started")
        visible_event = ProductEvent.objects.get(workspace=self.workspace, event_name="first_must_win_visible")
        self.assertGreaterEqual(visible_event.occurred_at, started_event.occurred_at)

    def test_existing_workspace_can_choose_existing_focus_without_duplicate_objective(self):
        self.focus.title = "ادامهٔ محصول"
        self.focus.save(update_fields=["title", "updated_at"])
        response = self.post(
            "/api/onboarding/focus/",
            {"objective_id": str(self.focus.pk), "idempotency_key": "existing-focus"},
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(WorkItem.objects.filter(workspace=self.workspace, okr_level=WorkItem.OKR_OBJECTIVE).count(), 1)
        self.assertEqual(PrimaryFocusAssignment.objects.filter(workspace=self.workspace, ended_at__isnull=True).count(), 1)

    def test_async_ai_job_is_resumable_private_and_returns_only_confirmed_draft(self):
        focus = self.configure_focus()
        self.assertEqual(self.submit_brain_dump().status_code, 200)
        WorkspaceFeatureFlag.objects.create(workspace=self.workspace, key="durable_proposals", enabled=True)
        started = self.post("/api/onboarding/proposal/", {"idempotency_key": "onboarding-ai"})
        self.assertEqual(started.status_code, 202, started.data)
        job = ProposalJob.objects.get(pk=started.data["job_id"])
        event = OutboxEvent.objects.get(aggregate_id=job.pk)
        self.assertEqual(event.event_type, "proposal_requested")
        self.assertEqual(set(event.payload), {"job_id", "workspace_id", "requested_by_id"})
        self.assertIn("brain_dump", job.input_data)
        self.assertNotIn("brain_dump", event.payload)

        proposal = {
            "action": "batch", "focus_id": str(focus.pk), "model": "gpt-6.1-terra",
            "reasoning_effort": "medium", "reasoning": "گروه‌بندی پیشنهادی",
            "ops": self.generated_ops(str(focus.pk)),
        }
        with patch("onboarding.proposals.propose_onboarding_hierarchy", return_value=proposal):
            state = process_attach_job(str(job.pk), str(self.workspace.pk), self.user.pk)
        self.assertEqual(state, "succeeded")
        job.refresh_from_db()
        session = OnboardingSession.objects.get(pk=self.session_id)
        self.assertEqual(job.input_data, {})
        self.assertIsNone(session.proposal_job_id)
        self.assertEqual(session.proposal_draft_id, job.result_draft_id)
        self.assertEqual(job.result_draft.kind, Draft.KIND_ONBOARDING)
        self.assertEqual(job.result_draft.provenance["provider"], "openai")
        self.assertFalse(WorkItem.objects.filter(workspace=self.workspace, okr_level=WorkItem.OKR_TASK).exists())

        status = self.client.get(f"/api/jobs/proposals/{job.pk}/")
        set_tenant(self.user.pk)
        self.assertEqual(status.status_code, 200, status.data)
        self.assertEqual(status.data["status"], ProposalJob.STATUS_SUCCEEDED)
        self.assertEqual(status.data["draft"]["kind"], Draft.KIND_ONBOARDING)
        self.assertTrue(status.data["draft"]["needs_confirm"])

    def test_rejecting_in_flight_proposal_prevents_draft_publication(self):
        focus = self.configure_focus()
        self.assertEqual(self.submit_brain_dump().status_code, 200)
        WorkspaceFeatureFlag.objects.create(workspace=self.workspace, key="durable_proposals", enabled=True)
        started = self.post("/api/onboarding/proposal/", {"idempotency_key": "onboarding-cancel"})
        self.assertEqual(started.status_code, 202, started.data)
        job = ProposalJob.objects.get(pk=started.data["job_id"])
        rejected = self.post("/api/onboarding/proposal/reject/", {})
        self.assertEqual(rejected.status_code, 200, rejected.data)
        proposal = {"action": "batch", "focus_id": str(focus.pk), "ops": self.generated_ops(str(focus.pk))}
        with patch("onboarding.proposals.propose_onboarding_hierarchy", return_value=proposal):
            state = process_attach_job(str(job.pk), str(self.workspace.pk), self.user.pk)
        job.refresh_from_db()
        self.assertEqual(state, ProposalJob.STATUS_FAILED)
        self.assertEqual(job.error_code, "proposal_rejected")
        self.assertFalse(Draft.objects.filter(workspace=self.workspace, kind=Draft.KIND_ONBOARDING).exists())

    def test_proposal_validator_rejects_bad_reference_partial_levels_and_forged_progress(self):
        valid = self.generated_ops(str(self.focus.pk))
        valid[2]["metric_current"] = 17
        with self.assertRaises(Exception):
            sanitize_onboarding_ops(valid, workspace=self.workspace, focus_id=str(self.focus.pk), brain_dump="الف\nب\nپ")
        bad_parent = self.generated_ops(str(self.focus.pk))
        bad_parent[1]["parent_id"] = str(self.user.pk)
        with self.assertRaises(Exception):
            sanitize_onboarding_ops(bad_parent, workspace=self.workspace, focus_id=str(self.focus.pk), brain_dump="الف\nب\nپ")
        partial = [{"op": "create", "temp_id": "kr", "okr_level": "key_result", "title": "نتیجه", "parent_id": str(self.focus.pk)}]
        with self.assertRaises(Exception):
            sanitize_onboarding_ops(partial, workspace=self.workspace, focus_id=str(self.focus.pk), brain_dump="الف\nب\nپ")

    def test_onboarding_draft_rejects_changed_source_revision_before_applying(self):
        focus = self.configure_focus()
        self.assertEqual(self.submit_brain_dump().status_code, 200)
        response = self.post("/api/onboarding/proposal/manual/", self.manual_payload())
        draft = Draft.objects.get(pk=response.data["draft_id"])
        focus.title = "هدف تغییرکرده"
        focus.save(update_fields=["title", "updated_at"])
        applied = self.post(
            f"/api/drafts/{draft.pk}/apply/",
            {"accepted": draft.payload, "idempotency_key": "stale-onboarding-draft"},
        )
        self.assertEqual(applied.status_code, 409, applied.data)
        self.assertEqual(applied.data["code"], "stale_revision")
        self.assertFalse(WorkItem.objects.filter(workspace=self.workspace, okr_level=WorkItem.OKR_TASK).exists())

    def test_explicit_skip_does_not_create_entities_and_clears_private_dump(self):
        self.configure_focus()
        self.submit_brain_dump()
        skipped = self.post("/api/onboarding/skip/", {})
        self.assertEqual(skipped.status_code, 200, skipped.data)
        session = OnboardingSession.objects.get(pk=self.session_id)
        self.assertEqual(session.status, OnboardingSession.STATUS_SKIPPED)
        self.assertEqual(session.brain_dump, "")
        self.assertFalse(WorkItem.objects.filter(workspace=self.workspace, okr_level=WorkItem.OKR_TASK).exists())
