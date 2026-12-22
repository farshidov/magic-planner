from django.db import migrations, models
from django.utils import timezone


def mark_legacy_running_unknown(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        with schema_editor.connection.cursor() as cursor:
            cursor.execute("SELECT set_config('app.is_staff', '1', true)")
    job = apps.get_model("jobs", "ProposalJob")
    job.objects.filter(status="running").update(provider_dispatched_at=timezone.now())


class Migration(migrations.Migration):
    dependencies = [("jobs", "0006_provider_usage_receipt")]

    operations = [
        migrations.AddField(model_name="proposaljob", name="claim_token", field=models.UUIDField(blank=True, null=True)),
        migrations.AddField(model_name="proposaljob", name="provider_dispatched_at", field=models.DateTimeField(blank=True, null=True)),
        migrations.RunPython(mark_legacy_running_unknown, migrations.RunPython.noop),
    ]
