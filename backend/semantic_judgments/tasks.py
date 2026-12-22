from celery import shared_task

from .services import evaluate_must_win_shadow


@shared_task(name="semantic_judgments.tasks.evaluate_must_win_shadow_task", ignore_result=True)
def evaluate_must_win_shadow_task(judgment_id, workspace_id, user_id, task_id, day):
    return evaluate_must_win_shadow(
        judgment_id=judgment_id,
        workspace_id=workspace_id,
        user_id=user_id,
        task_id=task_id,
        day=day,
    )
