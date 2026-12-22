from django.db import migrations


SQL = """
ALTER TABLE push_notifications_releasepushdelivery ENABLE ROW LEVEL SECURITY;
ALTER TABLE push_notifications_releasepushdelivery FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS push_release_delivery_tenant ON push_notifications_releasepushdelivery;
CREATE POLICY push_release_delivery_tenant ON push_notifications_releasepushdelivery
  USING (current_setting('app.is_staff', true) = '1' OR (
    workspace_id IN (
      SELECT id FROM graph_workspace
      WHERE owner_id = NULLIF(current_setting('app.user_id', true), '')::integer
    )
    AND EXISTS (
      SELECT 1 FROM push_notifications_webpushsubscription s
      JOIN graph_workspace w ON w.id = push_notifications_releasepushdelivery.workspace_id
      WHERE s.id = push_notifications_releasepushdelivery.subscription_id AND s.user_id = w.owner_id
    )
  ))
  WITH CHECK (current_setting('app.is_staff', true) = '1' OR (
    workspace_id IN (
      SELECT id FROM graph_workspace
      WHERE owner_id = NULLIF(current_setting('app.user_id', true), '')::integer
    )
    AND EXISTS (
      SELECT 1 FROM push_notifications_webpushsubscription s
      JOIN graph_workspace w ON w.id = push_notifications_releasepushdelivery.workspace_id
      WHERE s.id = push_notifications_releasepushdelivery.subscription_id AND s.user_id = w.owner_id
    )
  ));
"""


def enable(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        with schema_editor.connection.cursor() as cursor:
            cursor.execute(SQL)


def disable(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        with schema_editor.connection.cursor() as cursor:
            cursor.execute(
                "DROP POLICY IF EXISTS push_release_delivery_tenant ON push_notifications_releasepushdelivery; "
                "ALTER TABLE IF EXISTS push_notifications_releasepushdelivery NO FORCE ROW LEVEL SECURITY;"
            )


class Migration(migrations.Migration):
    dependencies = [("push_notifications", "0007_webpushsubscription_last_seen_app_version_and_more")]
    operations = [migrations.RunPython(enable, disable)]
