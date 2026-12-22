from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("push_notifications", "0011_subscription_registration_id")]

    operations = [
        migrations.AddField(
            model_name="itempushdelivery",
            name="attempt_count",
            field=models.PositiveSmallIntegerField(default=0),
        ),
    ]
