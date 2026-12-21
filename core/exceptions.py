class WorkflowError(Exception):
    """Expected, user-facing workflow failure."""

class AppServerError(WorkflowError):
    pass

class UsageUnavailable(WorkflowError):
    pass

class StateConflict(WorkflowError):
    pass
