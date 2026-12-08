"""RSI R6.1 · 节点能力画像（只读统计，不改路由、不写档案）。

设计见 docs/RSI-TREE-V2-DESIGN.md §4.3：每个节点在每个能力标签上的表现，从真实证据里**学出来**，
而不是靠 ``ExpertSpec.capability_tags`` 的静态声明。R6.2 的 Thompson 采样路由会直接用这里的后验。

口径（与看板、试用、回滚完全一致，不另起一套）：
- 只看 ``sample_class == evolution`` 的证据：validation 是隔离验证集，不得进入任何会影响路由的统计；
  trial 由试用控制器单独比较（与 R1 看板同口径）。
- 成败用 ``evidence/outcome.py``：无法判定的不进分母；
- 证据基线 ``evidence/baseline.py``：某标签修复前的样本不计入；
- 节点归属用证据上的 ``expert_id``（本次真实执行的节点），不是指纹匹配。

后验：Beta(α = 1 + wins, β = 1 + losses)，即均匀先验。冷启动继承父节点先验是 R6.4 的事，这里不做。
区间用 Wilson（与看板同一函数），后验均值另给，二者在样本多时一致。
耗时没有采集（证据里没有时长字段），所以只给 token 中位数。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from statistics import median
from typing import Any

from yoai.evidence.baseline import ALL_TAGS, split
from yoai.evidence.benchmark_lab import wilson_interval
from yoai.evidence.boundary import _in_window
from yoai.evidence.feedback import FeedbackStore
from yoai.evidence.models import ExecutionEvidence, SAMPLE_EVOLUTION
from yoai.evidence.outcome import FAILURE, SUCCESS, UNDECIDED, outcome
from yoai.evidence.store import EvidenceStore

UNTAGGED = "(untagged)"
UNKNOWN_NODE = "(unknown)"     # 证据上的 expert_id 为空或已不在档案里


@dataclass
class TagProfile:
    tag: str
    wins: int = 0
    losses: int = 0
    undecided: int = 0
    excluded: int = 0                      # 早于该标签证据基线的样本
    positive: int = 0                      # R0 正向反馈（复制 / 分享）
    negative: int = 0                      # R0 负向反馈（重新生成 / 撤回 / 编辑）
    median_tokens: int = 0

    @property
    def decided(self) -> int:
        return self.wins + self.losses

    @property
    def alpha(self) -> float:
        return 1.0 + self.wins

    @property
    def beta(self) -> float:
        return 1.0 + self.losses

    @property
    def posterior_mean(self) -> float:
        return self.alpha / (self.alpha + self.beta)

    @property
    def interval(self) -> tuple[float, float]:
        return wilson_interval(self.wins, self.decided) if self.decided else (0.0, 0.0)

    def to_dict(self) -> dict[str, Any]:
        low, high = self.interval
        return {
            "tag": self.tag, "wins": self.wins, "losses": self.losses,
            "decided": self.decided, "undecided": self.undecided, "excluded": self.excluded,
            "alpha": self.alpha, "beta": self.beta,
            "posterior_mean": round(self.posterior_mean, 4),
            "interval": [round(low, 4), round(high, 4)],
            "positive": self.positive, "negative": self.negative,
            "median_tokens": self.median_tokens,
        }


@dataclass
class NodeProfile:
    node_id: str
    name: str = ""
    lifecycle: str = ""
    parent_id: str | None = None
    declared_tags: tuple[str, ...] = ()    # ExpertSpec.capability_tags（静态声明，仅作对照）
    samples: int = 0                       # 该节点名下的 evolution 证据数（含无法判定 / 基线前）
    tags: list[TagProfile] = field(default_factory=list)

    def tag(self, name: str) -> TagProfile | None:
        return next((t for t in self.tags if t.tag == name), None)

    def to_dict(self) -> dict[str, Any]:
        return {
            "node_id": self.node_id, "name": self.name, "lifecycle": self.lifecycle,
            "parent_id": self.parent_id, "declared_tags": list(self.declared_tags),
            "samples": self.samples, "tags": [t.to_dict() for t in self.tags],
        }


def _tag_profile(tag: str, items: list[ExecutionEvidence], baselines: dict[str, Any],
                 feedback: dict[str, list[int]]) -> TagProfile:
    kept, excluded = split(items, ALL_TAGS if tag == UNTAGGED else tag, baselines)
    profile = TagProfile(tag=tag, excluded=excluded)
    tokens: list[int] = []
    for e in kept:
        result = outcome(e)
        if result == SUCCESS:
            profile.wins += 1
        elif result == FAILURE:
            profile.losses += 1
        elif result == UNDECIDED:
            profile.undecided += 1
        polarities = feedback.get(e.id, [])
        profile.positive += sum(1 for p in polarities if p > 0)
        profile.negative += sum(1 for p in polarities if p < 0)
        total = int((e.usage or {}).get("total_tokens", 0) or 0)
        if total > 0:
            tokens.append(total)
    profile.median_tokens = int(median(tokens)) if tokens else 0
    return profile


def build_capability_profiles(
    archive: Any,
    evidence_store: EvidenceStore,
    feedback_store: FeedbackStore | None = None,
    *,
    window_days: int = 30,
) -> list[NodeProfile]:
    """档案里每个节点一行（含还没有证据的节点），外加证据里归属不明的 ``(unknown)``。"""
    now = datetime.now(timezone.utc)
    evidence = [e for e in evidence_store.query(sample_class=SAMPLE_EVOLUTION)
                if _in_window(e.created_at, window_days, now)]
    baselines_fn = getattr(evidence_store, "baselines", None)
    baselines = baselines_fn() if callable(baselines_fn) else {}

    feedback: dict[str, list[int]] = {}
    if feedback_store is not None:
        for signal in feedback_store.list():
            if _in_window(signal.created_at, window_days, now):
                feedback.setdefault(signal.evidence_id, []).append(int(signal.polarity))

    nodes = {n.id: n for n in (archive.list_nodes() if archive is not None else [])}
    by_node: dict[str, list[ExecutionEvidence]] = {node_id: [] for node_id in nodes}
    for e in evidence:
        key = e.expert_id if e.expert_id in nodes else UNKNOWN_NODE
        by_node.setdefault(key, []).append(e)

    profiles: list[NodeProfile] = []
    for node_id, items in by_node.items():
        node = nodes.get(node_id)
        if node is None and not items:
            continue
        buckets: dict[str, list[ExecutionEvidence]] = {}
        for e in items:
            for tag in e.fingerprint_tags or (UNTAGGED,):
                buckets.setdefault(tag, []).append(e)
        tags = [_tag_profile(tag, rows, baselines, feedback) for tag, rows in buckets.items()]
        tags.sort(key=lambda t: (-t.decided, -(t.undecided + t.excluded), t.tag))
        profiles.append(NodeProfile(
            node_id=node_id,
            name=getattr(node, "name", "") if node else "",
            lifecycle=str(getattr(node, "lifecycle", "")) if node else "",
            parent_id=getattr(node, "parent_id", None) if node else None,
            declared_tags=tuple(getattr(getattr(node, "spec", None), "capability_tags", ()) or ()),
            samples=len(items), tags=tags,
        ))
    order = {node_id: i for i, node_id in enumerate(nodes)}
    profiles.sort(key=lambda p: order.get(p.node_id, len(order)))
    return profiles
