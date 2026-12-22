from django.db import migrations


RLS_SQL = r"""
ALTER TABLE graph_workitemcontext ENABLE ROW LEVEL SECURITY;
ALTER TABLE graph_workitemcontext FORCE ROW LEVEL SECURITY;
CREATE POLICY graph_workitemcontext_tenant ON graph_workitemcontext
  USING (
    current_setting('app.is_staff', true) = '1'
    OR workspace_id IN (SELECT id FROM graph_workspace
      WHERE owner_id = NULLIF(current_setting('app.user_id', true), '')::integer)
  )
  WITH CHECK (
    current_setting('app.is_staff', true) = '1'
    OR workspace_id IN (SELECT id FROM graph_workspace
      WHERE owner_id = NULLIF(current_setting('app.user_id', true), '')::integer)
  );
"""


def enable_rls(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        with schema_editor.connection.cursor() as cursor:
            cursor.execute(RLS_SQL)


def disable_rls(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        with schema_editor.connection.cursor() as cursor:
            cursor.execute(
                "DROP POLICY IF EXISTS graph_workitemcontext_tenant ON graph_workitemcontext;"
                " ALTER TABLE IF EXISTS graph_workitemcontext NO FORCE ROW LEVEL SECURITY;"
                " ALTER TABLE IF EXISTS graph_workitemcontext DISABLE ROW LEVEL SECURITY;"
            )


class Migration(migrations.Migration):
    dependencies = [
        ("graph", "0019_workitem_primary_context_workitem_revision_and_more"),
        ("personal_context", "0002_tenant_rls"),
    ]
    operations = [migrations.RunPython(enable_rls, disable_rls)]
