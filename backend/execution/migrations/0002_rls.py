from django.db import migrations


RLS_SQL = r"""
ALTER TABLE execution_executionrecord ENABLE ROW LEVEL SECURITY;
ALTER TABLE execution_executionrecord FORCE ROW LEVEL SECURITY;
CREATE POLICY execution_record_tenant ON execution_executionrecord
  USING (
    current_setting('app.is_staff', true) = '1'
    OR workspace_id IN (
      SELECT id FROM graph_workspace
      WHERE owner_id = NULLIF(current_setting('app.user_id', true), '')::integer
    )
  )
  WITH CHECK (
    current_setting('app.is_staff', true) = '1'
    OR workspace_id IN (
      SELECT id FROM graph_workspace
      WHERE owner_id = NULLIF(current_setting('app.user_id', true), '')::integer
    )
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
                "DROP POLICY IF EXISTS execution_record_tenant ON execution_executionrecord;"
                " ALTER TABLE IF EXISTS execution_executionrecord NO FORCE ROW LEVEL SECURITY;"
                " ALTER TABLE IF EXISTS execution_executionrecord DISABLE ROW LEVEL SECURITY;"
            )


class Migration(migrations.Migration):
    dependencies = [("execution", "0001_initial")]
    operations = [migrations.RunPython(enable_rls, disable_rls)]
