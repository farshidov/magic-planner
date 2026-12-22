"""Explicit tenant scoping for ORM fixtures and assertions surrounding API requests."""
from django.db import connection
from rest_framework.test import APIClient

from jobs.services import database_context


def bind_fixture_owner(user):
    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT set_config('app.user_id', %s, %s), set_config('app.is_staff', '0', %s)",
                [str(user.pk), connection.in_atomic_block, connection.in_atomic_block],
            )


class FixtureAPIClient(APIClient):
    def request(self, **kwargs):
        # Enter HTTP with an empty context, then resume the caller's fixture scope.
        with database_context():
            return super().request(**kwargs)
