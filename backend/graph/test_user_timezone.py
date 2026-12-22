"""Every user's dates and clock follow their own Profile.timezone (default Asia/Tehran)."""
from datetime import date, datetime, timezone as dt_timezone
from unittest.mock import patch

from workgraph.testing import bind_fixture_owner
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from accounts.models import Profile
from graph.dates import local_clock_context, local_today, user_timezone, zone_name_for_user
from graph.models import WorkItem, Workspace
from planning.task_schedules import save_task_schedule

# 2026-01-01 02:00 UTC: still Dec 31 in Los Angeles, already Jan 1 in Tehran and Tokyo.
UTC_NOW = datetime(2026, 1, 1, 2, 0, tzinfo=dt_timezone.utc)


class UserTimezoneTests(TestCase):
    def make_user(self, name, zone=None):
        user = get_user_model().objects.create_user(username=name)
        defaults = {"email_verified_at": timezone.now()}
        if zone:
            defaults["timezone"] = zone
        Profile.objects.update_or_create(user=user, defaults=defaults)
        return get_user_model().objects.select_related("profile").get(pk=user.pk)

    def test_default_zone_is_tehran(self):
        self.assertEqual(zone_name_for_user(self.make_user("tz-default")), "Asia/Tehran")

    def test_invalid_or_missing_zone_falls_back(self):
        user = self.make_user("tz-bad", "Mars/Olympus")
        self.assertEqual(zone_name_for_user(user), "Asia/Tehran")
        bare = get_user_model().objects.create_user(username="tz-none")
        Profile.objects.filter(user=bare).delete()
        bare = get_user_model().objects.get(pk=bare.pk)
        self.assertEqual(zone_name_for_user(bare), "Asia/Tehran")

    def test_background_work_uses_each_users_today(self):
        la, tokyo = self.make_user("tz-la", "America/Los_Angeles"), self.make_user("tz-tokyo", "Asia/Tokyo")
        with patch("django.utils.timezone.now", return_value=UTC_NOW):
            with user_timezone(la):
                self.assertEqual(local_today(), date(2025, 12, 31))
            with user_timezone(tokyo):
                self.assertEqual(local_today(), date(2026, 1, 1))

    def test_clock_context_for_prompts(self):
        user = self.make_user("tz-clock", "America/New_York")
        with patch("django.utils.timezone.now", return_value=UTC_NOW), user_timezone(user):
            clock = local_clock_context()
        self.assertEqual(clock["timezone"], "America/New_York")
        self.assertEqual(clock["utc_offset"], "-05:00")
        self.assertEqual(clock["local_time"], "21:00")
        self.assertEqual(clock["today"], "2025-12-31")

    def test_task_schedule_records_owner_zone(self):
        user = self.make_user("tz-schedule", "Europe/Berlin")
        bind_fixture_owner(user)
        ws = Workspace.objects.create(owner=user)
        item = WorkItem.objects.create(workspace=ws, title="کار", okr_level=WorkItem.OKR_TASK)
        schedule = save_task_schedule(item, {"planned_on": date(2026, 1, 5)})
        self.assertEqual(schedule.timezone_name, "Europe/Berlin")
