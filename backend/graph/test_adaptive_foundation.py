from datetime import date

from workgraph.testing import bind_fixture_owner
from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.exceptions import ValidationError

from graph.models import WorkItem, Workspace
from personal_context.models import PersonalContext, TaskPattern
from planning.models import TaskSchedule
from graph.serializers import WorkItemSerializer


class AdaptiveFoundationModelTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="adaptive@example.com", email="adaptive@example.com"
        )
        bind_fixture_owner(self.user)
        self.workspace = Workspace.objects.create(owner=self.user)
        self.context = PersonalContext.objects.create(
            workspace=self.workspace,
            kind=PersonalContext.KIND_ROLE,
            label="کار اصلی",
            definition="مسئولیت‌های شغل اصلی",
        )

    def test_work_item_revision_increments_even_for_update_fields_save(self):
        item = WorkItem.objects.create(workspace=self.workspace, title="گزارش")
        first_revision = item.revision

        item.title = "گزارش ماهانه"
        item.save(update_fields=["title"])

        item.refresh_from_db()
        self.assertEqual(item.revision, first_revision + 1)
        self.assertEqual(item.title, "گزارش ماهانه")

    def test_work_item_contexts_and_pattern_are_independent_of_okr_parent(self):
        pattern = TaskPattern.objects.create(
            workspace=self.workspace,
            context=self.context,
            title="گزارش دوره‌ای",
            definition="تهیه و ارسال گزارش برای مدیر",
        )
        item = WorkItem.objects.create(workspace=self.workspace, title="ارسال گزارش")

        item.primary_context = self.context
        item.task_pattern = pattern
        item.save(update_fields=["primary_context", "task_pattern"])
        item.related_contexts.add(self.context, through_defaults={"workspace": self.workspace})

        item.refresh_from_db()
        self.assertIsNone(item.parent_id)
        self.assertEqual(item.primary_context_id, self.context.pk)
        self.assertEqual(item.task_pattern_id, pattern.pk)
        self.assertEqual(list(item.related_contexts.values_list("pk", flat=True)), [self.context.pk])

    def test_direct_serializer_rejects_unconfirmed_or_nonmanaged_pattern(self):
        item = WorkItem.objects.create(workspace=self.workspace, title="کار")
        pattern = TaskPattern.objects.create(
            workspace=self.workspace,
            context=self.context,
            title="الگو",
            definition="تعریف",
            status=TaskPattern.STATUS_PROPOSED,
        )
        serializer = WorkItemSerializer(
            instance=item,
            data={"task_pattern_id": str(pattern.pk)},
            partial=True,
            context={"workspace": self.workspace},
        )
        self.assertFalse(serializer.is_valid())

        pattern.status = TaskPattern.STATUS_CONFIRMED
        pattern.save(update_fields=["status"])
        self.context.scope_mode = PersonalContext.SCOPE_BUSY_ONLY
        self.context.save(update_fields=["scope_mode"])
        serializer = WorkItemSerializer(
            instance=item,
            data={"task_pattern_id": str(pattern.pk)},
            partial=True,
            context={"workspace": self.workspace},
        )
        self.assertFalse(serializer.is_valid())

    def test_through_model_create_and_delete_advance_item_revision(self):
        from graph.models import WorkItemContext

        item = WorkItem.objects.create(workspace=self.workspace, title="کار")
        first_revision = item.revision
        link = WorkItemContext.objects.create(
            workspace=self.workspace, work_item=item, context=self.context
        )
        item.refresh_from_db()
        self.assertEqual(item.revision, first_revision + 1)

        link.delete()
        item.refresh_from_db()
        self.assertEqual(item.revision, first_revision + 2)

    def test_task_schedule_keeps_planned_day_distinct_from_deadline(self):
        item = WorkItem.objects.create(workspace=self.workspace, title="ارائه")
        item.due_on = date(2026, 12, 10)
        item.save(update_fields=["due_on"])
        schedule = TaskSchedule.objects.create(
            workspace=self.workspace,
            work_item=item,
            planned_on=date(2026, 12, 8),
            timezone_name="Asia/Tehran",
        )

        self.assertEqual(item.due_on, date(2026, 12, 10))
        self.assertEqual(schedule.planned_on, date(2026, 12, 8))
        self.assertEqual(schedule.source, TaskSchedule.SOURCE_USER)
