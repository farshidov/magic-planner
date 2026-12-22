import json
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.http import JsonResponse
from django.conf import settings
from django.test import RequestFactory, TestCase, override_settings
from django.utils import timezone
from rest_framework_simplejwt.tokens import AccessToken

from accounts.models import Profile
from graph.models import Workspace
from graph.tests import _set_test_tenant
from .audit import ProductDecisionAuditMiddleware
from .models import DecisionAttempt, DecisionSignal
from .catalog import CATALOG


class ProductAuditTests(TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.user = get_user_model().objects.create_user(username="audit-user")
        _set_test_tenant(self.user.pk)
        self.workspace = Workspace.objects.create(owner=self.user)

    def call(self, path="/api/capture/", data=None, status=201, user=None, key=None):
        request = self.factory.post(path, data=json.dumps(data or {}), content_type="application/json", **({"HTTP_IDEMPOTENCY_KEY": key} if key else {}))
        request._workgraph_user = user or self.user
        return ProductDecisionAuditMiddleware(lambda request: JsonResponse({}, status=status))(request)

    def test_success_and_secret_exclusion(self):
        self.call(data={"title": "کار فردا", "due_on": "2026-11-15", "token": "secret", "audio": "private"})
        attempt = DecisionAttempt.objects.get()
        self.assertEqual(attempt.actor, "user")
        self.assertEqual(attempt.candidate["title"], "کار فردا")
        self.assertNotIn("secret", json.dumps(attempt.state_snapshot))
        self.assertNotIn("audio", attempt.candidate)
        self.assertEqual(DecisionSignal.objects.get().kind, "outcome")
        self.assertEqual(DecisionSignal.objects.get().status, "proposed")

    def test_capture_maps_explicit_date_and_work_fields(self):
        self.call(data={"title": "کار", "due_on": "2026-11-15", "remind_time": "09:00"})
        keys = DecisionAttempt.objects.get().candidate["decision_keys"]
        self.assertIn("capture.date", keys)
        self.assertIn("work.remind_time", keys)
        self.assertNotIn("capture.text_date", keys)

    def test_new_routes_capture_only_bounded_action_fields(self):
        paths = [
            ("/api/onboarding/proposal/manual/", {"key_result": "result", "initiative": "step", "token": "secret"}, "proposal.onboarding_hierarchy"),
            ("/api/onboarding/proposal/reject/", {}, "onboarding.progress"),
            ("/api/execution/decompositions/continue/", {"task_id": "123", "evidence_id": "456"}, "proposal.task_decomposition"),
            ("/api/planning/schedule/proposals/12345678-1234-1234-1234-123456789abc/confirm/", {"items": [{"task_id": "123", "date": "2026-11-15", "token": "secret"}]}, "planning.weekly"),
            ("/api/planning/weekly-adjustments/drafts/", {"adjustments": [{"task_id": "123", "date": "2026-11-15", "token": "secret"}]}, "weekly.adjustment_edit"),
            ("/api/planning/experiments/drafts/", {"hypothesis": "test hypothesis", "actions": [{"work_item_id": "123", "role": "action", "token": "secret"}]}, "experiment.select"),
        ]
        for path, payload, decision in paths:
            with self.subTest(path=path):
                self.call(path=path, data=payload)
                candidate = DecisionAttempt.objects.latest("created_at").candidate
                self.assertEqual(DecisionAttempt.objects.latest("created_at").decision_key, decision)
                self.assertNotIn("secret", json.dumps(candidate))
                for name in ("items", "adjustments", "actions"):
                    if name in payload:
                        self.assertEqual(len(candidate[name]), 1)

    def test_rejected_and_excluded_routes(self):
        self.call(data={"title": "invalid"}, status=400)
        self.call(path="/api/auth/login/", data={"title": "secret"})
        self.call(path="/api/billing/checkout/", data={"title": "secret"})
        self.assertFalse(DecisionAttempt.objects.exists())

    def test_observation_failure_does_not_block_product(self):
        with patch("semantic_judgments.audit._submitted", side_effect=RuntimeError("audit failed")):
            response = self.call(data={"title": "کار"})
        self.assertEqual(response.status_code, 201)
        self.assertFalse(DecisionAttempt.objects.exists())

    def test_idempotency_and_workspace_scope(self):
        self.call(data={"title": "same"}, key="retry")
        self.call(data={"title": "same"}, key="retry")
        other = get_user_model().objects.create_user(username="audit-other")
        _set_test_tenant(other.pk)
        other_workspace = Workspace.objects.create(owner=other)
        self.call(data={"title": "same"}, key="retry", user=other)
        self.assertEqual(DecisionAttempt.objects.filter(workspace=other_workspace).count(), 1)
        _set_test_tenant(self.user.pk)
        self.assertEqual(DecisionAttempt.objects.filter(workspace=self.workspace).count(), 1)
        self.assertEqual(DecisionSignal.objects.filter(workspace=self.workspace).count(), 1)

    def test_body_idempotency_key(self):
        self.call(data={"title": "same", "idempotency_key": "body-retry"})
        self.call(data={"title": "same", "idempotency_key": "body-retry"})
        self.assertEqual(DecisionAttempt.objects.count(), 1)

    @override_settings(DECISION_REGISTRY_ENABLED=False)
    def test_disabled_registry_does_not_record(self):
        self.call(data={"title": "test"})
        self.assertFalse(DecisionAttempt.objects.exists())

    def test_profile_only_product_fields_and_deletion_subject(self):
        request = self.factory.patch("/api/auth/me/", data=json.dumps({"quiet_start": "22:30", "email": "secret@example.test"}), content_type="application/json")
        request._workgraph_user = self.user
        ProductDecisionAuditMiddleware(lambda request: JsonResponse({}))(request)
        attempt = DecisionAttempt.objects.get()
        self.assertEqual(attempt.candidate["quiet_start"], "22:30")
        self.assertNotIn("email", attempt.candidate)
        item_id = "9c9d5ea6-37cb-4337-9162-76161898cc89"
        request = self.factory.delete(f"/api/items/{item_id}/")
        request._workgraph_user = self.user
        ProductDecisionAuditMiddleware(lambda request: JsonResponse({}, status=204))(request)
        self.assertEqual(str(DecisionAttempt.objects.get(decision_key="work.delete").subject_id), item_id)

    def test_schedule_windows_are_bounded_and_whitelisted(self):
        request = self.factory.put("/api/planning/schedule/preferences/", data=json.dumps({
            "working_windows": [{"weekday": 1, "start": "09:00", "end": "12:00", "secret": "x"}],
            "protected_windows": [{"weekday": 2, "start": "10:00", "end": "11:00"}],
            "minimum_focus_minutes": 30, "weekly_focus_days": 3,
        }), content_type="application/json")
        request._workgraph_user = self.user
        ProductDecisionAuditMiddleware(lambda request: JsonResponse({}))(request)
        candidate = DecisionAttempt.objects.get().candidate
        self.assertEqual(candidate["working_windows"][0], {"weekday": 1, "start": "09:00", "end": "12:00"})
        self.assertEqual(len(candidate["protected_windows"]), 1)

    def test_offline_cases_cover_inventory(self):
        fixtures = json.loads(Path(__file__).with_name("fixtures_decisions.json").read_text())
        self.assertEqual({case["key"] for case in fixtures["cases"]}, {row["key"] for row in CATALOG})

    def test_actual_item_patch_and_delete_record_fields(self):
        Profile.objects.create(user=self.user, email_verified_at=timezone.now())
        middleware = list(settings.MIDDLEWARE)
        position = middleware.index("accounts.middleware.TenantRlsMiddleware") + 1
        if "semantic_judgments.audit.ProductDecisionAuditMiddleware" not in middleware:
            middleware.insert(position, "semantic_judgments.audit.ProductDecisionAuditMiddleware")
        from graph.models import WorkItem
        item = WorkItem.objects.create(workspace=self.workspace, title="before", okr_level="task")
        with override_settings(MIDDLEWARE=middleware):
            self.client.defaults["HTTP_AUTHORIZATION"] = "Bearer " + str(AccessToken.for_user(self.user))
            response = self.client.patch(f"/api/items/{item.pk}/", data=json.dumps({"title": "after", "defer_on": "2026-11-16"}), content_type="application/json")
            self.assertEqual(response.status_code, 200, response.content)
            _set_test_tenant(self.user.pk)
            attempt = DecisionAttempt.objects.get()
            self.assertEqual(attempt.candidate["defer_on"], "2026-11-16")
            self.assertIn("work.defer", attempt.candidate["decision_keys"])
            response = self.client.delete(f"/api/items/{item.pk}/")
            self.assertEqual(response.status_code, 200)
            _set_test_tenant(self.user.pk)
            self.assertTrue(DecisionAttempt.objects.filter(decision_key="work.delete").exists())

    def test_real_notification_report_audits_only_submitted_valid_outcome(self):
        Profile.objects.create(user=self.user, email_verified_at=timezone.now())
        middleware = list(settings.MIDDLEWARE)
        position = middleware.index("accounts.middleware.TenantRlsMiddleware") + 1
        if "semantic_judgments.audit.ProductDecisionAuditMiddleware" not in middleware:
            middleware.insert(position, "semantic_judgments.audit.ProductDecisionAuditMiddleware")
        with override_settings(MIDDLEWARE=middleware, DECISION_REGISTRY_ENABLED=True):
            self.client.defaults["HTTP_AUTHORIZATION"] = "Bearer " + str(AccessToken.for_user(self.user))
            response = self.client.post("/api/decisions/notification-report/", data=json.dumps({"kind": "permission", "result": "denied", "token": "secret"}), content_type="application/json")
            self.assertEqual(response.status_code, 202)
            _set_test_tenant(self.user.pk)
            attempt = DecisionAttempt.objects.get()
            self.assertEqual(attempt.candidate["result"], "denied")
            self.assertNotIn("token", attempt.candidate)
            response = self.client.post("/api/decisions/notification-report/", data=json.dumps({"kind": "permission", "result": "invented"}), content_type="application/json")
            self.assertEqual(response.status_code, 400)
            _set_test_tenant(self.user.pk)
            self.assertEqual(DecisionAttempt.objects.count(), 1)

    def test_real_decomposition_preference_records_only_successful_choice(self):
        from analytics.models import WorkspaceFeatureFlag
        Profile.objects.create(user=self.user, email_verified_at=timezone.now())
        WorkspaceFeatureFlag.objects.create(workspace=self.workspace, key="task_decomposition", enabled=True)
        middleware = list(settings.MIDDLEWARE)
        if "semantic_judgments.audit.ProductDecisionAuditMiddleware" not in middleware:
            middleware.insert(middleware.index("accounts.middleware.TenantRlsMiddleware") + 1, "semantic_judgments.audit.ProductDecisionAuditMiddleware")
        with override_settings(MIDDLEWARE=middleware, DECISION_REGISTRY_ENABLED=True):
            self.client.defaults["HTTP_AUTHORIZATION"] = "Bearer " + str(AccessToken.for_user(self.user))
            response = self.client.put("/api/execution/decompositions/settings/", data=json.dumps({"partly_threshold": 3, "token": "secret"}), content_type="application/json")
            self.assertEqual(response.status_code, 200, response.content)
            _set_test_tenant(self.user.pk)
            attempt = DecisionAttempt.objects.get()
            self.assertEqual(attempt.candidate["partly_threshold"], 3)
            self.assertNotIn("token", attempt.candidate)
            response = self.client.put("/api/execution/decompositions/settings/", data=json.dumps({"partly_threshold": 99}), content_type="application/json")
            self.assertEqual(response.status_code, 400)
            _set_test_tenant(self.user.pk)
            self.assertEqual(DecisionAttempt.objects.count(), 1)

    def test_draft_action_kind_and_nested_acceptance_are_scoped(self):
        from datetime import timedelta
        from graph.models import Draft
        draft = Draft.objects.create(workspace=self.workspace, kind=Draft.KIND_WEEKLY_ADJUSTMENT,
                                     payload={}, expires_at=timezone.now() + timedelta(minutes=10))
        self.call(path=f"/api/drafts/{draft.pk}/apply/", data={"accepted": {"action": "apply_weekly_adjustments", "adjustments": [{"date": "2026-11-15", "task_id": "123", "token": "secret"}], "token": "secret"}})
        attempt = DecisionAttempt.objects.get()
        self.assertEqual(attempt.decision_key, "weekly.adjustment_accept")
        self.assertEqual(attempt.candidate["accepted"]["adjustments"][0]["task_id"], "123")
        self.assertIn("weekly.adjustment_edit", attempt.candidate["decision_keys"])
        self.assertNotIn("secret", json.dumps(attempt.candidate))

    def test_experiment_fields_map_to_catalog_keys(self):
        self.call(path="/api/planning/experiments/drafts/", data={"hypothesis": "if we act", "success_signal_text": "a signal", "review_at": "2026-11-20T10:00:00Z", "actions": [{"work_item_id": "123", "role": "action"}]})
        self.assertTrue({"experiment.hypothesis", "experiment.signal", "experiment.actions", "experiment.review"}.issubset(DecisionAttempt.objects.get().candidate["decision_keys"]))
