from django.db import migrations


SQL = """
DROP POLICY IF EXISTS push_item_delivery_tenant ON push_notifications_itempushdelivery;
CREATE POLICY push_item_delivery_tenant ON push_notifications_itempushdelivery
  USING (current_setting('app.is_staff', true) = '1' OR (
    workspace_id IN (SELECT id FROM graph_workspace WHERE owner_id = NULLIF(current_setting('app.user_id', true), '')::integer)
    AND EXISTS (
      SELECT 1 FROM push_notifications_webpushsubscription s
      JOIN graph_workspace w ON w.id = push_notifications_itempushdelivery.workspace_id
      WHERE s.id = push_notifications_itempushdelivery.subscription_id AND s.user_id = w.owner_id
    )
    AND EXISTS (SELECT 1 FROM graph_workitem i WHERE i.id = push_notifications_itempushdelivery.work_item_id AND i.workspace_id = push_notifications_itempushdelivery.workspace_id)
  ))
  WITH CHECK (current_setting('app.is_staff', true) = '1' OR (
    workspace_id IN (SELECT id FROM graph_workspace WHERE owner_id = NULLIF(current_setting('app.user_id', true), '')::integer)
    AND EXISTS (
      SELECT 1 FROM push_notifications_webpushsubscription s
      JOIN graph_workspace w ON w.id = push_notifications_itempushdelivery.workspace_id
      WHERE s.id = push_notifications_itempushdelivery.subscription_id AND s.user_id = w.owner_id
    )
    AND EXISTS (SELECT 1 FROM graph_workitem i WHERE i.id = push_notifications_itempushdelivery.work_item_id AND i.workspace_id = push_notifications_itempushdelivery.workspace_id)
  ));
"""


def enable(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        with schema_editor.connection.cursor() as cursor:
            cursor.execute(SQL)


def disable(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        with schema_editor.connection.cursor() as cursor:
            cursor.execute("DROP POLICY IF EXISTS push_item_delivery_tenant ON push_notifications_itempushdelivery;")


class Migration(migrations.Migration):
    dependencies = [("push_notifications", "0004_itempushdelivery_rls")]
    operations = [migrations.RunPython(enable, disable)]
