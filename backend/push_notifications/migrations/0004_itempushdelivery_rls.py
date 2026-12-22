from django.db import migrations


SQL = """
ALTER TABLE push_notifications_itempushdelivery ENABLE ROW LEVEL SECURITY;
ALTER TABLE push_notifications_itempushdelivery FORCE ROW LEVEL SECURITY;
CREATE POLICY push_item_delivery_tenant ON push_notifications_itempushdelivery
  USING (current_setting('app.is_staff', true) = '1' OR (
    workspace_id IN (SELECT id FROM graph_workspace WHERE owner_id = NULLIF(current_setting('app.user_id', true), '')::integer)
    AND EXISTS (SELECT 1 FROM push_notifications_webpushsubscription s
                WHERE s.id = subscription_id AND s.user_id = NULLIF(current_setting('app.user_id', true), '')::integer)
    AND EXISTS (SELECT 1 FROM graph_workitem i WHERE i.id = work_item_id AND i.workspace_id = workspace_id)
  ))
  WITH CHECK (current_setting('app.is_staff', true) = '1' OR (
    workspace_id IN (SELECT id FROM graph_workspace WHERE owner_id = NULLIF(current_setting('app.user_id', true), '')::integer)
    AND EXISTS (SELECT 1 FROM push_notifications_webpushsubscription s WHERE s.id = subscription_id AND s.user_id = NULLIF(current_setting('app.user_id', true), '')::integer)
    AND EXISTS (SELECT 1 FROM graph_workitem i WHERE i.id = work_item_id AND i.workspace_id = workspace_id)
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
                "DROP POLICY IF EXISTS push_item_delivery_tenant ON push_notifications_itempushdelivery; "
                "ALTER TABLE IF EXISTS push_notifications_itempushdelivery NO FORCE ROW LEVEL SECURITY;"
            )


class Migration(migrations.Migration):
    dependencies = [("push_notifications", "0003_itempushdelivery")]
    operations = [migrations.RunPython(enable, disable)]
