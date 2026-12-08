"""YoAi 进化档案包 · M0。"""

from yoai.evolution.models import (
    Checkpoint,
    EvidenceRef,
    ExpertNode,
    ExpertSpec,
    Lifecycle,
    TRANSITIONS,
)
from yoai.evolution.archive import EvolutionArchive
from yoai.evolution.fingerprint import TaskFingerprint, fingerprint, normalize, tokenize
from yoai.evolution.router import ExpertRouter, ForcedExpertRouter, RouteDecision
from yoai.evolution.candidate import CandidateGenerator, CandidateProposal
from yoai.evolution.promotion import PromotionGate, PromotionDecision
from yoai.evolution.engine import EvolutionEngine, EvolutionReport
from yoai.evolution.reports import EvolutionReportStore
from yoai.evolution.trigger import TriggerEngine, TriggerDecision
from yoai.evolution.validation import CandidateValidator, CandidateValidation
from yoai.evolution.promotion_r3 import R3Decision, R3Promoter
from yoai.evolution.trial import TrialController, TrialRecord, TrialReport, TrialStore
from yoai.evolution.rollback import RollbackDecision, RollbackMonitor
from yoai.evolution.meta import MetaEvolution, MetaPolicy, MetaPolicyStore
from yoai.evolution.profile import NodeProfile, TagProfile, build_capability_profiles
from yoai.evolution.genes import (
    DESCRIPTOR_DIMS, MUTABLE_DIMS, MAX_MUTATION_DIMS, MIN_DISTINCT_DIMS,
    RULE_TABLE, behavior_descriptor, distinct_dims, is_distinct,
    mutation_dims, mutate_for_tag, same_cell_with,
)
from yoai.evolution.thompson import (
    THOMPSON_ENV, THOMPSON_VALUE, ThompsonSample,
    choose as thompson_choose, sample_candidates, thompson_enabled,
)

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
