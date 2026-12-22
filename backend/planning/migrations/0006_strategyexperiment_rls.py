from django.db import migrations


POLICY_SQL = r"""
DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY[
    'planning_strategyexperiment',
    'planning_experimentaction',
    'planning_strategyexperimentevaluation'
  ]
  LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
  END LOOP;
END $$;

CREATE POLICY planning_strategy_experiment_tenant ON planning_strategyexperiment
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

CREATE POLICY planning_experiment_action_tenant ON planning_experimentaction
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

CREATE POLICY planning_experiment_evaluation_tenant ON planning_strategyexperimentevaluation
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
            cursor.execute(POLICY_SQL)


def disable_rls(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        with schema_editor.connection.cursor() as cursor:
            cursor.execute("""
                DROP POLICY IF EXISTS planning_experiment_evaluation_tenant ON planning_strategyexperimentevaluation;
                DROP POLICY IF EXISTS planning_experiment_action_tenant ON planning_experimentaction;
                DROP POLICY IF EXISTS planning_strategy_experiment_tenant ON planning_strategyexperiment;
                ALTER TABLE IF EXISTS planning_strategyexperimentevaluation NO FORCE ROW LEVEL SECURITY;
                ALTER TABLE IF EXISTS planning_experimentaction NO FORCE ROW LEVEL SECURITY;
                ALTER TABLE IF EXISTS planning_strategyexperiment NO FORCE ROW LEVEL SECURITY;
            """)


class Migration(migrations.Migration):
    dependencies = [("planning", "0005_strategyexperiment_experimentaction_and_more")]
    operations = [migrations.RunPython(enable_rls, disable_rls)]
