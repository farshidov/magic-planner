"""Migrate a disposable CI database as its owner, then test using the runtime login."""
import os

from django.db import connection
from django.test.runner import DiscoverRunner


class RuntimeRoleRunner(DiscoverRunner):
    def setup_databases(self, **kwargs):
        config = super().setup_databases(**kwargs)
        role = os.environ["TEST_RUNTIME_ROLE"]
        with connection.cursor() as cursor:
            role_sql = connection.ops.quote_name(role)
            cursor.execute(f"GRANT USAGE ON SCHEMA public TO {role_sql}")
            # TRUNCATE and setval are needed only by Django's test fixture teardown.
            cursor.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE, TRUNCATE ON ALL TABLES IN SCHEMA public TO {role_sql}")
            cursor.execute(f"GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA public TO {role_sql}")
        self.owner = connection.settings_dict["USER"], connection.settings_dict["PASSWORD"]
        connection.close()
        connection.settings_dict.update(USER=role, PASSWORD=os.environ.get("TEST_RUNTIME_PASSWORD", ""))
        with connection.cursor() as cursor:
            cursor.execute("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname=current_user")
            if any(cursor.fetchone()):
                raise RuntimeError("Tests require a non-bypass runtime role")
        return config

    def teardown_databases(self, old_config, **kwargs):
        connection.close()
        connection.settings_dict["USER"], connection.settings_dict["PASSWORD"] = self.owner
        return super().teardown_databases(old_config, **kwargs)
