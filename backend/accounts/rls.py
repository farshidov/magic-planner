"""Row-level security helpers for work that no signed-in user owns."""

from contextlib import contextmanager

from django.db import connection, transaction


@contextmanager
def system_rls():
    """Run a block with the system (staff) RLS context, e.g. a provider webhook.

    TenantRlsMiddleware binds the requesting user; an anonymous request has none, so
    FORCE RLS rejects its writes once the app connects as a non-superuser role. The
    setting is transaction-local, so it ends with this block.
    """
    with transaction.atomic():
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("SELECT set_config('app.is_staff', '1', true)")
        yield
