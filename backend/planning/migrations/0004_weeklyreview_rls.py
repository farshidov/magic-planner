from django.db import migrations


RLS_SQL = r"""
ALTER TABLE planning_weeklyreview ENABLE ROW LEVEL SECURITY;
ALTER TABLE planning_weeklyreview FORCE ROW LEVEL SECURITY;
CREATE POLICY planning_weekly_review_tenant ON planning_weeklyreview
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
                "DROP POLICY IF EXISTS planning_weekly_review_tenant ON planning_weeklyreview;"
                " ALTER TABLE IF EXISTS planning_weeklyreview NO FORCE ROW LEVEL SECURITY;"
                " ALTER TABLE IF EXISTS planning_weeklyreview DISABLE ROW LEVEL SECURITY;"
            )


class Migration(migrations.Migration):
    dependencies = [("planning", "0003_weeklyreview")]
    operations = [migrations.RunPython(enable_rls, disable_rls)]
