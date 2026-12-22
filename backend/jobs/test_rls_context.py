"""Worker code shares one connection across tenants; the RLS scope must not leak between them."""
from unittest import skipUnless

from django.contrib.auth import get_user_model
from django.db import connection, transaction
from django.test import TestCase

from graph.models import WorkItem, Workspace
from jobs.services import database_context


def _scope():
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_setting('app.user_id', true), current_setting('app.is_staff', true)")
        return cursor.fetchone()


@skipUnless(connection.vendor == "postgresql", "row-level security exists only on PostgreSQL")
class WorkerRlsContextTests(TestCase):
    def setUp(self):
        users = get_user_model().objects
        self.a = users.create_user(username="rls-a@example.test", email="rls-a@example.test")
        self.b = users.create_user(username="rls-b@example.test", email="rls-b@example.test")
        for user, title in ((self.a, "A task"), (self.b, "B task")):
            with database_context(user_id=user.pk):
                workspace = Workspace.objects.create(owner=user)
                WorkItem.objects.create(workspace=workspace, title=title, okr_level="task")

    def _titles(self, user):
        with database_context(user_id=user.pk):
            return set(WorkItem.objects.values_list("title", flat=True))

    def test_each_tenant_sees_only_its_rows_on_a_reused_connection(self):
        before = _scope()
        self.assertEqual(self._titles(self.a), {"A task"})
        self.assertEqual(self._titles(self.b), {"B task"})
        self.assertEqual(_scope(), before)

    def test_scope_is_restored_after_an_exception(self):
        before = _scope()
        with self.assertRaises(RuntimeError):
            with database_context(user_id=self.a.pk):
                with transaction.atomic():
                    WorkItem.objects.filter(title="A task").update(title="A changed")
                    raise RuntimeError("worker crashed")
        self.assertEqual(_scope(), before)
        self.assertEqual(self._titles(self.b), {"B task"})
        self.assertEqual(self._titles(self.a), {"A task"})

    def test_an_unscoped_connection_sees_no_tenant_rows(self):
        with database_context():
            self.assertFalse(WorkItem.objects.exists())
            self.assertNotEqual(_scope()[1], "1")
