"""Calendar-day intentions are independent from true delivery deadlines."""
from datetime import date, datetime, time, timedelta

from django.db import transaction
from rest_framework import serializers


def personal_dates_enabled(workspace):
    from personal_context.models import PersonalProfile
    from django.conf import settings
    configured = getattr(settings, 'PERSONAL_AUTOMATION_POLICY_VERSION', 'personal_automation_v1')
    if getattr(workspace, 'personal_automation_policy_version', '') != configured:
        return False
    return PersonalProfile.objects.filter(workspace=workspace, policy_version=configured).exists()


def _time(value):
    return value if isinstance(value, time) else time.fromisoformat(str(value))


def has_schedule_overlap(workspace, day, start, duration, *, work_item=None):
    from .models import TaskSchedule

    if not duration:
        return False
    begin = datetime.combine(day, start)
    end = begin + timedelta(minutes=duration)
    others = TaskSchedule.objects.filter(
        workspace=workspace, planned_on=day, start_time__isnull=False,
        work_item__deleted_at__isnull=True,
    )
    if work_item:
        others = others.exclude(work_item=work_item)
    for other in others:
        other_start = datetime.combine(day, other.start_time)
        other_end = other_start + timedelta(minutes=other.duration_minutes or 0)
        if other.duration_minutes and begin < other_end and end > other_start:
            return True
    return False


def validate_task_schedule(workspace, data, *, work_item=None):
    from .models import SchedulingPreference
    day = data.get('planned_on')
    if isinstance(day, str):
        day = serializers.DateField().run_validation(day)
    start = data.get('start_time')
    duration = data.get('duration_minutes')
    if start and not duration:
        raise serializers.ValidationError({'duration_minutes': 'برای تعیین ساعت، مدت کار لازم است.'})
    if duration is not None and (isinstance(duration, bool) or not isinstance(duration, int) or not 1 <= duration <= 1440):
        raise serializers.ValidationError({'duration_minutes': 'مدت باید بین ۱ تا ۱۴۴۰ دقیقه باشد.'})
    if not isinstance(day, date):
        raise serializers.ValidationError({'planned_on': 'روز انجام معتبر لازم است.'})
    if start:
        try:
            start = _time(start)
        except (ValueError, TypeError):
            raise serializers.ValidationError({'start_time': 'ساعت معتبر نیست.'})
        begin = datetime.combine(day, start)
        end = begin + timedelta(minutes=duration)
        if end.date() != day:
            raise serializers.ValidationError({'start_time': 'بازه باید در یک روز باشد.'})
        prefs = SchedulingPreference.objects.filter(workspace=workspace).first()
        protected = prefs.protected_windows if prefs else []
        for row in protected:
            if int(row.get('weekday', 0)) == day.isoweekday() and start < _time(row['end']) and end.time() > _time(row['start']):
                raise serializers.ValidationError({'start_time': 'این ساعت با زمان اشغال شما تداخل دارد.'})
        working = [row for row in (prefs.working_windows if prefs else []) if int(row.get('weekday', 0)) == day.isoweekday()]
        if not working or not any(_time(row['start']) <= start and _time(row['end']) >= end.time() for row in working):
            raise serializers.ValidationError({'start_time': 'برای این ساعت، زمان آزاد تأییدشده نداریم.'})
        if has_schedule_overlap(workspace, day, start, duration, work_item=work_item):
            raise serializers.ValidationError({'start_time': 'این ساعت با برنامهٔ کار دیگری تداخل دارد.'})
    return {**data, 'planned_on': day, 'start_time': start, 'duration_minutes': duration}


@transaction.atomic
def save_task_schedule(work_item, data, *, source='user'):
    from graph.models import Workspace, WorkItem
    from .models import TaskSchedule
    # Workspace lock serializes overlap checks across different work items.
    Workspace.objects.select_for_update().get(pk=work_item.workspace_id)
    if work_item.okr_level not in {WorkItem.OKR_TASK, WorkItem.OKR_INITIATIVE}:
        raise serializers.ValidationError({'planned_on': 'روز انجام فقط برای وظیفه یا ابتکار است.'})
    if data.get('planned_on') is None:
        TaskSchedule.objects.filter(work_item=work_item, workspace=work_item.workspace).delete()
        return None
    validated = validate_task_schedule(work_item.workspace, data, work_item=work_item)
    schedule = TaskSchedule.objects.select_for_update().filter(work_item=work_item).first()
    fields = {key: validated[key] for key in ('planned_on', 'start_time', 'duration_minutes')}
    from graph.dates import zone_name_for_user
    fields.update(source=source, timezone_name=zone_name_for_user(work_item.workspace.owner), remind_basis=validated.get('remind_basis', 'planned'))
    if schedule:
        for key, value in fields.items():
            setattr(schedule, key, value)
        schedule.revision += 1
        schedule.save()
    else:
        schedule = TaskSchedule.objects.create(workspace=work_item.workspace, work_item=work_item, **fields)
    return schedule


def planned_day(item):
    from .models import TaskSchedule
    try:
        return item.task_schedule.planned_on
    except TaskSchedule.DoesNotExist:
        return None


CAPACITY_ACTIVE_STATUSES = ('not_started', 'in_progress')


def _week_start(day):
    # Local Persian week starts Saturday.
    return day - timedelta(days=(day.weekday() + 2) % 7)


def _capacity_message(context):
    return f'برنامهٔ این هفته از ظرفیت ترجیحی «{context.label}» بیشتر است.'


def context_capacity_warning(item):
    """Report soft capacity from main membership only, never related labels."""
    from .models import TaskSchedule
    if not item.primary_context_id:
        return None
    capacity = item.primary_context.weekly_capacity_minutes
    day = planned_day(item)
    if capacity is None or day is None:
        return None
    start = _week_start(day)
    schedules = TaskSchedule.objects.filter(workspace_id=item.workspace_id,
        work_item__primary_context_id=item.primary_context_id,
        work_item__status__in=CAPACITY_ACTIVE_STATUSES,
        work_item__deleted_at__isnull=True,
        planned_on__range=(start, start+timedelta(days=6)))
    minutes = sum(row.duration_minutes or row.work_item.estimated_minutes or 0 for row in schedules.select_related('work_item'))
    if minutes > capacity:
        return _capacity_message(item.primary_context)
    return None


def capacity_warnings_for(items, planned_days):
    """Same rule as ``context_capacity_warning`` for many items, in at most two queries.

    ``planned_days`` maps item id -> planned day (or None). Returns item id -> warning text
    for the items that are over capacity; others are absent.
    """
    from collections import defaultdict
    from personal_context.models import PersonalContext
    from .models import TaskSchedule

    wanted = [
        item for item in items
        if item.pk and item.primary_context_id and planned_days.get(item.pk) is not None
    ]
    if not wanted:
        return {}
    contexts = {
        ctx.pk: ctx
        for ctx in PersonalContext.objects.filter(
            pk__in={item.primary_context_id for item in wanted},
            weekly_capacity_minutes__isnull=False,
        )
    }
    wanted = [item for item in wanted if item.primary_context_id in contexts]
    if not wanted:
        return {}
    starts = [_week_start(planned_days[item.pk]) for item in wanted]
    totals = defaultdict(int)
    workspace_ids = {item.workspace_id for item in wanted}
    rows = TaskSchedule.objects.filter(
        workspace_id__in=workspace_ids,
        work_item__primary_context_id__in=list(contexts),
        work_item__status__in=CAPACITY_ACTIVE_STATUSES,
        work_item__deleted_at__isnull=True,
        planned_on__range=(min(starts), max(starts) + timedelta(days=6)),
    ).select_related('work_item')
    for row in rows:
        key = (row.workspace_id, row.work_item.primary_context_id, _week_start(row.planned_on))
        totals[key] += row.duration_minutes or row.work_item.estimated_minutes or 0
    warnings = {}
    for item, start in zip(wanted, starts):
        context = contexts[item.primary_context_id]
        if totals[(item.workspace_id, item.primary_context_id, start)] > context.weekly_capacity_minutes:
            warnings[item.pk] = _capacity_message(context)
    return warnings
