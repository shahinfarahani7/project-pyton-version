__all__ = ["TaskAdmissionService", "TaskLifecycle"]


def __getattr__(name: str):
    if name == "TaskAdmissionService":
        from edgemint.tasks.admission import TaskAdmissionService

        return TaskAdmissionService
    if name == "TaskLifecycle":
        from edgemint.tasks.lifecycle import TaskLifecycle

        return TaskLifecycle
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
