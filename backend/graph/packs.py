"""Pack install: known empty OKR template, never fake metrics."""

from datetime import timedelta

from django.db import transaction

from .dates import local_today
from .models import PackInstall, WorkItem, Workspace

OKR_PLACEHOLDER_TITLE = "هدف سه‌ماهه خود را اینجا بنویسید"

PACK_COPY = {
    "okr": {
        "name": "اهداف",
        "empty_today": "هنوز کاری برای امروز نیست.",
        "cta_tree": "سلسله مراتب",
        "cta_inbox": "سلسله مراتب",
    },
}


@transaction.atomic
def install_pack(workspace: Workspace, pack: str) -> PackInstall:
    if pack != PackInstall.PACK_OKR:
        raise ValueError("unknown pack")
    Workspace.objects.select_for_update().get(pk=workspace.pk)
    inst, _created = PackInstall.objects.get_or_create(workspace=workspace, pack=pack)
    has_obj = workspace.items.filter(okr_level=WorkItem.OKR_OBJECTIVE).exists()
    if not has_obj:
        today = local_today()
        end = today + timedelta(days=90)
        WorkItem.objects.create(
            workspace=workspace,
            title=OKR_PLACEHOLDER_TITLE,
            okr_level=WorkItem.OKR_OBJECTIVE,
            status=WorkItem.STATUS_NOT_STARTED,
            start_on=today,
            end_on=end,
            due_on=end,
        )
    return inst


def uninstall_pack(workspace: Workspace, pack: str) -> None:
    PackInstall.objects.filter(workspace=workspace, pack=pack).delete()


def should_coach(*, okr_level: str | None, is_project: bool) -> bool:
    if is_project:
        return True
    return okr_level in {
        WorkItem.OKR_OBJECTIVE,
        WorkItem.OKR_KEY_RESULT,
    }
