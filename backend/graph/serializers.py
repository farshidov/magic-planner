from rest_framework import serializers
from django.db import transaction

from .catalog import THEMES
from .dates import jalali_iso, jalali_pretty, local_today
from .defaults import apply_level_defaults
from .hierarchy import can_attach
from .models import WorkItem, Workspace
from .ranker import score_item
from .recurrence import RecurrenceNotDue, completion_available_on, ensure_completable, make_undo_token, spawn_next_occurrence
from . import lifecycle


class _BulkRows:
    """Per-list lookups so serializing N items costs a fixed number of queries."""

    MAX_IN = 500

    def __init__(self, items):
        from planning.models import TaskSchedule
        from planning.task_schedules import capacity_warnings_for
        from .models import WorkItemContext

        ids = {item.pk for item in items if item.pk}
        workspace_ids = {item.workspace_id for item in items if item.pk}

        def scoped(qs):
            # Whole-workspace lists filter by workspace instead of a huge IN (...) list.
            if len(ids) > self.MAX_IN:
                return qs.filter(workspace_id__in=workspace_ids)
            return qs.filter(work_item_id__in=ids)

        self.schedules = {
            row.work_item_id: row
            for row in scoped(TaskSchedule.objects.all()).only(
                "work_item_id", "workspace_id", "planned_on", "start_time", "duration_minutes", "remind_basis"
            )
            if row.work_item_id in ids
        }
        self.related = {}
        links = (
            scoped(WorkItemContext.objects.all())
            .order_by("context__created_at", "context__id")
            .values_list("work_item_id", "context_id")
        )
        for work_item_id, context_id in links:
            if work_item_id in ids:
                self.related.setdefault(work_item_id, []).append(context_id)
        parent_ids = {item.parent_id for item in items if item.parent_id}
        parent_qs = WorkItem.objects.all()
        parent_qs = parent_qs.filter(workspace_id__in=workspace_ids) if len(parent_ids) > self.MAX_IN else parent_qs.filter(pk__in=parent_ids)
        self.parent_titles = {pk: title for pk, title in parent_qs.values_list("pk", "title") if pk in parent_ids} if parent_ids else {}
        planned = {
            item.pk: (row.planned_on if (row := self.schedules.get(item.pk)) and row.workspace_id == item.workspace_id else None)
            for item in items
        }
        self.capacity = capacity_warnings_for(items, planned)
        self.snoozed = pending_snoozes(ids) if ids else {}
        self.chain = lifecycle.ChainIndex(workspace_ids) if workspace_ids else None

    def schedule_for(self, item):
        row = self.schedules.get(item.pk)
        return row if row is not None and row.workspace_id == item.workspace_id else None


def pending_snoozes(item_ids) -> dict:
    """Item id -> earliest pending snooze instant ("remind me again in N minutes").

    A snooze is its own delivery row and never changes the item's remind_time, so without
    this the card kept showing the old hour after a snooze.
    """
    from datetime import timedelta
    from django.utils import timezone
    from push_notifications.models import ItemPushDelivery
    from push_notifications.services import ITEM_PUSH_CATCHUP_MINUTES

    rows = ItemPushDelivery.objects.filter(
        work_item_id__in=list(item_ids),
        event_kind=ItemPushDelivery.EVENT_SNOOZE,
        status=ItemPushDelivery.STATUS_SCHEDULED,
        planned_for__gte=timezone.now() - timedelta(minutes=ITEM_PUSH_CATCHUP_MINUTES),
    ).values_list("work_item_id", "planned_for")
    earliest: dict = {}
    for item_id, planned_for in rows:
        if item_id not in earliest or planned_for < earliest[item_id]:
            earliest[item_id] = planned_for
    return earliest


class WorkItemListSerializer(serializers.ListSerializer):
    def to_representation(self, data):
        from django.db.models.manager import BaseManager

        rows = list(data.all() if isinstance(data, BaseManager) else data)
        self.child._bulk = _BulkRows(rows)
        try:
            return super().to_representation(rows)
        finally:
            self.child._bulk = None


class WorkItemSerializer(serializers.ModelSerializer):
    _bulk = None

    parent_id = serializers.UUIDField(required=False, allow_null=True)
    primary_context_id = serializers.UUIDField(required=False, allow_null=True)
    related_context_ids = serializers.ListField(child=serializers.UUIDField(), required=False, max_length=20)
    task_pattern_id = serializers.UUIDField(required=False, allow_null=True)
    planned_on = serializers.DateField(required=False, allow_null=True)
    schedule_start_time = serializers.TimeField(required=False, allow_null=True)
    schedule_duration_minutes = serializers.IntegerField(required=False, allow_null=True, min_value=1, max_value=1440)
    remind_basis = serializers.ChoiceField(choices=['planned', 'deadline'], required=False)
    capacity_warning = serializers.SerializerMethodField()
    jalali_due = serializers.SerializerMethodField()
    jalali_defer = serializers.SerializerMethodField()
    jalali_start = serializers.SerializerMethodField()
    jalali_end = serializers.SerializerMethodField()
    today_kind = serializers.SerializerMethodField()
    score = serializers.SerializerMethodField()
    children_count = serializers.SerializerMethodField()
    spawned_id = serializers.SerializerMethodField()
    recurrence_undo_token = serializers.SerializerMethodField()
    spawned_due_on = serializers.SerializerMethodField()
    snoozed_until = serializers.SerializerMethodField()
    parent_title = serializers.SerializerMethodField()
    routine_state = serializers.SerializerMethodField()
    completion_available_on = serializers.DateField(read_only=True)
    routine_action = serializers.ChoiceField(choices=["early"], required=False, write_only=True)
    closure_undo_token = serializers.SerializerMethodField()
    stopped_routines = serializers.SerializerMethodField()
    resumed_routines = serializers.SerializerMethodField()
    estimated_minutes = serializers.IntegerField(required=False, allow_null=True, min_value=1, max_value=1440)

    class Meta:
        model = WorkItem
        list_serializer_class = WorkItemListSerializer
        fields = [
            "id",
            "revision", "primary_context_id", "related_context_ids", "task_pattern_id",
            "planned_on", "schedule_start_time", "schedule_duration_minutes", "remind_basis",
            "capacity_warning",
            "title",
            "body",
            "parent_id",
            "parent_title",
            "okr_level",
            "is_project",
            "status",
            "due_on",
            "defer_on",
            "start_on",
            "end_on",
            "remind_time",
            "jalali_due",
            "jalali_defer",
            "jalali_start",
            "jalali_end",
            "theme",
            "priority",
            "okr_status",
            "urgency",
            "importance",
            "estimated_minutes",
            "metric_target",
            "metric_current",
            "metric_unit",
            "metric_current_changed_at",
            "user_pin_rank",
            "recurrence",
            "recurrence_anchor",
            "created_at",
            "updated_at",
            "today_kind",
            "score",
            "children_count",
            "spawned_id",
            "recurrence_undo_token",
            "spawned_due_on",
            "snoozed_until",
            "series_id",
            "completed_at",
            "recurrence_stop_reason",
            "recurrence_stopped_at",
            "recurrence_stopped_from",
            "routine_state",
            "completion_available_on",
            "routine_action",
            "closure_undo_token",
            "stopped_routines",
            "resumed_routines",
        ]
        read_only_fields = [
            "id",
            "revision",
            "created_at",
            "updated_at",
            "metric_current_changed_at",
            "jalali_due",
            "jalali_defer",
            "jalali_start",
            "jalali_end",
            "today_kind",
            "score",
            "children_count",
            "spawned_id",
            "recurrence_undo_token",
            "spawned_due_on",
            "snoozed_until",
            "parent_title",
            "series_id",
            "completed_at",
            "recurrence_stop_reason",
            "recurrence_stopped_at",
            "recurrence_stopped_from",
            "routine_state",
            "completion_available_on",
            "closure_undo_token",
            "stopped_routines",
            "resumed_routines",
        ]

    def get_jalali_due(self, obj):
        return {"iso": jalali_iso(obj.due_on), "pretty": jalali_pretty(obj.due_on)}

    def get_capacity_warning(self, obj):
        if self._bulk is not None:
            return self._bulk.capacity.get(obj.pk)
        from planning.task_schedules import context_capacity_warning
        return context_capacity_warning(obj)

    def get_jalali_defer(self, obj):
        return {"iso": jalali_iso(obj.defer_on), "pretty": jalali_pretty(obj.defer_on)}

    def get_jalali_start(self, obj):
        return {"iso": jalali_iso(obj.start_on), "pretty": jalali_pretty(obj.start_on)}

    def get_jalali_end(self, obj):
        return {"iso": jalali_iso(obj.end_on), "pretty": jalali_pretty(obj.end_on)}

    def get_today_kind(self, obj):
        if obj.okr_level == WorkItem.OKR_KEY_RESULT:
            return "update_current"
        return "action"

    def get_score(self, obj):
        today = self.context.get("today") or local_today()
        return score_item(obj, today)

    def get_children_count(self, obj):
        ann = getattr(obj, "children_count_ann", None)
        if ann is not None:
            return ann
        return obj.children.count()

    def get_parent_title(self, obj):
        if not obj.parent_id:
            return None
        if self._bulk is not None:
            return self._bulk.parent_titles.get(obj.parent_id)
        parent = obj.parent
        return parent.title if parent is not None and parent.deleted_at is None else None

    def get_routine_state(self, obj):
        if self._bulk is not None and self._bulk.chain is not None:
            return self._bulk.chain.state(obj)
        return lifecycle.routine_state(obj)

    def get_closure_undo_token(self, obj):
        return getattr(obj, "_closure_undo_token", None)

    def get_stopped_routines(self, obj):
        stopped = getattr(obj, "_stopped_routines", None)
        return [row["id"] for row in stopped] if stopped else None

    def get_resumed_routines(self, obj):
        return getattr(obj, "_resumed_routines", None)

    def get_recurrence_undo_token(self, obj):
        return getattr(obj, "_recurrence_undo_token", None)

    def get_spawned_id(self, obj):
        spawned = getattr(obj, "_spawned_id", None)
        return str(spawned) if spawned else None

    def get_snoozed_until(self, obj):
        """When a pending snooze will remind again (ISO instant), else null."""
        if not obj.pk or obj.status not in WorkItem.STATUS_ACTIVE:
            return None
        if self._bulk is not None:
            instant = self._bulk.snoozed.get(obj.pk)
        else:
            instant = pending_snoozes([obj.pk]).get(obj.pk)
        return instant.isoformat() if instant else None

    def get_spawned_due_on(self, obj):
        """The day the new recurring copy is for (due date, else planned day)."""
        day = getattr(obj, "_spawned_due_on", None)
        return day.isoformat() if day else None

    def validate_urgency(self, value):
        if value is not None and value not in (1, 2, 3):
            raise serializers.ValidationError("urgency باید ۱ یا ۳ باشد.")
        return value

    def validate_importance(self, value):
        if value is not None and value not in (1, 2, 3):
            raise serializers.ValidationError("importance باید ۱ یا ۳ باشد.")
        return value

    def validate_theme(self, value):
        if value and value not in THEMES:
            raise serializers.ValidationError("تم از فهرست شیت نیست.")
        return value or ""

    def validate_priority(self, value):
        allowed = {c[0] for c in WorkItem.PRIORITY_CHOICES} | {""}
        if value and value not in allowed:
            raise serializers.ValidationError("اولویت نامعتبر است.")
        return value or ""

    def validate_recurrence(self, value):
        allowed = {c[0] for c in WorkItem.RECUR_CHOICES}
        if value not in allowed:
            raise serializers.ValidationError("تکرار نامعتبر است.")
        return value

    def validate_okr_status(self, value):
        allowed = {c[0] for c in WorkItem.KR_STATUS_CHOICES} | {""}
        if value and value not in allowed:
            raise serializers.ValidationError("وضعیت نتیجه کلیدی نامعتبر است.")
        return value or ""

    def to_internal_value(self, data):
        if isinstance(data, dict) and data.get("status") == "open":
            data = {**data, "status": WorkItem.STATUS_IN_PROGRESS}
        return super().to_internal_value(data)

    def validate(self, attrs):
        instance = getattr(self, "instance", None)
        if instance and instance.status == WorkItem.STATUS_DECOMPOSED and attrs:
            raise serializers.ValidationError("این کار پس از خرد شدن فقط برای مشاهده در دسترس است.")
        if attrs.get("status") == WorkItem.STATUS_DECOMPOSED and (instance is None or instance.status != WorkItem.STATUS_DECOMPOSED):
            raise serializers.ValidationError({"status": "وضعیت خردشده فقط با تأیید پیشنهاد خرد کردن ثبت می‌شود."})
        parent_id = attrs.get("parent_id", serializers.empty)
        parent = instance.parent if instance else None
        if parent_id is not serializers.empty:
            if parent_id is None:
                parent = None
                attrs["parent"] = None
            else:
                workspace = self.context["workspace"]
                try:
                    parent = WorkItem.objects.get(pk=parent_id, workspace=workspace)
                except WorkItem.DoesNotExist:
                    raise serializers.ValidationError({"parent_id": "والد پیدا نشد."})
                if instance and instance.would_cycle(parent):
                    raise serializers.ValidationError({"parent_id": "این والد یک حلقه در درخت می‌سازد."})
                attrs["parent"] = parent
        child_level = attrs.get("okr_level")
        if child_level is None:
            child_level = instance.okr_level if instance else WorkItem.OKR_TASK
        parent_level = parent.okr_level if parent else None
        if not can_attach(child_level, parent_level):
            raise serializers.ValidationError(
                {"parent_id": "این لایه زیر آن والد مجاز نیست. هدف ← نتیجه کلیدی ← ابتکار عمل ← وظیفه."}
            )
        if instance and instance.okr_level != child_level:
            self._validate_child_edges(instance, child_level)
        estimate = attrs.get("estimated_minutes", instance.estimated_minutes if instance else None)
        effective_level = child_level
        if estimate is not None and effective_level != WorkItem.OKR_TASK:
            raise serializers.ValidationError({"estimated_minutes": "برآورد زمان فقط برای وظیفه ثبت می‌شود."})
        # Personal references are validated during ``is_valid`` as well as in
        # the save path.  This keeps a direct API serializer from accepting a
        # proposed pattern (or one attached to a busy-only context) and only
        # failing later when the object is written.
        workspace = self.context.get("workspace")
        if workspace is not None:
            from personal_context.models import PersonalContext, TaskPattern

            if attrs.get("primary_context_id") and (instance is None or attrs["primary_context_id"] != instance.primary_context_id):
                if not PersonalContext.objects.filter(
                    pk=attrs["primary_context_id"],
                    workspace=workspace,
                    status=PersonalContext.STATUS_ACTIVE,
                    scope_mode=PersonalContext.SCOPE_MANAGED,
                ).exists():
                    raise serializers.ValidationError({"primary_context_id": "زمینهٔ اصلی قابل استفاده نیست."})
            if attrs.get("task_pattern_id") and (instance is None or attrs["task_pattern_id"] != instance.task_pattern_id):
                if not TaskPattern.objects.filter(
                    pk=attrs["task_pattern_id"],
                    workspace=workspace,
                    status=TaskPattern.STATUS_CONFIRMED,
                    context__workspace=workspace,
                    context__status=PersonalContext.STATUS_ACTIVE,
                    context__scope_mode=PersonalContext.SCOPE_MANAGED,
                ).exists():
                    raise serializers.ValidationError({"task_pattern_id": "الگوی کار تأییدشده و قابل‌مدیریت نیست."})
        if attrs.pop("routine_action", None) == "early":
            # The initiative sheet can finish an occurrence early without moving its due date.
            # Tasks use execution.record_checkin, which also handles undoing an ended series.
            if (not instance or instance.okr_level != WorkItem.OKR_INITIATIVE
                    or instance.recurrence not in lifecycle.RECURRING
                    or instance.status not in WorkItem.STATUS_ACTIVE
                    or attrs != {"status": WorkItem.STATUS_DONE}):
                raise serializers.ValidationError({"routine_action": "این نوبت برای انجام زودتر در دسترس نیست."})
        elif instance and instance.status != WorkItem.STATUS_DONE and attrs.get("status") == WorkItem.STATUS_DONE:
            self._validate_recurring_done(instance, attrs)
        lifecycle.guard_write(instance, attrs, allow_stopped=bool(self.context.get("closure_undo")))
        return attrs

    @staticmethod
    def _validate_recurring_done(instance, attrs):
        """Refuse completing a recurring copy whose period has not started (see graph.recurrence)."""
        from planning.task_schedules import planned_day

        due_on = attrs.get("due_on", instance.due_on)
        day = due_on if due_on is not None else attrs.get("planned_on", planned_day(instance))
        try:
            ensure_completable(
                instance,
                recurrence=attrs.get("recurrence", instance.recurrence),
                okr_level=attrs.get("okr_level", instance.okr_level),
                day=day,
            )
        except RecurrenceNotDue as error:
            raise serializers.ValidationError({"status": error.detail})

    def _validate_child_edges(self, item, level):
        child_levels = WorkItem.objects.filter(workspace_id=item.workspace_id, parent=item).values_list("okr_level", flat=True).distinct()
        if any(not can_attach(child_level, level) for child_level in child_levels):
            raise serializers.ValidationError({"okr_level": "این لایه با فرزندان فعلی کارت سازگار نیست."})

    def _lock_hierarchy(self, validated, instance=None):
        workspace = self.context["workspace"]
        Workspace.objects.select_for_update().get(pk=workspace.pk)
        if instance is not None:
            instance = WorkItem.objects.select_for_update().filter(workspace=workspace, pk=instance.pk).first()
            if instance is None:
                raise serializers.ValidationError({"id": "کارت پیدا نشد."})
        parent_id = validated.get("parent_id", instance.parent_id if instance else None)
        level = validated.get("okr_level", instance.okr_level if instance else WorkItem.OKR_TASK)
        parent = None
        if parent_id is not None:
            parent = WorkItem.objects.filter(pk=parent_id, workspace=workspace).first()
            if parent is None:
                raise serializers.ValidationError({"parent_id": "والد پیدا نشد."})
            if not can_attach(level, parent.okr_level) or (instance and instance.would_cycle(parent)):
                raise serializers.ValidationError({"parent_id": "این لایه زیر آن والد مجاز نیست."})
        if "parent_id" in validated:
            validated["parent"] = parent
        if instance and level != instance.okr_level:
            self._validate_child_edges(instance, level)
        return instance

    def to_representation(self, instance):
        from planning.models import TaskSchedule
        # Transient schedule fields are not WorkItem columns. Lists read them from
        # one batched lookup; a single item (often just written) re-reads them.
        bulk = self._bulk
        if bulk is not None:
            schedule = bulk.schedule_for(instance)
        else:
            schedule = TaskSchedule.objects.filter(work_item=instance, workspace_id=instance.workspace_id).first()
        instance.planned_on = schedule.planned_on if schedule else None
        instance.completion_available_on = completion_available_on(instance.recurrence, instance.due_on or instance.planned_on)
        instance.schedule_start_time = schedule.start_time if schedule else None
        instance.schedule_duration_minutes = schedule.duration_minutes if schedule else None
        instance.remind_basis = schedule.remind_basis if schedule else 'deadline'
        if bulk is not None:
            instance.related_context_ids = list(bulk.related.get(instance.pk, []))
        else:
            instance.related_context_ids = list(instance.related_contexts.values_list('pk', flat=True))
        return super().to_representation(instance)

    def _personal_fields(self, validated, instance=None):
        from personal_context.models import PersonalContext, TaskPattern
        workspace = self.context['workspace']
        related = validated.pop('related_context_ids', None)
        if instance:
            for field in ('primary_context_id', 'task_pattern_id'):
                if field in validated and validated[field] == getattr(instance, field):
                    validated.pop(field)
        for field, model in [('primary_context_id', PersonalContext), ('task_pattern_id', TaskPattern)]:
            value = validated.get(field)
            if value and not model.objects.filter(pk=value, workspace=workspace).exists():
                raise serializers.ValidationError({field: 'این مورد در فضای کاری شما وجود ندارد.'})
        pattern_id = validated.get('task_pattern_id')
        if pattern_id and not TaskPattern.objects.filter(
            pk=pattern_id,
            workspace=workspace,
            status=TaskPattern.STATUS_CONFIRMED,
            context__workspace=workspace,
            context__status=PersonalContext.STATUS_ACTIVE,
            context__scope_mode=PersonalContext.SCOPE_MANAGED,
        ).exists():
            raise serializers.ValidationError({'task_pattern_id': 'الگوی کار تأییدشده و قابل‌مدیریت نیست.'})
        primary = validated.get('primary_context_id', instance.primary_context_id if instance else None)
        if related is not None:
            retained = set(instance.related_contexts.values_list('pk', flat=True)) if instance else set()
            added = set(related) - retained
            if len(set(related)) != len(related) or primary in related or (
                added and PersonalContext.objects.filter(
                    pk__in=added, workspace=workspace, status='active', scope_mode='managed',
                ).count() != len(added)
            ):
                raise serializers.ValidationError({'related_context_ids': 'زمینه‌های مرتبط معتبر نیستند.'})
        if 'primary_context_id' in validated and primary and not PersonalContext.objects.filter(pk=primary, workspace=workspace, status='active', scope_mode='managed').exists():
            raise serializers.ValidationError({'primary_context_id': 'زمینهٔ اصلی قابل استفاده نیست.'})
        schedule_keys = {'planned_on', 'schedule_start_time', 'schedule_duration_minutes', 'remind_basis'}
        schedule = {key: validated.pop(key) for key in list(schedule_keys) if key in validated}
        return related, schedule

    def _save_personal(self, item, related, schedule):
        if related is not None:
            item.related_contexts.set(related, through_defaults={'workspace': self.context['workspace']})
        if schedule:
            from planning.task_schedules import save_task_schedule
            from planning.models import TaskSchedule
            current = TaskSchedule.objects.filter(work_item=item).first()
            save_task_schedule(item, {
                'planned_on': schedule.get('planned_on', current.planned_on if current else None),
                'start_time': schedule.get('schedule_start_time', current.start_time if current else None),
                'duration_minutes': schedule.get('schedule_duration_minutes', current.duration_minutes if current else None),
                'remind_basis': schedule.get('remind_basis', current.remind_basis if current else 'planned'),
            }, source=self.context.get('schedule_source', 'user'))

    @transaction.atomic
    def create(self, validated):
        if validated.get("parent_id") is not None or "planned_on" in validated:
            self._lock_hierarchy(validated)
        user_fields = set(validated)
        related, schedule = self._personal_fields(validated)
        validated.pop("parent_id", None)
        validated["workspace"] = self.context["workspace"]
        validated.pop("id", None)
        validated = apply_level_defaults(validated, instance=None)
        if not self.context.get('automation_actor'):
            validated['field_provenance'] = {key: {'source': 'user'} for key in user_fields}
        # Null is intentional under the new policy; legacy defaults remain above.
        if schedule.get('planned_on') and self.initial_data.get('due_on') is None:
            validated['due_on'] = None
        item = super().create(validated)
        self._save_personal(item, related, schedule)
        return item

    @transaction.atomic
    def update(self, instance, validated):
        if "okr_level" in validated or "parent_id" in validated:
            instance = self._lock_hierarchy(validated, instance)
        user_fields = set(validated)
        related, schedule = self._personal_fields(validated, instance)
        validated.pop("parent_id", None)
        validated.pop("id", None)
        previous = instance.status
        # A manually finished series can reopen as a standalone task.
        if (previous == WorkItem.STATUS_DONE and instance.recurrence_stopped_from
                and not instance.recurrence_stop_reason and validated.get("status") in WorkItem.STATUS_ACTIVE):
            instance.recurrence_stopped_from = ""
        reminder_before = (instance.remind_time, instance.due_on)
        validated = apply_level_defaults(validated, instance=instance)
        if not self.context.get('automation_actor'):
            validated['field_provenance'] = {**instance.field_provenance, **{key: {'source': 'user'} for key in user_fields}}
        item = super().update(instance, validated)
        self._save_personal(item, related, schedule)
        if (item.remind_time, item.due_on) != reminder_before:
            # A time picked on purpose replaces an earlier "remind me again in N minutes".
            from push_notifications.models import ItemPushDelivery
            ItemPushDelivery.objects.filter(
                work_item=item, event_kind=ItemPushDelivery.EVENT_SNOOZE, status=ItemPushDelivery.STATUS_SCHEDULED,
            ).update(status=ItemPushDelivery.STATUS_SKIPPED, error_code="reminder_rescheduled")
        receipt = lifecycle.after_status_change(item, previous, undoing=bool(self.context.get("closure_undo")))
        if receipt.get("stopped"):
            item._stopped_routines = receipt["stopped"]
        if receipt.get("resumed"):
            item._resumed_routines = receipt["resumed"]
        if previous != WorkItem.STATUS_DONE and item.status == WorkItem.STATUS_DONE:
            spawned = spawn_next_occurrence(item)
            if spawned is not None:
                item._spawned_id = spawned.pk
                item._recurrence_undo_token = make_undo_token(item, spawned.pk, previous)
                item._spawned_due_on = spawned._occurrence_day
        if receipt.get("stopped"):
            item.refresh_from_db(fields=["revision"])
            item._closure_undo_token = lifecycle.make_closure_token(item, previous, receipt["stopped"])
        return item


class CurrentSerializer(serializers.Serializer):
    metric_current = serializers.FloatField(required=False)
    transcript = serializers.CharField(required=False, allow_blank=True)

    def validate(self, attrs):
        if attrs.get("metric_current") is None and not attrs.get("transcript"):
            raise serializers.ValidationError("metric_current یا transcript لازم است.")
        value = attrs.get("metric_current")
        if value is not None and value < 0:
            raise serializers.ValidationError("فعلی نمی‌تواند منفی باشد.")
        return attrs


class PackSerializer(serializers.Serializer):
    packs = serializers.ListField(
        child=serializers.ChoiceField(choices=["okr"]),
        allow_empty=False,
    )


class CaptureSerializer(serializers.Serializer):
    title = serializers.CharField(required=False, allow_blank=True, default="")
    transcript = serializers.CharField(required=False, allow_blank=True, default="")
    focus_id = serializers.UUIDField(required=False, allow_null=True)
    due_on = serializers.DateField(required=False, allow_null=True)
    planned_on = serializers.DateField(required=False, allow_null=True)
    remind_time = serializers.TimeField(required=False, allow_null=True)
    idempotency_key = serializers.CharField(required=False, allow_blank=True, max_length=64)

    def validate(self, attrs):
        if not (attrs.get("title") or attrs.get("transcript")):
            raise serializers.ValidationError("title یا transcript لازم است.")
        return attrs


class CoachSerializer(serializers.Serializer):
    title = serializers.CharField()
    okr_level = serializers.ChoiceField(
        choices=[c[0] for c in WorkItem.OKR_CHOICES],
        required=False,
        allow_null=True,
    )
    is_project = serializers.BooleanField(required=False, default=False)
    parent_id = serializers.UUIDField(required=False, allow_null=True)


class SaySerializer(serializers.Serializer):
    text = serializers.CharField(required=False, allow_blank=True, default="")
    chip = serializers.ChoiceField(
        choices=["mine", "create", "edit", "chore"],
        required=False,
        default="create",
    )


class RealtimeOfferSerializer(serializers.Serializer):
    interview_session_id = serializers.UUIDField(required=False, allow_null=True)
    # Trailing CRLF is part of SDP; DRF must not trim it (OpenAI EOF otherwise).
    sdp = serializers.CharField(trim_whitespace=False)
    chip = serializers.ChoiceField(
        choices=["mine", "create", "edit", "chore"],
        required=False,
        default="create",
    )


class RealtimeSessionEndSerializer(serializers.Serializer):
    session_id = serializers.CharField(max_length=160)
    terminal_usage = serializers.JSONField(required=False, allow_null=True)


class RealtimeDelegateSerializer(serializers.Serializer):
    interview_session_id = serializers.UUIDField(required=False, allow_null=True)
    session_id = serializers.CharField(max_length=160)
    delegation_id = serializers.CharField(max_length=160)
    text = serializers.CharField(max_length=2000)
    chip = serializers.ChoiceField(choices=["mine", "create", "edit", "chore"], default="create")
    history = serializers.ListField(child=serializers.CharField(max_length=1000), max_length=12, default=list)


class RealtimeRouteConfirmSerializer(serializers.Serializer):
    session_id = serializers.CharField(max_length=160)
    delegation_id = serializers.CharField(max_length=160)
    route = serializers.ChoiceField(choices=["talk", "mine", "create", "edit", "chore", "memory"])
    text = serializers.CharField(max_length=2000)


class PrefsSerializer(serializers.Serializer):
    realtime_voice = serializers.CharField(required=False)
    realtime_thinking = serializers.CharField(required=False)
    assistant_model = serializers.CharField(required=False)


class CoachToolSerializer(serializers.Serializer):
    name = serializers.CharField()
    arguments = serializers.JSONField(required=False)


class MemoryWriteSerializer(serializers.Serializer):
    content = serializers.CharField(max_length=500)


class ApplyDraftSerializer(serializers.Serializer):
    resolve_decision = serializers.BooleanField(required=False, default=False)
    idempotency_key = serializers.CharField(
        required=False, allow_blank=True, default="", max_length=64
    )
    accepted = serializers.DictField(required=False)


class ProposeAttachSerializer(serializers.Serializer):
    child_id = serializers.UUIDField()
    parent_id = serializers.UUIDField()
    previous_draft_id = serializers.UUIDField(required=False, allow_null=True)
    idempotency_key = serializers.CharField(required=False, allow_blank=True, max_length=64)


class PinSerializer(serializers.Serializer):
    item_id = serializers.UUIDField()
    rank = serializers.IntegerField()


class FocusSerializer(serializers.Serializer):
    focus_id = serializers.UUIDField(required=False, allow_null=True)
