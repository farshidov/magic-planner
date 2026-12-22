"""Delete expired transcripts and unapplied drafts. Applied drafts stay 30 days for idempotency."""

from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from analytics.models import ProductEvent
from django.conf import settings
from graph.models import Draft, TranscriptSnippet
from push_notifications.models import DailyPushDelivery, ItemPushDelivery, ReleasePushDelivery, WebPushSubscription


class Command(BaseCommand):
    help = "Delete expired capture transcripts and stale drafts."

    def handle(self, *args, **options):
        from jobs.services import database_context
        with database_context(staff=True):
            self.cleanup()

    def cleanup(self):
        now = timezone.now()
        from interviews.services import cleanup_expired_interviews
        from automation.services import cleanup_automation_data
        interview_cleanup = cleanup_expired_interviews(now=now)
        automation_cleanup = cleanup_automation_data(now=now)
        from graph.trash import purge_expired
        trash_purged = purge_expired(now=now)
        transcripts, _ = TranscriptSnippet.objects.filter(expires_at__lt=now).delete()
        unapplied, _ = Draft.objects.filter(expires_at__lt=now, applied_at__isnull=True).delete()
        applied_cutoff = now - timedelta(days=30)
        applied, _ = Draft.objects.filter(applied_at__lt=applied_cutoff).delete()
        event_cutoff = now - timedelta(days=getattr(settings, "PRODUCT_EVENT_RETENTION_DAYS", 365))
        events, _ = ProductEvent.objects.filter(occurred_at__lt=event_cutoff).delete()
        push_cutoff = now.date() - timedelta(days=90)
        push_deliveries, _ = DailyPushDelivery.objects.filter(local_date__lt=push_cutoff).delete()
        item_push_deliveries, _ = ItemPushDelivery.objects.filter(
            source_local_date__lt=push_cutoff,
            status__in=[ItemPushDelivery.STATUS_SENT, ItemPushDelivery.STATUS_SKIPPED, ItemPushDelivery.STATUS_FAILED, ItemPushDelivery.STATUS_UNKNOWN],
        ).delete()
        release_push_deliveries, _ = ReleasePushDelivery.objects.filter(
            created_at__lt=now - timedelta(days=90),
            status__in=[
                ReleasePushDelivery.STATUS_SENT,
                ReleasePushDelivery.STATUS_SKIPPED,
                ReleasePushDelivery.STATUS_FAILED,
                ReleasePushDelivery.STATUS_UNKNOWN,
            ],
        ).delete()
        revoked_push, _ = WebPushSubscription.objects.filter(
            enabled=False, revoked_at__lt=now - timedelta(days=90)
        ).delete()
        self.stdout.write(
            f"personal_interviews={interview_cleanup} personal_automation={automation_cleanup} "
            f"removed transcripts={transcripts} unapplied_drafts={unapplied} "
            f"old_applied_drafts={applied} old_product_events={events} "
            f"old_push_deliveries={push_deliveries} old_item_push_deliveries={item_push_deliveries} revoked_push_devices={revoked_push}"
            f" old_release_push_deliveries={release_push_deliveries} trash_purged={trash_purged}"
        )
