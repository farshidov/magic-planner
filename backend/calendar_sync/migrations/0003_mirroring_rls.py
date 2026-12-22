from django.db import migrations


MIRROR_RLS = r"""
DO $$
DECLARE
  t text;
BEGIN
  FOREACH t IN ARRAY ARRAY[
    'calendar_sync_plannercalendar',
    'calendar_sync_focusblockcalendarlink',
    'calendar_sync_calendarwatchchannel',
    'calendar_sync_calendarreconciliationcase'
  ]
  LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
  END LOOP;
END $$;

CREATE POLICY planner_calendar_tenant ON calendar_sync_plannercalendar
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

CREATE POLICY focus_block_calendar_link_tenant ON calendar_sync_focusblockcalendarlink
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

CREATE POLICY calendar_watch_channel_tenant ON calendar_sync_calendarwatchchannel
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

CREATE POLICY calendar_reconciliation_case_tenant ON calendar_sync_calendarreconciliationcase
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

DROP_MIRROR_RLS = r"""
DROP POLICY IF EXISTS planner_calendar_tenant ON calendar_sync_plannercalendar;
DROP POLICY IF EXISTS focus_block_calendar_link_tenant ON calendar_sync_focusblockcalendarlink;
DROP POLICY IF EXISTS calendar_watch_channel_tenant ON calendar_sync_calendarwatchchannel;
DROP POLICY IF EXISTS calendar_reconciliation_case_tenant ON calendar_sync_calendarreconciliationcase;
ALTER TABLE IF EXISTS calendar_sync_plannercalendar NO FORCE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS calendar_sync_focusblockcalendarlink NO FORCE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS calendar_sync_calendarwatchchannel NO FORCE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS calendar_sync_calendarreconciliationcase NO FORCE ROW LEVEL SECURITY;
"""


def enable_rls(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        with schema_editor.connection.cursor() as cursor:
            cursor.execute(MIRROR_RLS)


def disable_rls(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        with schema_editor.connection.cursor() as cursor:
            cursor.execute(DROP_MIRROR_RLS)


class Migration(migrations.Migration):
    dependencies = [("calendar_sync", "0002_plannercalendar_focusblockcalendarlink_and_more")]

    operations = [migrations.RunPython(enable_rls, disable_rls)]
