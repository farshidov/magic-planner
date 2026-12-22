from datetime import date, time
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from django.test import SimpleTestCase

from .policy import plan_daily_delivery_at


class PickedDailyTimeTests(SimpleTestCase):
    def test_morning_summary_rings_at_the_picked_time_inside_quiet_hours(self):
        profile = SimpleNamespace(timezone="Asia/Tehran", morning_digest_time=time(7, 0), night_summary_time=time(21, 0),
                                  quiet_start=time(22, 0), quiet_end=time(8, 0))
        planned = plan_daily_delivery_at(profile, date(2026, 12, 11), "morning_digest")
        self.assertEqual(planned.astimezone(ZoneInfo("Asia/Tehran")).time(), time(7, 0))
