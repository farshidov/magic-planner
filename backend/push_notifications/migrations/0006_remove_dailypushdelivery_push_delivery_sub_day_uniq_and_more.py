from django.db import migrations, models


def backfill_morning_digest(apps, schema_editor):
    DailyPushDelivery = apps.get_model("push_notifications", "DailyPushDelivery")
    DailyPushDelivery.objects.filter(delivery_kind="").update(delivery_kind="morning_digest")


def reverse_backfill(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('graph', '0017_alter_draft_kind'),
        ('push_notifications', '0005_itempushdelivery_workspace_coherence'),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name='dailypushdelivery',
            name='push_delivery_sub_day_uniq',
        ),
        migrations.AddField(
            model_name='dailypushdelivery',
            name='delivery_kind',
            field=models.CharField(choices=[('morning_digest', 'مرور صبح'), ('night_summary', 'جمع\u200cبندی شب')], default='morning_digest', max_length=24),
        ),
        migrations.AddField(
            model_name='dailypushdelivery',
            name='schedule_signature',
            field=models.CharField(blank=True, default='', max_length=128),
        ),
        migrations.RunPython(backfill_morning_digest, reverse_backfill),
        migrations.AlterField(
            model_name='dailypushdelivery',
            name='status',
            field=models.CharField(choices=[('scheduled', 'زمان\u200cبندی\u200cشده'), ('sending', 'در حال ارسال'), ('sent', 'پذیرفته\u200cشده'), ('skipped', 'ردشده طبق سیاست'), ('failed', 'ارسال ناموفق'), ('unknown', 'نتیجه نامعلوم')], default='scheduled', max_length=16),
        ),
        migrations.AddConstraint(
            model_name='dailypushdelivery',
            constraint=models.UniqueConstraint(fields=('subscription', 'local_date', 'delivery_kind'), name='push_delivery_sub_day_kind_uniq'),
        ),
    ]
