import json
from datetime import timedelta
from io import StringIO

from django.contrib.auth import get_user_model
from django.core.management import call_command, CommandError
from django.test import TestCase
from django.utils import timezone

from graph.models import Workspace, Draft
from jobs.services import database_context


class PilotReportTests(TestCase):
    def test_scoped_content_free_cohort_and_unknown_denominators(self):
        now = timezone.now()
        with database_context(staff=True):
            user = get_user_model().objects.create_user(username="pilot")
            other = get_user_model().objects.create_user(username="other")
            workspace = Workspace.objects.create(owner=user)
            foreign = Workspace.objects.create(owner=other)
            for ws in (workspace, foreign):
                Draft.objects.create(workspace=ws, kind="capture", payload={"title": "SECRET TITLE"}, expires_at=now + timedelta(hours=1))
        def report(start, end):
            output = StringIO()
            call_command("pilot_report", workspace=workspace.pk, start=start.isoformat(), end=end.isoformat(), stdout=output)
            self.assertNotIn("SECRET TITLE", output.getvalue())
            return json.loads(output.getvalue())
        result = report(now - timedelta(minutes=1), now + timedelta(minutes=1))
        self.assertEqual(result["capture_drafts"], 1)
        self.assertEqual(result["capture_apply_ratio"], 0)
        empty = report(now - timedelta(days=2), now - timedelta(days=1))
        self.assertIsNone(empty["capture_apply_ratio"])
        with self.assertRaises(CommandError):
            call_command("pilot_report", workspace=workspace.pk, start="2026-11-13T00:00:00", end=now.isoformat())
