"""List endpoints must cost a fixed number of queries, whatever the workspace size."""
from datetime import timedelta

from workgraph.testing import bind_fixture_owner
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from accounts.models import Profile
from graph.dates import local_today
from graph.models import WorkItem, WorkItemContext, Workspace
from graph.serializers import WorkItemSerializer
from personal_context.models import PersonalContext
from planning.models import TaskSchedule


class ListQueryCountTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="query-count")
        Profile.objects.update_or_create(user=self.user, defaults={"email_verified_at": timezone.now()})
        bind_fixture_owner(self.user)
        self.ws = Workspace.objects.create(owner=self.user)
        self.client = APIClient()
        # A real bearer token, so TenantRlsMiddleware sees the user (force_authenticate
        # bypasses it and FORCE RLS would reject the request's writes on Postgres).
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {AccessToken.for_user(self.user)}")
        self.today = local_today()
        self.tight = PersonalContext.objects.create(workspace=self.ws, kind="area", label="کار", weekly_capacity_minutes=60)
        self.roomy = PersonalContext.objects.create(workspace=self.ws, kind="area", label="خانه", weekly_capacity_minutes=10_000)
        self.tag = PersonalContext.objects.create(workspace=self.ws, kind="role", label="پدر")
        self.counter = 0

    def fixture_writes(self):
        # The middleware clears the RLS settings after each request; fixture rows are
        # written as the management/staff context, like migrations and shell.
        if connection.vendor == "postgresql":
            with connection.cursor() as cur:
                cur.execute("SELECT set_config('app.is_staff', '1', false)")

    def add_items(self, count):
        self.fixture_writes()
        objective = WorkItem.objects.create(workspace=self.ws, title=f"هدف {self.counter}", okr_level="objective")
        kr = WorkItem.objects.create(workspace=self.ws, title="نتیجه", okr_level="key_result", parent=objective, metric_target=10)
        initiative = WorkItem.objects.create(workspace=self.ws, title="ابتکار", okr_level="initiative", parent=kr)
        for i in range(count):
            self.counter += 1
            item = WorkItem.objects.create(
                workspace=self.ws,
                title=f"کار {self.counter}",
                okr_level="task",
                parent=initiative if i % 2 else None,
                status="in_progress",
                due_on=self.today - timedelta(days=i % 3),
                estimated_minutes=45,
                primary_context=[self.tight, self.roomy, None][i % 3],
            )
            if i % 2 == 0:
                TaskSchedule.objects.create(workspace=self.ws, work_item=item, planned_on=self.today + timedelta(days=i % 9))
            if i % 4 == 0:
                WorkItemContext.objects.create(workspace=self.ws, work_item=item, context=self.tag)

    def count(self, path):
        self.client.get(path)  # first touch installs the default pack
        with CaptureQueriesContext(connection) as ctx:
            response = self.client.get(path)
        self.assertEqual(response.status_code, 200)
        return len(ctx.captured_queries)

    def test_items_and_today_query_count_does_not_grow_with_items(self):
        self.add_items(6)
        small = {path: self.count(path) for path in ("/api/items/", "/api/today/")}
        self.add_items(60)
        large = {path: self.count(path) for path in ("/api/items/", "/api/today/")}
        self.assertEqual(small, large)
        for path, queries in large.items():
            # The equality above is the real guard. This cap only catches a big jump in
            # fixed per-request cost (auth, RLS set_config, usage meter): ~19 on Postgres.
            self.assertLessEqual(queries, 24, path)

    def test_list_output_matches_single_item_output(self):
        self.add_items(24)
        listed = {row["id"]: row for row in self.client.get("/api/items/").json()}
        fields = ("planned_on", "schedule_start_time", "schedule_duration_minutes", "remind_basis", "related_context_ids", "capacity_warning", "parent_title")
        warned = 0
        self.fixture_writes()
        for item in WorkItem.objects.filter(workspace=self.ws):
            single = WorkItemSerializer(item, context={"workspace": self.ws}).data
            row = listed[str(item.pk)]
            for field in fields:
                self.assertEqual(
                    [str(v) for v in row[field]] if field == "related_context_ids" else row[field],
                    [str(v) for v in single[field]] if field == "related_context_ids" else single[field],
                    f"{field} differs for {item.title}",
                )
            warned += bool(row["capacity_warning"])
        # The fixture puts more than 60 planned minutes in the tight context's week.
        self.assertGreater(warned, 0)
