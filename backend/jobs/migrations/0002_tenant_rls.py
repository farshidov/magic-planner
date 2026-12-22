from django.db import migrations


RLS_SQL = r"""
DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['jobs_proposaljob', 'jobs_outboxevent'] LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
  END LOOP;
END $$;

DROP POLICY IF EXISTS proposal_job_tenant ON jobs_proposaljob;
CREATE POLICY proposal_job_tenant ON jobs_proposaljob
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

DROP POLICY IF EXISTS outbox_event_tenant ON jobs_outboxevent;
CREATE POLICY outbox_event_tenant ON jobs_outboxevent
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
                "DROP POLICY IF EXISTS proposal_job_tenant ON jobs_proposaljob;"
                " DROP POLICY IF EXISTS outbox_event_tenant ON jobs_outboxevent;"
                " ALTER TABLE IF EXISTS jobs_proposaljob NO FORCE ROW LEVEL SECURITY;"
                " ALTER TABLE IF EXISTS jobs_outboxevent NO FORCE ROW LEVEL SECURITY;"
            )


class Migration(migrations.Migration):
    dependencies = [("jobs", "0001_durable_proposal_metadata")]
    operations = [migrations.RunPython(apply_rls, reverse_rls)]
