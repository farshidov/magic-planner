from django.db import migrations, models


def backfill_morning_digest_for_existing_devices(apps, schema_editor):
    Profile = apps.get_model("accounts", "Profile")
    Profile.objects.filter(daily_push_enabled=True).update(morning_digest_enabled=True)


def reverse_backfill(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0004_accountdeletionrequest'),
    ]

    operations = [
        migrations.AddField(
            model_name='profile',
            name='morning_digest_enabled',
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name='profile',
            name='morning_digest_time',
            field=models.TimeField(default='08:00'),
        ),
        migrations.AddField(
            model_name='profile',
            name='night_summary_enabled',
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name='profile',
            name='night_summary_time',
            field=models.TimeField(default='21:00'),
        ),
        migrations.RunPython(backfill_morning_digest_for_existing_devices, reverse_backfill),
    ]
