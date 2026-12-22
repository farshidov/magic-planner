from django.core.management.commands.migrate import Command as DjangoMigrate

from jobs.services import database_context


class Command(DjangoMigrate):
    def handle(self, *args, **options):
        with database_context(staff=True):
            return super().handle(*args, **options)
