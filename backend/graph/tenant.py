"""Shared resolver for request-scoped workspace access."""

from django.db import transaction

from analytics.context import set_workspace_id
from .models import PackInstall, Workspace


def resolve_request_workspace(
    user, *, create: bool = True, ensure_default_pack: bool = False
) -> Workspace | None:
    """Resolve the authenticated user's workspace and bind analytics context.

    All request-facing domain apps use this resolver so workspace creation and
    context binding do not drift between endpoint families. The Graph API may
    additionally install the existing OKR pack for first-touch workspaces.
    """
    workspace = (
        Workspace.objects.get_or_create(owner=user, defaults={"name": "فضای شخصی"})[0]
        if create
        else Workspace.objects.filter(owner=user).first()
    )
    if workspace is None:
        return None
    set_workspace_id(workspace.pk)
    if ensure_default_pack and not workspace.pack_installs.filter(pack=PackInstall.PACK_OKR).exists():
        from .packs import install_pack

        with transaction.atomic():
            Workspace.objects.select_for_update().get(pk=workspace.pk)
            if workspace.pack_installs.filter(pack=PackInstall.PACK_OKR).exists():
                return workspace
            install_pack(workspace, PackInstall.PACK_OKR)
    return workspace
