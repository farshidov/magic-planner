"""Concurrent requests use separate database connections with the normal tenant middleware."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest import skipUnless

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection, connections
from django.test import TransactionTestCase
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from accounts.models import Profile
from graph.dates import local_today, user_timezone
from graph.models import WorkItem, Workspace
from jobs.services import database_context


@skipUnless(connection.vendor == "postgresql", "Requires PostgreSQL row locks and RLS")
class RoutineConcurrencyTests(TransactionTestCase):
    def setUp(self):
        cache.clear()
        self.owner = get_user_model().objects.create_user(username="routine-owner")
        Profile.objects.create(user=self.owner, email_verified_at=timezone.now())
        self.token = str(AccessToken.for_user(self.owner))
        with database_context(user_id=self.owner.pk), user_timezone(self.owner):
            self.today = local_today()
            ws = Workspace.objects.create(owner=self.owner)
            self.project = WorkItem.objects.create(
                workspace=ws, title="Project", okr_level="initiative", status="in_progress",
            )
            self.task = WorkItem.objects.create(
                workspace=ws, parent=self.project, title="Routine", okr_level="task", status="in_progress",
                recurrence="daily", due_on=self.today - timedelta(days=2),
            )
        self.path = f"/api/items/{self.project.pk}/"

    def client_for(self, token):
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
        return client

    def race(self, changes):
        barrier = Barrier(2)

        def submit(_):
            try:
                client = self.client_for(self.token)
                barrier.wait(timeout=10)
                return client.patch(self.path, changes, format="json")
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(submit, range(2)))
        self.assertEqual(sorted(r.status_code for r in responses), [200, 409])
        return next(r.data for r in responses if r.status_code == 200)

    def test_only_one_close_then_only_one_undo_can_win(self):
        done = self.race({"status": "done", "expected_revision": self.project.revision})
        self.assertEqual(done["stopped_routines"], [str(self.task.pk)])
        self.race({"status": "in_progress", "closure_undo_token": done["closure_undo_token"]})
        with database_context(user_id=self.owner.pk):
            self.task.refresh_from_db()
            self.assertEqual((self.task.status, self.task.recurrence), ("in_progress", "daily"))
            self.assertEqual(self.task.due_on, self.today - timedelta(days=2))

    def test_foreign_owner_cannot_resume_and_concurrent_reopen_moves_one_turn(self):
        paused = self.client_for(self.token).patch(self.path, {"status": "dropped"}, format="json")
        self.assertEqual(paused.status_code, 200)
        other = get_user_model().objects.create_user(username="routine-other")
        Profile.objects.create(user=other, email_verified_at=timezone.now())
        with database_context(user_id=other.pk):
            self.assertFalse(WorkItem.objects.filter(pk__in=[self.task.pk, self.project.pk]).exists())
        body = {"status": "in_progress", "expected_revision": paused.data["revision"]}
        foreign = self.client_for(str(AccessToken.for_user(other))).patch(self.path, body, format="json")
        self.assertEqual(foreign.status_code, 404)
        self.race(body)
        with database_context(user_id=self.owner.pk):
            self.assertEqual(WorkItem.objects.get(parent=self.project).due_on, self.today)
