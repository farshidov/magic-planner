from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIRequestFactory, force_authenticate

from accounts.models import Profile
from graph.models import Workspace
from graph.tests import _set_test_tenant
from .catalog import CATALOG
from .models import DecisionAttempt, DecisionSignal
from .views import attempts, calibration, catalog, signals, notification_report


class DecisionVisibilityTests(TestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        self.user = get_user_model().objects.create_user(username="catalog-user")
        _set_test_tenant(self.user.pk)
        Profile.objects.create(user=self.user, email_verified_at=timezone.now())
        self.workspace = Workspace.objects.create(owner=self.user)
        other = get_user_model().objects.create_user(username="catalog-other")
        _set_test_tenant(other.pk)
        other_workspace = Workspace.objects.create(owner=other)
        DecisionAttempt.objects.create(workspace=other_workspace, requested_by=other, decision_key="other")
        DecisionSignal.objects.create(workspace=other_workspace, user=other, decision_key="other", source="observed")
        _set_test_tenant(self.user.pk)
        self.own = DecisionAttempt.objects.create(
            workspace=self.workspace, requested_by=self.user, decision_key="goal_breakdown",
            state_snapshot={"options": ["one"], "secret": "private"}, candidate={"title": "private"},
            answers={"choice": {"confidence": 0.8}}, gate={"reason": "needs_user"},
        )
        DecisionSignal.objects.create(workspace=self.workspace, user=self.user, decision_key="goal_breakdown", source="observed")

    def get(self, view, query="", user=None):
        request = self.factory.get("/decisions/" + query)
        if user is not False:
            force_authenticate(request, user=user or self.user)
        return view(request)

    def test_inventory_has_unique_keys_and_protected_authority(self):
        response = self.get(catalog)
        self.assertEqual(response.status_code, 200)
        by_key = {row["key"]: row for row in CATALOG}
        self.assertEqual(len(by_key), len(CATALOG))
        self.assertEqual(by_key["kr.current"]["authority"], "user_confirmed_current")
        self.assertTrue(by_key["proposal.hierarchy_attach"]["requires_confirmation"])
        self.assertEqual(by_key["today.rank"]["authority"], "code_only")

    def test_attempts_are_scoped_and_raw_is_opt_in(self):
        response = self.get(attempts)
        self.assertEqual(response.data["count"], 1)
        row = response.data["results"][0]
        self.assertNotIn("state_snapshot", row)
        self.assertNotIn("candidate", row)
        self.assertEqual(row["confidence"], 0.8)
        self.assertEqual(row["options"], ["one"])
        self.assertEqual(self.get(attempts, "?raw=1").data["results"][0]["candidate"], {"title": "private"})
        self.assertEqual(self.get(attempts, "?draft_id=invalid").status_code, 400)
        self.assertEqual(self.get(attempts, "?limit=bad").status_code, 400)

    def test_signals_and_calibration_are_scoped(self):
        self.assertEqual(self.get(signals).data["count"], 1)
        self.assertEqual(self.get(calibration).data["results"][0]["count"], 1)
        self.assertEqual(self.get(attempts, user=False).status_code, 401)

    def test_calibration_summarizes_only_scoped_recent_evidence(self):
        self.own.jev_model = "jev-test"
        self.own.elapsed_ms = 500
        self.own.user_action = "edit"
        self.own.save()
        data = self.get(calibration).data
        self.assertEqual(data["summary"]["attempt_count"], 1)
        self.assertEqual(data["summary"]["confidence_bins"]["0.8-1.0"], 1)
        self.assertEqual(data["summary"]["outcomes"]["edit"], 1)
        self.assertEqual(data["summary"]["latency_ms"]["mean"], 500)

    def test_notification_report_validates_only_explicit_outcomes(self):
        request = self.factory.post("/decisions/notification-report/", {"kind": "permission", "result": "granted"}, format="json")
        force_authenticate(request, user=self.user)
        self.assertEqual(notification_report(request).status_code, 202)
        request = self.factory.post("/decisions/notification-report/", {"kind": "permission", "result": "unknown"}, format="json")
        force_authenticate(request, user=self.user)
        self.assertEqual(notification_report(request).status_code, 400)

    @override_settings(DECISION_REGISTRY_ENABLED=False)
    def test_disabled_notification_report_and_historical_read(self):
        request = self.factory.post("/decisions/notification-report/", {"kind": "test", "result": "shown"}, format="json")
        force_authenticate(request, user=self.user)
        self.assertEqual(notification_report(request).status_code, 404)
        self.assertEqual(self.get(attempts).status_code, 200)
