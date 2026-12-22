from django.db import migrations


ENABLE = r"""
ALTER TABLE billing_billingproviderevent ENABLE ROW LEVEL SECURITY;
ALTER TABLE billing_billingproviderevent FORCE ROW LEVEL SECURITY;
CREATE POLICY billing_provider_event_tenant ON billing_billingproviderevent
USING (
    current_setting('app.is_staff', true) = '1'
    OR user_id = NULLIF(current_setting('app.user_id', true), '')::integer
)
WITH CHECK (
    current_setting('app.is_staff', true) = '1'
    OR user_id = NULLIF(current_setting('app.user_id', true), '')::integer
);
"""

DISABLE = r"""
DROP POLICY IF EXISTS billing_provider_event_tenant ON billing_billingproviderevent;
ALTER TABLE IF EXISTS billing_billingproviderevent NO FORCE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS billing_billingproviderevent DISABLE ROW LEVEL SECURITY;
"""


def enable(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        with schema_editor.connection.cursor() as cursor:
            cursor.execute(ENABLE)


def disable(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        with schema_editor.connection.cursor() as cursor:
            cursor.execute(DISABLE)


class Migration(migrations.Migration):
    dependencies = [("billing", "0003_plan_entitlements")]
    operations = [migrations.RunPython(enable, disable)]
