from django.db import migrations


RLS_SQL = r"""
ALTER TABLE planning_taskschedule ENABLE ROW LEVEL SECURITY;
ALTER TABLE planning_taskschedule FORCE ROW LEVEL SECURITY;
CREATE POLICY planning_taskschedule_tenant ON planning_taskschedule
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
                "DROP POLICY IF EXISTS planning_taskschedule_tenant ON planning_taskschedule;"
                " ALTER TABLE IF EXISTS planning_taskschedule NO FORCE ROW LEVEL SECURITY;"
                " ALTER TABLE IF EXISTS planning_taskschedule DISABLE ROW LEVEL SECURITY;"
            )


class Migration(migrations.Migration):
    dependencies = [
        ("planning", "0010_taskschedule"),
        ("graph", "0019_workitem_primary_context_workitem_revision_and_more"),
    ]
    operations = [migrations.RunPython(enable_rls, disable_rls)]
