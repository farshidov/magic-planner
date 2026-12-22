from celery import shared_task

from .services import schedule_daily_must_win_pushes, schedule_daily_pushes, schedule_item_pushes, schedule_release_pushes


@shared_task(name="push_notifications.tasks.schedule_daily_must_win_pushes", ignore_result=True)
def schedule_daily_must_win_pushes_task() -> int:
    # Keep the historical task name for deployed beat schedules while routing
    # new runs through the generic morning/night materializer.
    return schedule_daily_pushes()


@shared_task(name="push_notifications.tasks.schedule_daily_pushes", ignore_result=True)
def schedule_daily_pushes_task() -> int:
    return schedule_daily_pushes()


@shared_task(name="push_notifications.tasks.schedule_item_pushes", ignore_result=True)
def schedule_item_pushes_task() -> int:
    return schedule_item_pushes()


@shared_task(name="push_notifications.tasks.schedule_release_pushes", ignore_result=True)
def schedule_release_pushes_task() -> int:
    return schedule_release_pushes()



@shared_task(name="push_notifications.tasks.notify_staff_ai_quota", ignore_result=True)
def notify_staff_ai_quota_task(source: str = "") -> int:
    from .services import notify_staff_ai_quota

    return notify_staff_ai_quota(source)
