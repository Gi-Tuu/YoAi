"""YoAi 进化档案包 · M0。"""

from yoai._lazy import package_dir, resolve_lazy

# 与子模块 yoai.evolution.fingerprint 同名：必须显式绑定函数，不能延迟导出
# （否则先 import 子模块会把包属性覆盖成 module）。
from yoai.evolution.fingerprint import fingerprint

_LAZY_EXPORTS = {
    "Checkpoint": ("yoai.evolution.models", "Checkpoint"),
    "EvidenceRef": ("yoai.evolution.models", "EvidenceRef"),
    "ExpertNode": ("yoai.evolution.models", "ExpertNode"),
    "ExpertSpec": ("yoai.evolution.models", "ExpertSpec"),
    "Lifecycle": ("yoai.evolution.models", "Lifecycle"),
    "TRANSITIONS": ("yoai.evolution.models", "TRANSITIONS"),
    "EvolutionArchive": ("yoai.evolution.archive", "EvolutionArchive"),
    "TaskFingerprint": ("yoai.evolution.fingerprint", "TaskFingerprint"),
    "normalize": ("yoai.evolution.fingerprint", "normalize"),
    "tokenize": ("yoai.evolution.fingerprint", "tokenize"),
    "ExpertRouter": ("yoai.evolution.router", "ExpertRouter"),
    "ForcedExpertRouter": ("yoai.evolution.router", "ForcedExpertRouter"),
    "RouteDecision": ("yoai.evolution.router", "RouteDecision"),
    "CandidateGenerator": ("yoai.evolution.candidate", "CandidateGenerator"),
    "CandidateProposal": ("yoai.evolution.candidate", "CandidateProposal"),
    "PromotionGate": ("yoai.evolution.promotion", "PromotionGate"),
    "PromotionDecision": ("yoai.evolution.promotion", "PromotionDecision"),
    "EvolutionEngine": ("yoai.evolution.engine", "EvolutionEngine"),
    "EvolutionReport": ("yoai.evolution.engine", "EvolutionReport"),
    "EvolutionReportStore": ("yoai.evolution.reports", "EvolutionReportStore"),
    "TriggerEngine": ("yoai.evolution.trigger", "TriggerEngine"),
    "TriggerDecision": ("yoai.evolution.trigger", "TriggerDecision"),
    "CandidateValidator": ("yoai.evolution.validation", "CandidateValidator"),
    "CandidateValidation": ("yoai.evolution.validation", "CandidateValidation"),
    "R3Decision": ("yoai.evolution.promotion_r3", "R3Decision"),
    "R3Promoter": ("yoai.evolution.promotion_r3", "R3Promoter"),
    "TrialController": ("yoai.evolution.trial", "TrialController"),
    "TrialRecord": ("yoai.evolution.trial", "TrialRecord"),
    "TrialReport": ("yoai.evolution.trial", "TrialReport"),
    "TrialStore": ("yoai.evolution.trial", "TrialStore"),
    "RollbackDecision": ("yoai.evolution.rollback", "RollbackDecision"),
    "RollbackMonitor": ("yoai.evolution.rollback", "RollbackMonitor"),
    "MetaEvolution": ("yoai.evolution.meta", "MetaEvolution"),
    "MetaPolicy": ("yoai.evolution.meta", "MetaPolicy"),
    "MetaPolicyStore": ("yoai.evolution.meta", "MetaPolicyStore"),
    "NodeProfile": ("yoai.evolution.profile", "NodeProfile"),
    "TagProfile": ("yoai.evolution.profile", "TagProfile"),
    "build_capability_profiles": ("yoai.evolution.profile", "build_capability_profiles"),
    "DESCRIPTOR_DIMS": ("yoai.evolution.genes", "DESCRIPTOR_DIMS"),
    "MUTABLE_DIMS": ("yoai.evolution.genes", "MUTABLE_DIMS"),
    "MAX_MUTATION_DIMS": ("yoai.evolution.genes", "MAX_MUTATION_DIMS"),
    "MIN_DISTINCT_DIMS": ("yoai.evolution.genes", "MIN_DISTINCT_DIMS"),
    "RULE_TABLE": ("yoai.evolution.genes", "RULE_TABLE"),
    "behavior_descriptor": ("yoai.evolution.genes", "behavior_descriptor"),
    "distinct_dims": ("yoai.evolution.genes", "distinct_dims"),
    "is_distinct": ("yoai.evolution.genes", "is_distinct"),
    "mutation_dims": ("yoai.evolution.genes", "mutation_dims"),
    "mutate_for_tag": ("yoai.evolution.genes", "mutate_for_tag"),
    "same_cell_with": ("yoai.evolution.genes", "same_cell_with"),
    "THOMPSON_ENV": ("yoai.evolution.thompson", "THOMPSON_ENV"),
    "THOMPSON_VALUE": ("yoai.evolution.thompson", "THOMPSON_VALUE"),
    "ThompsonSample": ("yoai.evolution.thompson", "ThompsonSample"),
    "thompson_choose": ("yoai.evolution.thompson", "choose"),
    "sample_candidates": ("yoai.evolution.thompson", "sample_candidates"),
    "thompson_enabled": ("yoai.evolution.thompson", "thompson_enabled"),
}

__all__ = [
    "EvolutionArchive", "ExpertNode", "ExpertSpec", "Checkpoint",
    "EvidenceRef", "Lifecycle", "TRANSITIONS",
    "TaskFingerprint", "fingerprint", "normalize", "tokenize",
    "ExpertRouter", "ForcedExpertRouter", "RouteDecision",
    "CandidateGenerator", "CandidateProposal",
    "PromotionGate", "PromotionDecision",
    "EvolutionEngine", "EvolutionReport", "EvolutionReportStore",
    "TriggerEngine", "TriggerDecision", "CandidateValidator", "CandidateValidation",
    "R3Promoter", "R3Decision",
    "TrialController", "TrialRecord", "TrialReport", "TrialStore",
    "RollbackDecision", "RollbackMonitor",
    "MetaEvolution", "MetaPolicy", "MetaPolicyStore",
    "NodeProfile", "TagProfile", "build_capability_profiles",
    "DESCRIPTOR_DIMS", "MUTABLE_DIMS", "MAX_MUTATION_DIMS", "MIN_DISTINCT_DIMS",
    "RULE_TABLE", "behavior_descriptor", "distinct_dims", "is_distinct",
    "mutation_dims", "mutate_for_tag", "same_cell_with",
    "THOMPSON_ENV", "THOMPSON_VALUE", "ThompsonSample",
    "thompson_choose", "sample_candidates", "thompson_enabled",
]


def __getattr__(name: str):
    return resolve_lazy(__name__, _LAZY_EXPORTS, name)


def __dir__() -> list[str]:
    return package_dir(globals(), _LAZY_EXPORTS)