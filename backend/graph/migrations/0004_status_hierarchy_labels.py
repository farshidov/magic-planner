from django.db import migrations, models


def open_to_in_progress(apps, schema_editor):
    WorkItem = apps.get_model("graph", "WorkItem")
    WorkItem.objects.filter(status="open").update(status="in_progress")


def in_progress_to_open(apps, schema_editor):
    WorkItem = apps.get_model("graph", "WorkItem")
    WorkItem.objects.filter(status__in=["not_started", "in_progress"]).update(status="open")


class Migration(migrations.Migration):

    dependencies = [
        ("graph", "0003_rls"),
    ]

    operations = [
        migrations.RunPython(open_to_in_progress, in_progress_to_open),
        migrations.AlterField(
            model_name="workitem",
            name="status",
            field=models.CharField(
                choices=[
                    ("not_started", "شروع نشده"),
                    ("in_progress", "در حال انجام"),
                    ("done", "انجام شده"),
                    ("dropped", "کنار گذاشته شده"),
                ],
                default="not_started",
                max_length=16,
            ),
        ),
        migrations.AlterField(
            model_name="workitem",
            name="okr_level",
            field=models.CharField(
                blank=True,
                choices=[
                    ("objective", "هدف"),
                    ("key_result", "نتیجه کلیدی"),
                    ("initiative", "ابتکار عمل"),
                    ("task", "وظیفه"),
                ],
                max_length=16,
                null=True,
            ),
        ),
        migrations.AlterField(
            model_name="reminder",
            name="kind",
            field=models.CharField(
                choices=[
                    ("due_today", "سررسید امروز"),
                    ("overdue", "عقب‌افتاده"),
                    ("kr_stale", "نتیجه کلیدی کهنه"),
                    ("inbox_rotting", "ورودی مانده"),
                    ("weekly_review", "مرور هفتگی"),
                ],
                max_length=32,
            ),
        ),
    ]
