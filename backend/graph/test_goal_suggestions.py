from django.contrib.auth import get_user_model
from rest_framework.test import APITestCase
from rest_framework_simplejwt.tokens import RefreshToken
from unittest.mock import patch

from analytics.models import WorkspaceFeatureFlag
from accounts.models import Profile
from .models import Draft, WorkItem, Workspace
from .goal_suggestions import propose_goal_suggestion
from .tests import TenantContextAPIClient, _set_test_tenant


class GoalSuggestionTests(APITestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="goal-suggest", email="goal-suggest@example.test", password="x")
        from django.utils import timezone
        Profile.objects.create(user=self.user, email_verified_at=timezone.now())
        _set_test_tenant(self.user.pk)
        self.ws = Workspace.objects.create(owner=self.user)
        WorkspaceFeatureFlag.objects.create(workspace=self.ws, key="goal_suggestions", enabled=True)
        self.client = TenantContextAPIClient()
        token = str(RefreshToken.for_user(self.user).access_token)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
        self.objective = WorkItem.objects.create(workspace=self.ws, title="رشد کسب و کار", okr_level=WorkItem.OKR_OBJECTIVE)
        self.kr = WorkItem.objects.create(workspace=self.ws, title="افزایش فروش", okr_level=WorkItem.OKR_KEY_RESULT, parent=self.objective)
        self.initiative = WorkItem.objects.create(workspace=self.ws, title="فروش آنلاین", okr_level=WorkItem.OKR_INITIATIVE, parent=self.kr)
        self.task = WorkItem.objects.create(workspace=self.ws, title="فروش آنلاین را بررسی کن", okr_level=WorkItem.OKR_TASK)

    def test_deterministic_suggestion_is_quiet_and_apply_is_strict(self):
        response = self.client.post(f"/api/items/{self.task.pk}/goal-suggestion/", {}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["status"], "ready", response.data)
        draft = Draft.objects.get(pk=response.data["draft_id"])
        self.assertIsNone(self.task.refresh_from_db())
        self.assertIsNone(WorkItem.objects.get(pk=self.task.pk).parent_id)
        bad = self.client.post(f"/api/drafts/{draft.pk}/apply/", {"accepted": {"action": "set_current", "item_id": str(self.task.pk), "metric_current": 3}}, format="json")
        self.assertEqual(bad.status_code, 409)
        good = self.client.post(f"/api/drafts/{draft.pk}/apply/", {"accepted": draft.payload}, format="json")
        self.assertEqual(good.status_code, 200)
        self.assertEqual(str(WorkItem.objects.get(pk=self.task.pk).parent_id), str(self.initiative.pk))

    def test_default_off_does_not_create_draft(self):
        WorkspaceFeatureFlag.objects.filter(workspace=self.ws, key="goal_suggestions").update(enabled=False)
        response = self.client.post(f"/api/items/{self.task.pk}/goal-suggestion/", {}, format="json")
        self.assertEqual(response.data["status"], "none")
        self.assertFalse(Draft.objects.filter(workspace=self.ws, kind=Draft.KIND_GOAL_SUGGESTION).exists())

    def test_rejection_suppresses_same_task_revision(self):
        response = self.client.post(f"/api/items/{self.task.pk}/goal-suggestion/", {}, format="json")
        draft_id = response.data["draft_id"]
        rejected = self.client.post(f"/api/drafts/{draft_id}/reject/", {}, format="json")
        self.assertEqual(rejected.status_code, 200)
        again = self.client.post(f"/api/items/{self.task.pk}/goal-suggestion/", {}, format="json")
        self.assertEqual(again.data["status"], "none")

    @patch("graph.attach_llm._extract_text", return_value='{"candidate_id": "bad", "confidence": 0.9, "reason": "x"}')
    @patch("graph.attach_llm._post")
    def test_provider_rejects_invented_ids_with_at_most_three_generations(self, post, _extract):
        post.return_value = {"output_text": "ignored"}
        with self.settings(OPENAI_API_KEY="test-key"):
            candidate, confidence, _reason = propose_goal_suggestion(self.task)
        self.assertIsNone(candidate)
        self.assertEqual(confidence, 0.0)
        self.assertEqual(post.call_count, 3)
        self.assertEqual(post.call_args.kwargs["timeout"], 12)

    def test_matching_uses_active_ancestry_titles(self):
        self.initiative.title = "برنامه عمومی"
        self.initiative.save(update_fields=["title", "updated_at"])
        self.task.title = "افزایش فروش را بررسی کن"
        self.task.save(update_fields=["title", "updated_at"])
        response = self.client.post(f"/api/items/{self.task.pk}/goal-suggestion/", {}, format="json")
        self.assertEqual(response.data["status"], "ready", response.data)
        self.assertEqual(response.data["parent_id"], str(self.initiative.pk))
