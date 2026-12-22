from celery import shared_task


@shared_task(name="accounts.tasks.process_due_account_deletions", ignore_result=True)
def process_due_account_deletions():
    from .lifecycle import process_due_account_deletions as process

    return process()
