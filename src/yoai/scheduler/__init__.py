"""YoAi Event & Scheduler（S1：纯 Python 内核，未接入 runtime）。设计见 docs/SCHEDULER-PLAN.md。"""

from yoai._lazy import package_dir, resolve_lazy

_LAZY_EXPORTS = {
    "SchedulerEngine": ("yoai.scheduler.engine", "SchedulerEngine"),
    "render_prompt": ("yoai.scheduler.engine", "render_prompt"),
    "Job": ("yoai.scheduler.models", "Job"),
    "RunRecord": ("yoai.scheduler.models", "RunRecord"),
    "RunResult": ("yoai.scheduler.models", "RunResult"),
    "SchedulerError": ("yoai.scheduler.models", "SchedulerError"),
    "Trigger": ("yoai.scheduler.models", "Trigger"),
    "UnattendedGate": ("yoai.scheduler.policy", "UnattendedGate"),
    "allowed_set": ("yoai.scheduler.policy", "allowed_set"),
    "SchedulerStore": ("yoai.scheduler.store", "SchedulerStore"),
    "describe": ("yoai.scheduler.triggers", "describe"),
    "next_fire_time": ("yoai.scheduler.triggers", "next_fire_time"),
}

__all__ = [
    "Job", "RunRecord", "RunResult", "SchedulerEngine", "SchedulerError",
    "SchedulerStore", "Trigger", "UnattendedGate", "allowed_set", "describe",
    "next_fire_time", "render_prompt",
]


def __getattr__(name: str):
    return resolve_lazy(__name__, _LAZY_EXPORTS, name)


def __dir__() -> list[str]:
    return package_dir(globals(), _LAZY_EXPORTS)