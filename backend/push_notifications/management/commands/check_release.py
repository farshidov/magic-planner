"""Validate the backend release identity used by release notifications."""

from django.core.management.base import BaseCommand, CommandError

from ...services import current_release_version


class Command(BaseCommand):
    help = "Validate the configured Work Graph release version."

    def add_arguments(self, parser):
        parser.add_argument("--expected", default="")
        parser.add_argument("--worker-host", default="")
        parser.add_argument("--since", type=int, default=0)

    def handle(self, *args, **options):
        actual = current_release_version()
        expected = str(options.get("expected") or "").strip()
        if not actual:
            raise CommandError("WORKGRAPH_RELEASE_VERSION is missing or invalid")
        if expected and actual != expected:
            raise CommandError(f"release mismatch: configured={actual} expected={expected}")
        if options["worker_host"]:
            from django.core.cache import cache
            receipt = cache.get(f"release:heartbeat:{actual}:celery@{options['worker_host']}")
            if not receipt or receipt < options["since"]:
                raise CommandError("waiting for matching beat and worker heartbeat")
        self.stdout.write(actual)
