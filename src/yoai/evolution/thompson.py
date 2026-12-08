"""R6.2 Thompson 采样路由（YoAi 侧，内核零改动）。

设计见 docs/RSI-TREE-V2-DESIGN.md §4.4：

- 每个候选按任务标签从 Beta(α, β) 采样 θ，多个标签取平均；
- 减去成本惩罚 λ·cost（token 中位数归一化）；
- 选最大者；没有候选 / 证据极少时回退根节点（保持现有语义）；
- 安全阀：探索比例上限、高风险任务不探索（R6.4 的这部分**不在这里**，留给 R6.4）；
- 决策记录采样值与理由，保持可审计。

**默认关**：本模块只有在 ``YOAI_ROUTER=ts`` 且注入了 profiles 时才被调用；
关着时 ExpertRouter 走原有确定性打分，行为逐字不变。

零第三方依赖；用 ``random.Random`` 可注入种子，保证测试可复现。
"""

from __future__ import annotations

import os
import random
from dataclasses import dataclass
from typing import Any

from yoai.evolution.fingerprint import TaskFingerprint
from yoai.evolution.profile import NodeProfile, TagProfile

THOMPSON_ENV = "YOAI_ROUTER"
THOMPSON_VALUE = "ts"
# 设计 §4.4：证据极少时回退根节点（每个候选在该标签上可判定样本少于此值）
MIN_DECIDED = 1
COST_LAMBDA = 0.05      # 成本惩罚系数（token 中位数 / 1000）
MAX_COST_TOKENS = 5000  # 归一化上限，防止超长任务把分数打成负无穷


def thompson_enabled(env: dict[str, str] | None = None) -> bool:
    """开关默认关：只有显式 ``YOAI_ROUTER=ts`` 才开。"""
    source = os.environ if env is None else env
    return str(source.get(THOMPSON_ENV, "")).strip().lower() == THOMPSON_VALUE


@dataclass(frozen=True)
class ThompsonSample:
    node_id: str
    tag: str
    alpha: float
    beta: float
    theta: float            # 本次采样值
    posterior_mean: float
    decided: int
    cost_penalty: float
    score: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "node_id": self.node_id, "tag": self.tag,
            "alpha": round(self.alpha, 4), "beta": round(self.beta, 4),
            "theta": round(self.theta, 4),
            "posterior_mean": round(self.posterior_mean, 4),
            "decided": self.decided,
            "cost_penalty": round(self.cost_penalty, 4),
            "score": round(self.score, 4),
        }


def _tag_profile(node: NodeProfile, tag: str) -> TagProfile | None:
    return node.tag(tag)


def sample_candidates(
    profiles: list[NodeProfile],
    fp: TaskFingerprint,
    *,
    allowed_ids: set[str] | None = None,
    rng: random.Random | None = None,
    cost_lambda: float = COST_LAMBDA,
) -> list[ThompsonSample]:
    """按标签采样每个候选；无可判定证据的节点不进采样（回退交给调用方）。

    多个标签分别采样再取均值——避免一个弱标签的高采样值淹没整体判断。
    """
    rng = rng or random.Random()
    samples: list[ThompsonSample] = []
    tags = list(fp.tags) or ["(untagged)"]
    for node in profiles:
        if allowed_ids is not None and node.node_id not in allowed_ids:
            continue
        per_tag: list[tuple[float, TagProfile, float]] = []
        for tag in tags:
            tp = _tag_profile(node, tag)
            if tp is None or tp.decided < MIN_DECIDED:
                continue
            theta = rng.betavariate(tp.alpha, tp.beta)
            penalty = cost_lambda * min(tp.median_tokens, MAX_COST_TOKENS) / 1000.0
            per_tag.append((theta, tp, penalty))
        if not per_tag:
            continue
        theta_avg = sum(t[0] for t in per_tag) / len(per_tag)
        penalty_avg = sum(t[2] for t in per_tag) / len(per_tag)
        decided = sum(t[1].decided for t in per_tag)
        alpha = sum(t[1].alpha for t in per_tag) / len(per_tag)
        beta = sum(t[1].beta for t in per_tag) / len(per_tag)
        mean = sum(t[1].posterior_mean for t in per_tag) / len(per_tag)
        samples.append(ThompsonSample(
            node_id=node.node_id, tag="+".join(tags), alpha=alpha, beta=beta,
            theta=theta_avg, posterior_mean=mean, decided=decided,
            cost_penalty=penalty_avg, score=theta_avg - penalty_avg,
        ))
    return samples


def choose(
    samples: list[ThompsonSample], *, root_id: str = "",
) -> tuple[ThompsonSample | None, bool, str]:
    """选采样分最高者；没有样本或证据极少时回退根节点。

    返回 ``(选中样本, 是否回退, 理由)``；选根但没有根的样本时返回 None。
    """
    if not samples:
        return None, True, "Thompson 无可判定样本，回退根节点"
    best = max(samples, key=lambda s: (s.score, s.node_id))
    reason = (f"Thompson 采样选中 {best.node_id}："
              f"θ={best.theta:.3f} - 成本 {best.cost_penalty:.3f} = {best.score:.3f}"
              f"（Beta({best.alpha:.1f},{best.beta:.1f})，可判定 {best.decided}）")
    return best, False, reason
