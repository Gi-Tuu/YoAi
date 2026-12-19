"""YoAi 技能包基础层。"""

from yoai._lazy import package_dir, resolve_lazy

_LAZY_EXPORTS = {
    "SkillStore": ("yoai.skills.store", "SkillStore"),
    "SkillMarket": ("yoai.skills.market", "SkillMarket"),
    "RemoteCtClient": ("yoai.skills.ct", "RemoteCtClient"),
    "verify_ed25519": ("yoai.skills.ct", "verify_ed25519"),
    "verify_inclusion": ("yoai.skills.ct", "verify_inclusion"),
}

__all__ = ["SkillStore", "SkillMarket", "RemoteCtClient", "verify_ed25519", "verify_inclusion"]


def __getattr__(name: str):
    return resolve_lazy(__name__, _LAZY_EXPORTS, name)


def __dir__() -> list[str]:
    return package_dir(globals(), _LAZY_EXPORTS)