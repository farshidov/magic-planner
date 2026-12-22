from django.db import migrations


RLS_SQL = r"""
ALTER TABLE planning_schedulingpreference ENABLE ROW LEVEL SECURITY;
ALTER TABLE planning_schedulingpreference FORCE ROW LEVEL SECURITY;
CREATE POLICY planning_schedule_preference_tenant ON planning_schedulingpreference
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

ALTER TABLE planning_scheduleproposal ENABLE ROW LEVEL SECURITY;
ALTER TABLE planning_scheduleproposal FORCE ROW LEVEL SECURITY;
CREATE POLICY planning_schedule_proposal_tenant ON planning_scheduleproposal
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

DROP_RLS_SQL = r"""
DROP POLICY IF EXISTS planning_schedule_preference_tenant ON planning_schedulingpreference;
DROP POLICY IF EXISTS planning_schedule_proposal_tenant ON planning_scheduleproposal;
ALTER TABLE IF EXISTS planning_schedulingpreference NO FORCE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS planning_schedulingpreference DISABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS planning_scheduleproposal NO FORCE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS planning_scheduleproposal DISABLE ROW LEVEL SECURITY;
"""


def enable_rls(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        with schema_editor.connection.cursor() as cursor:
            cursor.execute(RLS_SQL)


def disable_rls(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        with schema_editor.connection.cursor() as cursor:
            cursor.execute(DROP_RLS_SQL)


class Migration(migrations.Migration):
    dependencies = [("planning", "0008_scheduleproposal_schedulingpreference")]
    operations = [migrations.RunPython(enable_rls, disable_rls)]
