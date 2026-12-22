from django.db import migrations


TABLES = (
    "personal_context_personalprofile",
    "personal_context_personalcontext",
    "personal_context_taskpattern",
    "personal_context_contextfact",
)


def enable_rls(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        for table in TABLES:
            policy = table.replace("personal_context_", "") + "_tenant"
            cursor.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
            cursor.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
            cursor.execute(
                f"""CREATE POLICY {policy} ON {table}
                USING (
                  current_setting('app.is_staff', true) = '1'
                  OR workspace_id IN (SELECT id FROM graph_workspace
                    WHERE owner_id = NULLIF(current_setting('app.user_id', true), '')::integer)
                )
                WITH CHECK (
                  current_setting('app.is_staff', true) = '1'
                  OR workspace_id IN (SELECT id FROM graph_workspace
                    WHERE owner_id = NULLIF(current_setting('app.user_id', true), '')::integer)
                )"""
            )


def disable_rls(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        for table in reversed(TABLES):
            policy = table.replace("personal_context_", "") + "_tenant"
            cursor.execute(f"DROP POLICY IF EXISTS {policy} ON {table}")
            cursor.execute(f"ALTER TABLE IF EXISTS {table} NO FORCE ROW LEVEL SECURITY")
            cursor.execute(f"ALTER TABLE IF EXISTS {table} DISABLE ROW LEVEL SECURITY")


class Migration(migrations.Migration):
    dependencies = [("personal_context", "0001_initial")]
    operations = [migrations.RunPython(enable_rls, disable_rls)]
