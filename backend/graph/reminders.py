"""In-app reminder inbox. Quiet hours suppress push, never Today."""

from .dates import in_quiet_hours, local_time, local_today
from .ranker import is_kr_stale

KIND_DUE_TODAY = "due_today"
KIND_OVERDUE = "overdue"
KIND_KR_STALE = "kr_stale"
KIND_WEEKLY_REVIEW = "weekly_review"

KIND_LABELS = {
    KIND_DUE_TODAY: "سررسید امروز",
    KIND_OVERDUE: "عقب‌افتاده",
    KIND_KR_STALE: "نتیجه کلیدی بدون به‌روزرسانی",
    KIND_WEEKLY_REVIEW: "وقت مرور هفتگی است",
}


def build_reminders(workspace, profile=None) -> list[dict]:
    today = local_today()
    quiet = False
    if profile:
        quiet = in_quiet_hours(profile.quiet_start, profile.quiet_end)

    from .models import WorkItem

    from planning.models import TaskSchedule

    from .lifecycle import live_chain_q

    # Same rule as Today: nothing under a closed goal, key result or initiative reminds.
    items = list(workspace.items.filter(status__in=WorkItem.STATUS_ACTIVE).filter(live_chain_q()))
    # One query for every schedule instead of one per item.
    schedules = {row.work_item_id: row for row in TaskSchedule.objects.filter(workspace=workspace, work_item__in=items)}
    seen = []

    def add(kind, item, title, *, ready=True):
        seen.append(
            {
                "kind": kind,
                "kind_label": KIND_LABELS.get(kind, kind),
                "work_item_id": str(item.id) if item else None,
                "title": title,
                "fire_on": today.isoformat(),
                # A time the user picked rings even in quiet hours (as the push does).
                "quiet_suppressed": quiet and not (item and item.remind_time),
                "ready": ready,
                "remind_time": item.remind_time.strftime("%H:%M") if item and item.remind_time else None,
            }
        )

    now_t = local_time()
    for item in items:
        if item.defer_on and item.defer_on > today:
            continue  # «برای بعد»: hidden from Today, so no reminder either
        schedule = schedules.get(item.pk)
        planned_row = False
        if schedule and schedule.remind_basis == 'planned' and schedule.planned_on == today:
            add('planned_today', item, item.title, ready=not item.remind_time or now_t >= item.remind_time)
            seen[-1]['kind_label'] = 'برنامهٔ امروز'
            seen[-1]['remind_basis'] = 'planned'
            planned_row = True
        if planned_row:
            # One alarm per item: a task planned for today rings at its planned hour even if
            # its deadline already passed (an extra «overdue» row rang early, or twice).
            if item.due_on and item.due_on < today:
                seen[-1]['late'] = True
        elif item.due_on == today:
            due_ready = True
            if item.remind_time:
                due_ready = now_t >= item.remind_time
            if not schedule or schedule.remind_basis == 'deadline':
                add(KIND_DUE_TODAY, item, item.title, ready=due_ready)
        elif item.due_on and item.due_on < today:
            add(KIND_OVERDUE, item, item.title)
        if is_kr_stale(item, today):
            add(KIND_KR_STALE, item, item.title)

    # Friday in Tehran (weekday() Friday=4) — recommended weekly review ritual.
    if today.weekday() == 4:
        add(KIND_WEEKLY_REVIEW, None, "مرور اهداف، نتایج کلیدی و وظایف")

    return seen
