from datetime import datetime, timedelta

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase
from django.utils import timezone
from rest_framework_simplejwt.tokens import AccessToken

from accounts.models import Profile
from graph.dates import local_today, user_timezone
from graph.models import KeyResultReading, WorkItem, Workspace
from graph.stats import week_summary
from jobs.services import database_context
from workgraph.testing import FixtureAPIClient, bind_fixture_owner


class WeeklyKeyResultTests(TestCase):
    def setUp(self):
        owner = get_user_model().objects.create_user(username="kr-owner")
        Profile.objects.create(user=owner, email_verified_at=timezone.now(), timezone="Pacific/Auckland")
        bind_fixture_owner(owner)
        self.enterContext(user_timezone(owner))
        self.ws = Workspace.objects.create(owner=owner)
        self.today = local_today()
        start = self.today - timedelta(days=(self.today.weekday() + 2) % 7)
        self.boundary = timezone.make_aware(datetime.combine(start, datetime.min.time()))
        self.client = FixtureAPIClient()
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {AccessToken.for_user(owner)}")

    def kr(self):
        return WorkItem.objects.create(workspace=self.ws, okr_level="key_result", title="KR", metric_current=2,
                                       metric_target=10, metric_unit="calls", status="in_progress")

    def growth(self):
        return week_summary(self.ws, self.today)["kr_improved"]

    def test_last_before_saturday_and_latest_confirmed_count_once(self):
        kr = self.kr()
        self.assertIsNone(self.growth())
        kr.metric_readings.update(recorded_at=self.boundary - timedelta(seconds=1))
        self.assertEqual(self.growth(), 0)
        for value in (8, 4):
            response = self.client.post(f"/api/items/{kr.pk}/current/", {"metric_current": value}, format="json")
            self.assertEqual(response.status_code, 200)
        self.assertEqual(self.growth(), 1)
        kr.refresh_from_db()
        kr.title = "Renamed"
        kr.save(update_fields=["title"])
        self.assertEqual(kr.metric_readings.count(), 3)
        kr.metric_current = 1
        kr.save(update_fields=["metric_current"])
        self.assertEqual(self.growth(), 0)
        kr.metric_unit = "customers"
        kr.save(update_fields=["metric_unit"])
        self.assertIsNone(self.growth())

    def test_no_assumed_history_or_cross_tenant_readings(self):
        kr = self.kr()
        kr.metric_readings.update(recorded_at=self.boundary)
        self.assertIsNone(self.growth())
        if connection.vendor == "postgresql":
            with database_context():
                self.assertFalse(KeyResultReading.objects.filter(item=kr).exists())
        kr.metric_readings.update(recorded_at=self.boundary - timedelta(days=1))
        WorkItem.objects.filter(pk=kr.pk).update(status="dropped")
        self.assertIsNone(self.growth())
