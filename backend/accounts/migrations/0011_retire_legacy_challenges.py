from django.db import migrations
from django.utils import timezone


def retire_challenges(apps, schema_editor):
    challenges = apps.get_model("accounts", "EmailChallenge")
    challenges.objects.using(schema_editor.connection.alias).filter(used_at__isnull=True).update(used_at=timezone.now())


class Migration(migrations.Migration):
    dependencies = [("accounts", "0010_nudge_default_on")]
    operations = [migrations.RunPython(retire_challenges, migrations.RunPython.noop)]
