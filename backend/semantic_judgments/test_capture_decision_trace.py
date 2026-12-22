import json
from datetime import date
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from rest_framework_simplejwt.tokens import AccessToken

from accounts.models import Profile
from graph.models import Draft, Workspace
from graph.tests import _set_test_tenant

from .models import DecisionAttempt


class CaptureDecisionTraceTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="capture-decision-trace")
        Profile.objects.create(user=self.user, email_verified_at=timezone.now())
        _set_test_tenant(self.user.pk)
        self.workspace = Workspace.objects.create(owner=self.user)
        self.client.defaults["HTTP_AUTHORIZATION"] = "Bearer " + str(AccessToken.for_user(self.user))

    @patch("graph.services.local_today", return_value=date(2026, 11, 14))
    def test_capture_records_code_resolved_date_and_replays_without_duplicate(self, unused_today):
        body = {"title": "فردا به علی زنگ بزن", "due_on": "2026-11-20", "idempotency_key": "date-trace",
                "code_facts": {"due_on": "1900-01-01", "token": "secret"}}
        for unused in range(2):
            response = self.client.post("/api/capture/", data=json.dumps(body), content_type="application/json")
            self.assertEqual(response.status_code, 200, response.content)
            self.assertEqual(response.json()["proposal"]["due_on"], "2026-11-15")
        _set_test_tenant(self.user.pk)
        self.assertEqual(Draft.objects.filter(workspace=self.workspace).count(), 1)
        attempt = DecisionAttempt.objects.get(workspace=self.workspace, decision_key="capture.request")
        self.assertEqual(attempt.candidate["due_on"], "2026-11-20")
        self.assertEqual(attempt.candidate["code_facts"], {"due_on": "2026-11-15", "date_source": "text"})
        self.assertIn("capture.text_date", attempt.candidate["decision_keys"])
        self.assertNotIn("secret", json.dumps(attempt.candidate))
        self.assertEqual(self.workspace.items.filter(okr_level="task").count(), 0)
