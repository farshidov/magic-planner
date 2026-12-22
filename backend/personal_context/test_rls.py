from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db import DatabaseError, connection, transaction
from django.test import TransactionTestCase
from django.utils import timezone

from automation.models import AutomationBatch, AutomationQuestion
from graph.models import WorkItem, WorkItemContext, Workspace
from interviews.models import InterviewSession, InterviewTurn
from personal_context.models import ContextFact, PersonalContext, PersonalProfile, TaskPattern
from planning.models import TaskSchedule


class AdaptiveTablesRlsTests(TransactionTestCase):
    reset_sequences = True

    @staticmethod
    def _set_context(user_id="", *, staff=False):
        with connection.cursor() as cursor:
            cursor.execute("SELECT set_config('app.user_id', %s, false)", [str(user_id)])
            cursor.execute("SELECT set_config('app.is_staff', %s, false)", ["1" if staff else "0"])

    def test_every_new_workspace_table_hides_foreign_rows_and_rejects_foreign_inserts(self):
        if connection.vendor != "postgresql":
            self.skipTest("PostgreSQL RLS integration test")
        with connection.cursor() as cursor:
            cursor.execute("SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user")
            if cursor.fetchone()[0]:
                self.skipTest("RLS must be tested with a non-bypass application role")

        User = get_user_model()
        self._set_context(staff=True)
        owner = User.objects.create_user(username="adaptive-rls-owner")
        outsider = User.objects.create_user(username="adaptive-rls-outsider")
        owner_ws = Workspace.objects.create(owner=owner)
        outsider_ws = Workspace.objects.create(owner=outsider)
        owner_context = PersonalContext.objects.create(
            workspace=owner_ws, kind="area", label="خانه"
        )
        outsider_context = PersonalContext.objects.create(
            workspace=outsider_ws, kind="area", label="خانهٔ دیگر"
        )
        owner_item = WorkItem.objects.create(workspace=owner_ws, title="کار خودم")
        outsider_item = WorkItem.objects.create(workspace=outsider_ws, title="کار دیگر")
        outsider_pattern = TaskPattern.objects.create(
            workspace=outsider_ws, context=outsider_context, title="الگوی دیگر"
        )
        outsider_session = InterviewSession.objects.create(
            workspace=outsider_ws,
            trigger="setup",
            state="confirmed",
            expires_at=timezone.now() + timedelta(days=1),
        )
        outsider_batch = AutomationBatch.objects.create(
            workspace=outsider_ws,
            policy_version="personal_automation_v1",
            idempotency_key="outsider-base",
        )

        self._set_context(owner.pk)
        owner_profile = PersonalProfile.objects.create(workspace=owner_ws)
        owner_pattern = TaskPattern.objects.create(
            workspace=owner_ws, context=owner_context, title="الگوی خودم"
        )
        owner_fact = ContextFact.objects.create(
            workspace=owner_ws,
            subject_id=str(owner_context.pk),
            field_key="context.label",
            typed_value={"value": "خانه"},
            source_kind="explicit",
            status="confirmed",
            confirmed_at=timezone.now(),
        )
        owner_session = InterviewSession.objects.create(
            workspace=owner_ws,
            trigger="setup",
            state="confirmed",
            expires_at=timezone.now() + timedelta(days=1),
        )
        owner_turn = InterviewTurn.objects.create(
            workspace=owner_ws,
            session=owner_session,
            client_event_id="owner-event",
            expires_at=timezone.now() + timedelta(hours=24),
        )
        owner_batch = AutomationBatch.objects.create(
            workspace=owner_ws,
            policy_version="personal_automation_v1",
            idempotency_key="owner-batch",
        )
        owner_question = AutomationQuestion.objects.create(
            workspace=owner_ws,
            work_item=owner_item,
            batch=owner_batch,
            text="کدام زمینه؟",
        )
        owner_item.primary_context = owner_context
        owner_item.save(update_fields=["primary_context"])
        owner_item.related_contexts.add(owner_context, through_defaults={"workspace": owner_ws})
        owner_schedule = TaskSchedule.objects.create(
            workspace=owner_ws,
            work_item=owner_item,
            planned_on=timezone.localdate(),
            timezone_name="Asia/Tehran",
        )

        self._set_context(outsider.pk)
        visible_rows = [
            PersonalProfile.objects.filter(pk=owner_profile.pk).exists(),
            PersonalContext.objects.filter(pk=owner_context.pk).exists(),
            TaskPattern.objects.filter(pk=owner_pattern.pk).exists(),
            ContextFact.objects.filter(pk=owner_fact.pk).exists(),
            InterviewSession.objects.filter(pk=owner_session.pk).exists(),
            InterviewTurn.objects.filter(pk=owner_turn.pk).exists(),
            AutomationBatch.objects.filter(pk=owner_batch.pk).exists(),
            AutomationQuestion.objects.filter(pk=owner_question.pk).exists(),
            WorkItemContext.objects.filter(work_item=owner_item, context=owner_context).exists(),
            TaskSchedule.objects.filter(pk=owner_schedule.pk).exists(),
        ]
        self.assertEqual(visible_rows, [False] * len(visible_rows))

        self._set_context("")
        self.assertFalse(PersonalProfile.objects.filter(pk=owner_profile.pk).exists())
        self.assertFalse(PersonalContext.objects.filter(pk=owner_context.pk).exists())
        self.assertFalse(TaskPattern.objects.filter(pk=owner_pattern.pk).exists())
        self.assertFalse(ContextFact.objects.filter(pk=owner_fact.pk).exists())
        self.assertFalse(InterviewSession.objects.filter(pk=owner_session.pk).exists())
        self.assertFalse(InterviewTurn.objects.filter(pk=owner_turn.pk).exists())
        self.assertFalse(AutomationBatch.objects.filter(pk=owner_batch.pk).exists())
        self.assertFalse(AutomationQuestion.objects.filter(pk=owner_question.pk).exists())
        self.assertFalse(WorkItemContext.objects.filter(work_item=owner_item, context=owner_context).exists())
        self.assertFalse(TaskSchedule.objects.filter(pk=owner_schedule.pk).exists())

        denied_creates = [
            lambda: PersonalProfile.objects.create(workspace=outsider_ws),
            lambda: PersonalContext.objects.create(workspace=outsider_ws, kind="area", label="blocked"),
            lambda: TaskPattern.objects.create(workspace=outsider_ws, context=outsider_context, title="blocked"),
            lambda: ContextFact.objects.create(workspace=outsider_ws, subject_id="x", field_key="x", source_kind="explicit"),
            lambda: InterviewSession.objects.create(workspace=outsider_ws, trigger="setup", expires_at=timezone.now() + timedelta(days=1)),
            lambda: InterviewTurn.objects.create(workspace=outsider_ws, session=outsider_session, client_event_id="blocked", expires_at=timezone.now() + timedelta(hours=1)),
            lambda: AutomationBatch.objects.create(workspace=outsider_ws, policy_version="v1", idempotency_key="blocked"),
            lambda: AutomationQuestion.objects.create(workspace=outsider_ws, work_item=outsider_item, batch=outsider_batch, text="blocked"),
            lambda: WorkItemContext.objects.bulk_create([
                WorkItemContext(workspace=outsider_ws, work_item=outsider_item, context=outsider_context)
            ]),
            lambda: TaskSchedule.objects.create(workspace=outsider_ws, work_item=outsider_item, planned_on=timezone.localdate()),
        ]
        for create in denied_creates:
            with self.subTest(create=create), self.assertRaises(DatabaseError):
                with transaction.atomic():
                    create()
        self._set_context()
