from django.db import migrations, models


def drop_gtd_packs(apps, schema_editor):
    PackInstall = apps.get_model("graph", "PackInstall")
    PackInstall.objects.filter(pack="gtd").delete()


class Migration(migrations.Migration):

    dependencies = [
        ("graph", "0007_workitem_remind_time"),
    ]

    operations = [
        migrations.RunPython(drop_gtd_packs, migrations.RunPython.noop),
        migrations.RemoveField(
            model_name="workitem",
            name="gtd_list",
        ),
        migrations.DeleteModel(
            name="Reminder",
        ),
        migrations.AddField(
            model_name="workitem",
            name="recurrence",
            field=models.CharField(
                choices=[("none", "هیچ‌وقت"), ("daily", "هر روز"), ("weekly", "هر هفته")],
                default="none",
                max_length=16,
            ),
        ),
        migrations.AddField(
            model_name="workitem",
            name="recurrence_anchor",
            field=models.DateField(blank=True, null=True),
        ),
    ]
