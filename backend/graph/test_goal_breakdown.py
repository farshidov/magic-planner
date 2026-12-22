import json
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from rest_framework_simplejwt.tokens import RefreshToken

from accounts.models import Profile
from analytics.models import WorkspaceFeatureFlag

from .models import Draft, WorkItem, Workspace
from .tests import TenantContextAPIClient, _set_test_tenant


class GoalBreakdownTests(TestCase):
    def test_exhausted_invalid_proposal_is_code_blocked_even_in_shadow(self):
        with self.settings(OPENAI_API_KEY="test-key", DECISION_REGISTRY_SHADOW=True), patch("graph.goal_breakdown.complete_json", return_value='{"children":[]}'):
            response = self.client.post(f"/api/goal-breakdown/{self.objective.pk}/", {}, format="json")
        self.assertEqual(response.status_code, 200)
        draft = Draft.objects.get(pk=response.data["draft_id"])
        self.assertFalse(draft.validation["valid"])
        self.assertTrue(response.data["decision"]["code_blocked"])
        self.assertEqual(response.data["decision"]["attempt_count"], 3)
        refused = self.client.post(f"/api/drafts/{draft.pk}/apply/", {}, format="json")
        self.assertEqual(refused.status_code, 409)
        self.assertEqual(refused.data["code"], "decision_code_blocked")

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="goal-breakdown", email="goal-breakdown@example.test", password="x"
        )
        Profile.objects.create(user=self.user, email_verified_at=timezone.now())
        _set_test_tenant(self.user.pk)
        self.workspace = Workspace.objects.create(owner=self.user)
        WorkspaceFeatureFlag.objects.create(
            workspace=self.workspace, key="task_decomposition", enabled=True
        )
        self.client = TenantContextAPIClient()
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(self.user).access_token}"
        )
        self.objective = WorkItem.objects.create(
            workspace=self.workspace, title="رشد فروش", okr_level=WorkItem.OKR_OBJECTIVE
        )

    def test_goal_breakdown_is_a_draft_and_applies_one_legal_child_layer(self):
        response_body = {
            "reasoning": "هر نتیجه یک مسیر قابل سنجش برای رشد فروش است.",
            "children": [
                {"title": "افزایش مشتریان", "metric_target": 100, "metric_unit": "نفر"},
                {"title": "بهبود نرخ تبدیل", "metric_target": 20, "metric_unit": "%"},
            ],
        }
        with self.settings(OPENAI_API_KEY="test-key"), patch(
            "graph.goal_breakdown.complete_json", return_value=json.dumps(response_body)
        ):
            response = self.client.post(
                f"/api/goal-breakdown/{self.objective.pk}/",
                {"idempotency_key": "breakdown-1"},
                format="json",
            )
        self.assertEqual(response.status_code, 200, response.data)
        draft = Draft.objects.get(pk=response.data["draft_id"])
        self.assertEqual(draft.kind, Draft.KIND_GOAL_BREAKDOWN)
        self.assertFalse(self.objective.children.exists())
        accepted = {**draft.payload, "children": [{**draft.payload["children"][0], "title": "افزایش مشتریان وفادار"}, draft.payload["children"][1]]}
        applied = self.client.post(
            f"/api/drafts/{draft.pk}/apply/",
            {"accepted": accepted, "idempotency_key": "breakdown-apply-1"},
            format="json",
        )
        self.assertEqual(applied.status_code, 201, applied.data)
        children = list(self.objective.children.order_by("created_at"))
        self.assertEqual(len(children), 2)
        self.assertEqual({child.okr_level for child in children}, {WorkItem.OKR_KEY_RESULT})
        self.assertEqual(children[0].metric_current, 0)
        self.assertEqual(children[0].title, "افزایش مشتریان وفادار")

    def test_goal_breakdown_rejects_current_injection_and_stale_parent(self):
        response_body = {
            "reasoning": "دو نتیجهٔ روشن.",
            "children": [
                {"title": "نتیجه یک", "metric_target": 1, "metric_unit": "عدد"},
                {"title": "نتیجه دو", "metric_target": 2, "metric_unit": "عدد"},
            ],
        }
        with self.settings(OPENAI_API_KEY="test-key"), patch(
            "graph.goal_breakdown.complete_json", return_value=json.dumps(response_body)
        ):
            draft = Draft.objects.get(
                pk=self.client.post(
                    f"/api/goal-breakdown/{self.objective.pk}/", {}, format="json"
                ).data["draft_id"]
            )
        bad = {**draft.payload, "metric_current": 99}
        rejected = self.client.post(
            f"/api/drafts/{draft.pk}/apply/",
            {"accepted": bad, "idempotency_key": "breakdown-bad"},
            format="json",
        )
        self.assertEqual(rejected.status_code, 409)
        self.objective.title = "رشد فروش تازه"
        self.objective.save(update_fields=["title", "updated_at"])
        stale = self.client.post(
            f"/api/drafts/{draft.pk}/apply/",
            {"accepted": draft.payload, "idempotency_key": "breakdown-stale"},
            format="json",
        )
        self.assertEqual(stale.status_code, 409)
        self.assertFalse(self.objective.children.exists())

    def test_initiative_breakdown_creates_defaulted_tasks(self):
        kr = WorkItem.objects.create(
            workspace=self.workspace, title="فروش بیشتر", okr_level=WorkItem.OKR_KEY_RESULT, parent=self.objective
        )
        initiative = WorkItem.objects.create(
            workspace=self.workspace, title="کمپین فروش", okr_level=WorkItem.OKR_INITIATIVE, parent=kr
        )
        response_body = {"reasoning": "گام‌های اجرایی.", "children": [{"title": "تماس با مشتریان"}, {"title": "بازبینی پیام فروش"}]}
        with self.settings(OPENAI_API_KEY="test-key"), patch(
            "graph.goal_breakdown.complete_json", return_value=json.dumps(response_body)
        ):
            response = self.client.post(f"/api/goal-breakdown/{initiative.pk}/", {}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        draft = Draft.objects.get(pk=response.data["draft_id"])
        applied = self.client.post(
            f"/api/drafts/{draft.pk}/apply/",
            {"accepted": draft.payload, "idempotency_key": "breakdown-task-apply"},
            format="json",
        )
        self.assertEqual(applied.status_code, 201, applied.data)
        tasks = list(initiative.children.order_by("created_at"))
        self.assertEqual([task.okr_level for task in tasks], [WorkItem.OKR_TASK, WorkItem.OKR_TASK])
        self.assertTrue(all(task.importance == 1 and task.urgency == 1 for task in tasks))

    def test_feature_off_and_missing_provider_fail_closed(self):
        WorkspaceFeatureFlag.objects.filter(workspace=self.workspace, key="task_decomposition").update(enabled=False)
        off = self.client.post(f"/api/goal-breakdown/{self.objective.pk}/", {}, format="json")
        self.assertEqual(off.status_code, 404)
        WorkspaceFeatureFlag.objects.filter(workspace=self.workspace, key="task_decomposition").update(enabled=True)
        with self.settings(OPENAI_API_KEY=""):
            missing = self.client.post(f"/api/goal-breakdown/{self.objective.pk}/", {}, format="json")
        self.assertEqual(missing.status_code, 503)

