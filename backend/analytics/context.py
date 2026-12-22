from contextvars import ContextVar

_workspace_id = ContextVar("workgraph_workspace_id", default=None)


def set_workspace_id(workspace_id):
    return _workspace_id.set(str(workspace_id) if workspace_id else None)


def reset_workspace_id(token):
    _workspace_id.reset(token)


def get_workspace_id():
    return _workspace_id.get()
