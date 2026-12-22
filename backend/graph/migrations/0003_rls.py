from django.db import migrations


POLICY_SQL = r"""
DO $$
DECLARE
  t text;
BEGIN
  FOREACH t IN ARRAY ARRAY[
    'graph_workspace',
    'graph_workitem',
    'graph_draft',
    'graph_packinstall',
    'graph_reminder',
    'graph_transcriptsnippet'
  ]
  LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
  END LOOP;
END $$;

DROP POLICY IF EXISTS workspace_tenant ON graph_workspace;
CREATE POLICY workspace_tenant ON graph_workspace
  USING (
    current_setting('app.is_staff', true) = '1'
    OR owner_id = NULLIF(current_setting('app.user_id', true), '')::integer
  )
  WITH CHECK (
    current_setting('app.is_staff', true) = '1'
    OR owner_id = NULLIF(current_setting('app.user_id', true), '')::integer
  );

DROP POLICY IF EXISTS workitem_tenant ON graph_workitem;
CREATE POLICY workitem_tenant ON graph_workitem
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

DROP POLICY IF EXISTS draft_tenant ON graph_draft;
CREATE POLICY draft_tenant ON graph_draft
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

DROP POLICY IF EXISTS pack_tenant ON graph_packinstall;
CREATE POLICY pack_tenant ON graph_packinstall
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

DROP POLICY IF EXISTS reminder_tenant ON graph_reminder;
CREATE POLICY reminder_tenant ON graph_reminder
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

DROP POLICY IF EXISTS transcript_tenant ON graph_transcriptsnippet;
CREATE POLICY transcript_tenant ON graph_transcriptsnippet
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
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cur:
        cur.execute(POLICY_SQL)


def drop_rls(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cur:
        cur.execute(
            """
            DROP POLICY IF EXISTS workspace_tenant ON graph_workspace;
            DROP POLICY IF EXISTS workitem_tenant ON graph_workitem;
            DROP POLICY IF EXISTS draft_tenant ON graph_draft;
            DROP POLICY IF EXISTS pack_tenant ON graph_packinstall;
            DROP POLICY IF EXISTS reminder_tenant ON graph_reminder;
            DROP POLICY IF EXISTS transcript_tenant ON graph_transcriptsnippet;
            ALTER TABLE IF EXISTS graph_workspace NO FORCE ROW LEVEL SECURITY;
            ALTER TABLE IF EXISTS graph_workitem NO FORCE ROW LEVEL SECURITY;
            ALTER TABLE IF EXISTS graph_draft NO FORCE ROW LEVEL SECURITY;
            ALTER TABLE IF EXISTS graph_packinstall NO FORCE ROW LEVEL SECURITY;
            ALTER TABLE IF EXISTS graph_reminder NO FORCE ROW LEVEL SECURITY;
            ALTER TABLE IF EXISTS graph_transcriptsnippet NO FORCE ROW LEVEL SECURITY;
            """
        )


class Migration(migrations.Migration):
    dependencies = [
        ("graph", "0002_alter_packinstall_pack_alter_reminder_kind_and_more"),
    ]

    operations = [
        migrations.RunPython(apply_rls, drop_rls),
    ]
