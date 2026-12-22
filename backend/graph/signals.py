from django.db.models import F
from django.db.models.signals import m2m_changed, post_delete, post_save
from django.dispatch import receiver

from .models import WorkItem, WorkItemContext


@receiver(m2m_changed, sender=WorkItem.related_contexts.through)
def bump_work_item_revision_for_context_links(sender, instance, action, **kwargs):
    if action not in {"post_add", "post_remove", "post_clear"}:
        return
    WorkItem.objects.filter(pk=instance.pk).update(revision=F("revision") + 1)
    instance.refresh_from_db(fields=["revision"])


def _bump_linked_item_revision(instance):
    """Cover direct through-model writes, which bypass m2m_changed signals."""
    if instance.work_item_id:
        WorkItem.objects.filter(pk=instance.work_item_id).update(revision=F("revision") + 1)


@receiver(post_save, sender=WorkItemContext)
def bump_work_item_revision_for_context_link_save(sender, instance, created, **kwargs):
    if created:
        _bump_linked_item_revision(instance)


@receiver(post_delete, sender=WorkItemContext)
def bump_work_item_revision_for_context_link_delete(sender, instance, **kwargs):
    _bump_linked_item_revision(instance)
