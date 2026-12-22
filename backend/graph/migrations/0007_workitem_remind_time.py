from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("graph", "0006_rls_prefs_memory"),
    ]

    operations = [
        migrations.AddField(
            model_name="workitem",
            name="remind_time",
            field=models.TimeField(blank=True, null=True),
        ),
    ]
