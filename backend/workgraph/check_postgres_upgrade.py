"""Rehearse the populated pre-0.12 upgrade in a fresh, disposable CI database."""

from django.core.management import call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from jobs.services import database_context


def check_upgrade():
    if connection.vendor != "postgresql" or connection.settings_dict["NAME"] != "planner_upgrade_ci":
        raise RuntimeError("Run only against the dedicated planner_upgrade_ci PostgreSQL database")
    if connection.introspection.table_names():
        raise RuntimeError("The upgrade check requires a fresh database")

    with database_context(staff=True):
        executor = MigrationExecutor(connection)
        state = executor.migrate([
            ("graph", "0023_reset_assistant_effort"),
            ("execution", "0008_executionrecord_estimated_minutes_snapshot_and_more"),
        ])
        owner = state.apps.get_model("auth", "User").objects.create(username="upgrade-fixture")
        workspace = state.apps.get_model("graph", "Workspace").objects.create(owner=owner)
        item = state.apps.get_model("graph", "WorkItem").objects.create(
            workspace=workspace, title="Daily fixture", okr_level="task", recurrence="daily",
        )

    # A clean install alone misses deferred FK triggers when an indexed column is backfilled.
    call_command("migrate", interactive=False, verbosity=0)
    with database_context(user_id=owner.pk):
        from graph.models import WorkItem

        if not WorkItem.objects.filter(pk=item.pk, series_id__isnull=False).exists():
            raise AssertionError("The existing routine did not receive a series id")
    print("PostgreSQL upgrade with an existing routine passed.")
