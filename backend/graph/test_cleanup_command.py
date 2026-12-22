from io import StringIO

from django.core.management import call_command
from django.test import TestCase


class CleanupExpiredCommandTests(TestCase):
    """The daily retention cron runs this command; it must at least run (it used to crash on import)."""

    def test_command_runs_and_reports(self):
        out = StringIO()
        call_command("cleanup_expired", stdout=out)
        self.assertIn("personal_interviews=", out.getvalue())
