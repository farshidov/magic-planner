"""Routine lifecycle (0.12), schema only: series id, completion instant, ended/paused
routine bookkeeping. The backfill is 0025: Postgres can't build these indexes in the same
transaction that has just updated rows ("pending trigger events").
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("graph", "0023_reset_assistant_effort"),
        ("execution", "0008_executionrecord_estimated_minutes_snapshot_and_more"),
    ]

    operations = [
        migrations.AddField("workitem", "series_id", models.UUIDField(blank=True, db_index=True, null=True)),
        migrations.AddField("workitem", "completed_at", models.DateTimeField(blank=True, db_index=True, null=True)),
        migrations.AddField("workitem", "recurrence_stop_reason", models.CharField(blank=True, default="", max_length=32)),
        migrations.AddField("workitem", "recurrence_stopped_at", models.DateTimeField(blank=True, null=True)),
        migrations.AddField("workitem", "recurrence_stopped_from", models.CharField(blank=True, default="", max_length=16)),
        migrations.AddField("workitem", "pause_log", models.JSONField(blank=True, default=list)),
    ]
