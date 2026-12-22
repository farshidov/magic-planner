"""realtime_thinking used to be the live coach's prompt hint (default «high»). Since 0.11 it is the
assistant delegate's reasoning effort, where «high» makes every turn slow. Reset the inherited
values once to the new default «low»; users can raise it again in Settings › دستیار."""

from django.db import migrations


def reset(apps, schema_editor):
    Preference = apps.get_model("graph", "Preference")
    Preference.objects.filter(key="realtime_thinking", value__in=["high", "xhigh", "medium"]).update(value="low")


class Migration(migrations.Migration):
    dependencies = [("graph", "0022_workitem_trash")]
    operations = [migrations.RunPython(reset, migrations.RunPython.noop)]
