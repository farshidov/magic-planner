from datetime import timedelta

from workgraph.testing import bind_fixture_owner
from rest_framework_simplejwt.tokens import AccessToken
from workgraph.testing import FixtureAPIClient
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from accounts.models import Profile
from graph.models import WorkItem, Workspace
from graph.ranker import is_actionable, score_item


class PersonalDateTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="personal-date")
        Profile.objects.update_or_create(user=self.user, defaults={"email_verified_at": timezone.now()})
        bind_fixture_owner(self.user)
        self.ws = Workspace.objects.create(owner=self.user)
        self.client = FixtureAPIClient()
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {AccessToken.for_user(self.user)}")

    def enable(self):
        from personal_context.models import PersonalProfile
        profile = PersonalProfile.objects.create(workspace=self.ws, policy_version="personal_automation_v1")
        self.ws.personal_automation_policy_version = "personal_automation_v1"
        self.ws.save(update_fields=["personal_automation_policy_version"])
        return profile

    @override_settings(PERSONAL_INTERVIEW_ENABLED=True)
    def test_migrated_capture_has_planned_day_without_deadline(self):
        self.enable()
        response = self.client.post('/api/capture/', {'title': 'گزارش را آماده کنم'}, format='json')
        self.assertEqual(response.status_code, 200)
        proposal = response.data['proposal']
        self.assertIsNone(proposal['due_on'])
        self.assertEqual(proposal['planned_on'], timezone.localdate().isoformat())
        applied = self.client.post(f"/api/drafts/{response.data['draft_id']}/apply/", {'accepted': proposal}, format='json')
        self.assertEqual(applied.status_code, 201, applied.data)
        self.assertIsNone(applied.data['due_on'])
        self.assertEqual(applied.data['planned_on'], timezone.localdate().isoformat())

    def test_legacy_capture_still_defaults_deadline(self):
        response = self.client.post('/api/capture/', {'title': 'گزارش'}, format='json')
        self.assertEqual(response.data['proposal']['due_on'], timezone.localdate().isoformat())

    def test_planned_past_is_actionable_but_not_overdue_score(self):
        from planning.models import TaskSchedule
        today = timezone.localdate()
        item = WorkItem.objects.create(workspace=self.ws, title='گزارش', okr_level='task', urgency=1, importance=1)
        TaskSchedule.objects.create(workspace=self.ws, work_item=item, planned_on=today-timedelta(days=5))
        self.assertTrue(is_actionable(item, today))
        self.assertEqual(score_item(item, today), 5)
        item.task_schedule.planned_on = today
        item.task_schedule.save()
        self.assertEqual(score_item(item, today), 13)
        item.due_on = today
        self.assertEqual(score_item(item, today), 13)

    def test_schedule_rejects_busy_overlap_and_unknown_duration(self):
        from planning.task_schedules import validate_task_schedule
        from planning.models import SchedulingPreference
        from rest_framework.exceptions import ValidationError
        today = timezone.localdate()
        SchedulingPreference.objects.create(workspace=self.ws, protected_windows=[{'weekday': today.isoweekday(), 'start': '09:00', 'end': '12:00'}])
        with self.assertRaises(ValidationError):
            validate_task_schedule(self.ws, {'planned_on': today, 'start_time': '10:00', 'duration_minutes': 30})
        with self.assertRaises(ValidationError):
            validate_task_schedule(self.ws, {'planned_on': today, 'start_time': '13:00'})

    def test_recurring_planned_task_keeps_context_without_inventing_deadline(self):
        from planning.models import TaskSchedule
        from personal_context.models import PersonalContext
        from graph.recurrence import spawn_next_occurrence
        context = PersonalContext.objects.create(workspace=self.ws, kind='area', label='شخصی')
        task = WorkItem.objects.create(workspace=self.ws, title='ورزش', okr_level='task', recurrence='daily', primary_context=context)
        day = timezone.localdate()
        TaskSchedule.objects.create(workspace=self.ws, work_item=task, planned_on=day, remind_basis='planned')
        spawned = spawn_next_occurrence(task)
        self.assertIsNone(spawned.due_on)
        self.assertEqual(spawned.primary_context_id, context.pk)
        self.assertEqual(spawned.task_schedule.planned_on, day+timedelta(days=1))
        self.assertIsNone(spawn_next_occurrence(task))

    def test_two_named_days_preserve_execution_and_delivery_meanings(self):
        from datetime import date
        from graph.dates import parse_personal_dates
        # Saturday: work Monday, deliver Tuesday.
        _, planned, due = parse_personal_dates('دوشنبه انجام بدم، سه‌شنبه تحویل بدم', date(2026, 11, 14))
        self.assertEqual(planned, date(2026, 11, 16))
        self.assertEqual(due, date(2026, 11, 17))


    def test_archived_primary_context_does_not_block_status_change(self):
        from personal_context.models import PersonalContext
        context = PersonalContext.objects.create(workspace=self.ws, kind='area', label='شخصی', status='archived')
        task = WorkItem.objects.create(workspace=self.ws, title='ورزش', okr_level='task', primary_context=context)
        response = self.client.patch(f'/api/items/{task.pk}/', {'status': 'done'}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['primary_context_id'], str(context.pk))
        echoed = self.client.patch(
            f'/api/items/{task.pk}/', {'primary_context_id': str(context.pk)}, format='json')
        self.assertEqual(echoed.status_code, 200, echoed.data)
        other = WorkItem.objects.create(workspace=self.ws, title='گزارش', okr_level='task')
        added = self.client.patch(
            f'/api/items/{other.pk}/', {'primary_context_id': str(context.pk)}, format='json')
        self.assertEqual(added.status_code, 400, added.data)

    def test_restore_releases_conflicting_schedule_and_preserves_deadline(self):
        from graph.trash import restore_batch, soft_delete
        from planning.models import SchedulingPreference, TaskSchedule
        from planning.task_schedules import save_task_schedule
        day = timezone.localdate()
        SchedulingPreference.objects.create(
            workspace=self.ws, working_windows=[{'weekday': day.isoweekday(), 'start': '09:00', 'end': '12:00'}])
        first = WorkItem.objects.create(workspace=self.ws, title='ورزش', okr_level='task', due_on=day)
        second = WorkItem.objects.create(workspace=self.ws, title='گزارش', okr_level='task')
        slot = {'planned_on': day, 'start_time': '10:00', 'duration_minutes': 30}
        save_task_schedule(first, slot)
        batch = soft_delete(first)
        save_task_schedule(second, slot)
        result = restore_batch(self.ws, batch['batch_id'])
        self.assertEqual(result['unscheduled_ids'], [str(first.pk)])
        self.assertFalse(TaskSchedule.objects.filter(work_item=first).exists())
        self.assertEqual(WorkItem.objects.get(pk=first.pk).due_on, day)
