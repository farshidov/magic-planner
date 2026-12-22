from types import SimpleNamespace

from django.core.cache import cache
from django.core.management import CommandError, call_command
from django.test import SimpleTestCase, override_settings
from django.utils import timezone

from jobs.tasks import release_heartbeat


@override_settings(WORKGRAPH_RELEASE_VERSION="1.2.3")
class ReleaseReadinessTests(SimpleTestCase):
    def setUp(self):
        cache.clear()

    def _beat(self, release, hostname="celery@worker-a"):
        # Run the task body as the named worker would.
        release_heartbeat.run.__func__(SimpleNamespace(request=SimpleNamespace(hostname=hostname)), release)

    def test_waits_for_a_fresh_heartbeat_from_the_named_worker(self):
        started = int(timezone.now().timestamp())
        with self.assertRaises(CommandError):
            call_command("check_release", expected="1.2.3", worker_host="worker-a", since=started)
        self._beat("1.2.3", hostname="celery@worker-b")
        with self.assertRaises(CommandError):
            call_command("check_release", expected="1.2.3", worker_host="worker-a", since=started)
        self._beat("1.2.3")
        call_command("check_release", expected="1.2.3", worker_host="worker-a", since=started)

    def test_ignores_beat_from_a_stale_release_and_old_receipts(self):
        self._beat("1.2.2")
        with self.assertRaises(CommandError):
            call_command("check_release", expected="1.2.3", worker_host="worker-a", since=0)
        self._beat("1.2.3")
        future = int(timezone.now().timestamp()) + 60
        with self.assertRaises(CommandError):
            call_command("check_release", expected="1.2.3", worker_host="worker-a", since=future)

    def test_rejects_a_configured_release_that_is_not_the_expected_one(self):
        with self.assertRaises(CommandError):
            call_command("check_release", expected="1.2.4")
