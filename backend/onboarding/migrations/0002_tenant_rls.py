from django.db import migrations


RLS_SQL = r"""
ALTER TABLE onboarding_onboardingsession ENABLE ROW LEVEL SECURITY;
ALTER TABLE onboarding_onboardingsession FORCE ROW LEVEL SECURITY;
CREATE POLICY onboarding_session_tenant ON onboarding_onboardingsession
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


def apply_rls(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        with schema_editor.connection.cursor() as cursor:
            cursor.execute(RLS_SQL)


def reverse_rls(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        with schema_editor.connection.cursor() as cursor:
            cursor.execute(
                "DROP POLICY IF EXISTS onboarding_session_tenant ON onboarding_onboardingsession;"
                " ALTER TABLE IF EXISTS onboarding_onboardingsession NO FORCE ROW LEVEL SECURITY;"
                " ALTER TABLE IF EXISTS onboarding_onboardingsession DISABLE ROW LEVEL SECURITY;"
            )


class Migration(migrations.Migration):
    dependencies = [("onboarding", "0001_initial")]
    operations = [migrations.RunPython(apply_rls, reverse_rls)]
