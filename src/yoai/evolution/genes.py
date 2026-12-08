"""R6.3 节点基因维度、差异化判据与确定性变异规则表（YoAi 侧，内核零改动）。

见 docs/RSI-TREE-V2-DESIGN.md §4.1 / §4.2 / §4.6：

- **行为描述子**（MAP-Elites 式格子）：(strategy_bias, verify, memory_policy,
  model_tier, 主偏好工具族)。新候选与父节点及所有兄弟比较，至少 2 维不同才算新格子。
- **一次变异最多改 2 维**：保留"一次只改一点、可归因"。
- **工具只偏好、不删除**：变异只写 ``tool_preference`` / ``method`` 等提示字段，
  从不往 ``tools`` 白名单里加东西（那是旧实现的错误方向）。
- **旧档案兼容**：没有基因字段的旧节点，描述子用缺省值派生，行为与现在一致。

所有函数纯函数、可测试；不碰档案写入与路由（R6.2 才接 Thompson 采样）。
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from yoai.evidence.boundary import BoundaryRow
from yoai.evidence.models import ATTRIBUTION_CAPABILITY, ExecutionEvidence
from yoai.evolution.models import ExpertNode, ExpertSpec

# 行为描述子的 5 个维度（§4.2）
DESCRIPTOR_DIMS = ("strategy_bias", "verify", "memory_policy", "model_tier", "tool_family")
# 可变异的基因维度（§4.1；tools 不在其中——工具只偏好不删除）
MUTABLE_DIMS = ("strategy_bias", "method", "tool_preference", "verify", "memory_policy", "model_tier")
MAX_MUTATION_DIMS = 2
MIN_DISTINCT_DIMS = 2

# §4.6 确定性规则表：标签弱 → 最多 2 维变异。
# 每条只写 method / tool_preference / verify / memory_policy / strategy_bias，
# 绝不写 tools。工具族只是偏好，不裁工具表。
# 注意：每条规则至少含 2 个**描述子维度**（§4.2 差异化判据要求），否则会被判同质拒绝。
# method 是说明性基因，不进描述子，不能单独凑数。
RULE_TABLE: dict[str, dict[str, str]] = {
    "temporal": {
        "memory_policy": "先查事件时间线",
        "tool_preference": "涉及时间先调 now / events_between 核对",
    },
    "files": {
        "verify": "self_check",
        "tool_preference": "涉及文件操作先用 list 类工具确认路径",
    },
    "memory": {
        "verify": "state_assert",
        "memory_policy": "先查事实",
    },
    "chat": {
        "strategy_bias": "clarify",
        "verify": "self_check",
    },
    "coding": {
        "verify": "self_check",
        "strategy_bias": "react",
    },
    "research": {
        "verify": "self_check",
        "tool_preference": "涉及检索优先用搜索工具",
    },
    "planning": {
        "strategy_bias": "plan",
        "verify": "self_check",
    },
}
# 能力归因兜底（无标签规则时）：2 个描述子维度，比旧实现"补工具白名单"更贴合本意
FALLBACK_MUTATION: dict[str, str] = {
    "verify": "self_check",
    "memory_policy": "先查事实",
}


def _tool_family(spec: ExpertSpec) -> str:
    """主偏好工具族：取 tool_preference 里出现的最长已知工具名，否则 tools 第一个。"""
    text = spec.tool_preference or ""
    for family in ("events_between", "search", "搜索", "file", "文件", "list",
                   "now", "remember", "shell", "list_facts"):
        if family in text:
            return family
    return spec.tools[0] if spec.tools else ""


def behavior_descriptor(spec: ExpertSpec) -> tuple[str, ...]:
    """§4.2 行为描述子（5 维）。旧档案缺省字段自然落到空串/off。"""
    return (
        spec.strategy_bias or "",
        spec.verify or "off",
        spec.memory_policy or "",
        spec.model_tier or "standard",
        _tool_family(spec),
    )


def distinct_dims(a: ExpertSpec, b: ExpertSpec) -> list[str]:
    """两个 spec 在描述子上不同的维度名列表。"""
    da = dict(zip(DESCRIPTOR_DIMS, behavior_descriptor(a)))
    db = dict(zip(DESCRIPTOR_DIMS, behavior_descriptor(b)))
    return [d for d in DESCRIPTOR_DIMS if da[d] != db[d]]


def mutation_dims(parent: ExpertSpec, child: ExpertSpec) -> list[str]:
    """实际变异的基因维度名列表（只算 §4.1 可变异维度）。"""
    return [d for d in MUTABLE_DIMS if getattr(parent, d) != getattr(child, d)]


def same_cell_with(
    candidate: ExpertSpec, parent: ExpertNode, siblings: list[ExpertNode],
) -> str:
    """§4.2 后半：候选与哪个已有节点同格（可替换的格精英）。

    - 与**父**同格不算（那是无意义微调，R6.3 已拒绝）；
    - 与兄弟同格 → 返回该兄弟 id，交由 R3 隔离验证决定是否替换；
    - 无同格 → 返回空串（新格子，直接走正常晋升）。
    """
    for sibling in siblings:
        if sibling.id == parent.id:
            continue
        if len(distinct_dims(candidate, sibling.spec)) < MIN_DISTINCT_DIMS:
            return sibling.id
    return ""


def is_distinct(
    candidate: ExpertSpec, parent: ExpertNode, siblings: list[ExpertNode],
) -> tuple[bool, str]:
    """差异化判据：与父和所有兄弟至少 2 维不同；同格返回 (False, 理由)。

    与设计 §4.2 一致：与某个已有节点同格时，只有在该标签上验证显著更好才替换格精英；
    本阶段（R6.3）只做确定性变异与判据，替换/隔离验证沿用 R2.2 由后续流程决定，
    这里明确拒绝并把理由写进进化报告，不悄悄长出同质分支。
    """
    from_parent = distinct_dims(candidate, parent.spec)
    if len(from_parent) < MIN_DISTINCT_DIMS:
        return False, (f"与父节点 {parent.id} 同质：仅 {len(from_parent)} 维不同"
                       f"（{', '.join(from_parent) or '无'}），不足 {MIN_DISTINCT_DIMS} 维")
    for sibling in siblings:
        if sibling.id == parent.id:
            continue
        same = distinct_dims(candidate, sibling.spec)
        if len(same) < MIN_DISTINCT_DIMS:
            return False, (f"与兄弟节点 {sibling.id} 同质：仅 {len(same)} 维不同"
                           f"（{', '.join(same) or '无'}），不足 {MIN_DISTINCT_DIMS} 维")
    return True, ""


def mutate_for_tag(parent: ExpertSpec, tag: str, *, cause: str = "") -> tuple[ExpertSpec, dict[str, Any], str]:
    """按 §4.6 规则表从父 spec 变异出候选（≤2 维，工具只偏好不删除）。

    返回 ``(新 spec, diff, 理由)``。diff 记录变异维度与来源，供进化报告审计。
    """
    changes = dict(RULE_TABLE.get(tag, FALLBACK_MUTATION))
    # 只包含真正改变基因维度的项（父已经有同值时不再算一次变异）
    effective = {k: v for k, v in changes.items() if getattr(parent, k) != v}
    if not effective:
        # 父已带该规则的基因：换兜底规则，仍只偏好不删工具
        effective = {k: v for k, v in FALLBACK_MUTATION.items() if getattr(parent, k) != v}
    child = replace(parent, **effective)
    dims = sorted(effective)
    diff = {
        "dimension": ",".join(dims),
        "dimensions": dims,
        "tag": tag,
        "cause": cause,
        "mutations": effective,
    }
    reason = (f"{tag} 边界薄弱（{cause or '能力归因'}）：按规则表变异 "
              f"{', '.join(dims)}（{len(dims)} 维，≤{MAX_MUTATION_DIMS}）；工具只偏好不删除")
    return child, diff, reason


def from_evidence(
    parent: ExpertSpec, tag: str, items: list[ExecutionEvidence], row: BoundaryRow, causes: list[Any],
) -> tuple[ExpertSpec, dict[str, Any], str]:
    """旧 `_one_dimension_spec` 的替代入口：按标签规则表变异，不再补工具白名单。

    保留函数签名相近，方便 trigger 调用与测试；``items`` / ``causes`` 只用于写明理由，
    不参与变异维度选择——避免再把"用过哪些工具"当成能力增强。
    """
    capability = sum(1 for a in causes if getattr(a, "cause", "") == ATTRIBUTION_CAPABILITY)
    cause = "能力归因" if capability >= len(causes) / 2 else "路由归因"
    child, diff, reason = mutate_for_tag(parent, tag, cause=cause)
    diff["rework_rate"] = row.rework_rate
    diff["evidence_count"] = len(items)
    return child, diff, reason
