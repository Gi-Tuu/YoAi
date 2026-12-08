"""RSI R2.1 shadow 触发引擎（YoAi 侧，内核零改动）。

输入：R1 能力边界报告 + 执行证据 + 归因结论。
输出：candidate 节点（只写档案、不进路由、不晋升）与可审计触发决策。

安全规则：
- 只对 weak 边界触发；watch 只记录观察，不改能力。
- 样本/归因/冷却三条硬门槛，任缺不生成候选。
- R6.3：按 §4.6 规则表变异 ≤2 维（工具只偏好不删除），并按 §4.2 差异化判据
  拒绝同质候选；理由写进进化报告。旧 `_one_dimension_spec` 保留为兼容包装。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from yoai.evidence.boundary import BoundaryReport, BoundaryRow
from yoai.evidence.models import (
    ATTRIBUTION_CAPABILITY,
    ATTRIBUTION_ENVIRONMENT,
    ATTRIBUTION_ROUTING,
    ExecutionEvidence,
)
from yoai.evidence.store import EvidenceStore
from yoai.evolution.archive import EvolutionArchive
from yoai.evolution.models import EvidenceRef, ExpertSpec
from yoai.evolution.reports import EvolutionReportStore

COOLDOWN_DAYS = 7
MIN_ATTRIBUTION_RATIO = 0.60
MAX_ENVIRONMENT_RATIO = 0.20


@dataclass
class TriggerDecision:
    tag: str
    created: bool
    reason: str
    node_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"tag": self.tag, "created": self.created,
                "reason": self.reason, "node_id": self.node_id}


class TriggerEngine:
    def __init__(
        self,
        archive: EvolutionArchive,
        evidence_store: EvidenceStore,
        report_store: EvolutionReportStore,
        *,
        cooldown_days: int = COOLDOWN_DAYS,
    ) -> None:
        self.archive = archive
        self.store = evidence_store
        self.reports = report_store
        self.cooldown_days = cooldown_days

    def evaluate(
        self, report: BoundaryReport, *, tags: list[str] | None = None
    ) -> list[TriggerDecision]:
        decisions: list[TriggerDecision] = []
        wanted = set(tags or [])
        for row in report.rows:
            if wanted and row.tag not in wanted:
                continue
            decisions.append(self._evaluate_row(row))
        return decisions

    def _evaluate_row(self, row: BoundaryRow) -> TriggerDecision:
        if row.status != "weak" or not row.sample_enough:
            return TriggerDecision(row.tag, False,
                                   f"边界状态 {row.status}，不满足 shadow 触发条件")

        if self._in_cooldown(row.tag):
            return TriggerDecision(row.tag, False,
                                   f"{self.cooldown_days} 天内已有同方向候选，冷却中")

        # 与看板同口径：早于该标签证据基线（修复前）的样本不参与触发（evidence/baseline.py）
        from yoai.evidence.baseline import after_baseline
        baselines_fn = getattr(self.store, "baselines", None)
        baselines = baselines_fn() if callable(baselines_fn) else {}
        items = [e for e in self.store.query()
                 if row.tag in e.fingerprint_tags and after_baseline(e, row.tag, baselines)]
        if len(items) < row.total:
            return TriggerDecision(row.tag, False, "证据与看板样本不一致，跳过")
        causes = [self.store.attribution_for(e.id) for e in items]
        causes = [a for a in causes if a is not None]
        if not causes:
            return TriggerDecision(row.tag, False, "缺少归因结论，不凭边界分数盲改")
        capability = sum(1 for a in causes if a.cause in (ATTRIBUTION_CAPABILITY, ATTRIBUTION_ROUTING))
        environment = sum(1 for a in causes if a.cause == ATTRIBUTION_ENVIRONMENT)
        if capability / len(causes) < MIN_ATTRIBUTION_RATIO:
            return TriggerDecision(row.tag, False,
                                   f"能力/路由归因仅 {capability}/{len(causes)}，不足 60%")
        if environment / len(causes) >= MAX_ENVIRONMENT_RATIO:
            return TriggerDecision(row.tag, False,
                                   f"环境归因占比 {environment}/{len(causes)} 过高")

        parent = self._parent_for(items)
        if parent is None:
            return TriggerDecision(row.tag, False, "找不到父节点，跳过")
        spec, diff, reason = self._one_dimension_spec(parent.spec, items, row, causes)

        # §4.2 差异化判据：
        # - 与父同格（没真正变异）→ 拒绝（R6.3 行为）
        # - 与兄弟同格 → 标记 same_cell_with，生成候选由 R3 隔离验证决定是否替换格精英
        from yoai.evolution.genes import (
            MIN_DISTINCT_DIMS, distinct_dims, mutation_dims, same_cell_with,
        )
        siblings = [n for n in self.archive.list_nodes()
                    if n.parent_id == parent.id and n.id != parent.id]
        dims = mutation_dims(parent.spec, spec)
        from_parent = distinct_dims(spec, parent.spec)
        reject_reason = ""
        if len(dims) > 2:
            reject_reason = f"一次变异 {len(dims)} 维，超过上限 2 维"
        elif len(from_parent) < MIN_DISTINCT_DIMS:
            reject_reason = (f"与父节点 {parent.id} 同质：仅 {len(from_parent)} 维不同"
                             f"（{', '.join(from_parent) or '无'}），不足 {MIN_DISTINCT_DIMS} 维")
        if reject_reason:
            self.reports.add({
                "id": f"trg-reject-{parent.id}-{row.tag}", "evidence_id": "",
                "triggered": False, "cause": "rsi_shadow_trigger", "new_node_id": "",
                "reason": reject_reason, "created_at": datetime.now(timezone.utc).isoformat(),
                "kind": "rsi_trigger_reject", "tag": row.tag,
            })
            return TriggerDecision(row.tag, False, reject_reason)

        cell_peer = same_cell_with(spec, parent, siblings)
        if cell_peer:
            diff["same_cell_with"] = cell_peer
            reason += f"；与格精英 {cell_peer} 同格，须在 R3 隔离验证显著更好才替换（旧精英 retired）"

        node = self.archive.create_child(parent.id, f"{parent.name}·{row.tag}候选",
                                         spec, diff=diff)
        self.archive.add_evidence(node.id, EvidenceRef(
            id=f"trigger-{node.id}", kind="rsi_trigger",
            task_fingerprint=row.tag, outcome="candidate",
            detail=f"{row.tag} 边界薄弱，生成 shadow 候选；未进入路由",
        ))
        self.reports.add({
            "id": f"trg-{node.id}", "evidence_id": "", "triggered": True,
            "cause": "rsi_shadow_trigger", "new_node_id": node.id,
            "reason": reason, "created_at": datetime.now(timezone.utc).isoformat(),
            "kind": "rsi_trigger", "tag": row.tag,
        })
        return TriggerDecision(row.tag, True, reason, node.id)

    def _in_cooldown(self, tag: str) -> bool:
        cutoff = datetime.now(timezone.utc) - timedelta(days=self.cooldown_days)
        for node in self.archive.list_nodes():
            if node.lifecycle not in ("candidate", "probation"):
                continue
            if str(node.diff.get("tag", "")) != tag and tag not in node.spec.capability_tags:
                continue
            try:
                created = datetime.fromisoformat(node.created_at.replace("Z", "+00:00"))
            except ValueError:
                continue
            if created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)
            if created >= cutoff:
                return True
        return False

    def _parent_for(self, items: list[ExecutionEvidence]) -> Any:
        for item in reversed(items):
            if item.expert_id:
                node = self.archive.get(item.expert_id)
                if node is not None:
                    return node
        return self.archive.root

    @staticmethod
    def _one_dimension_spec(
        parent: ExpertSpec, items: list[ExecutionEvidence],
        row: BoundaryRow, causes: list[Any],
    ) -> tuple[ExpertSpec, dict[str, Any], str]:
        """兼容包装：名字保留给旧调用，R6.3 起改走 §4.6 规则表变异。

        不再把"补工具白名单"当能力增强（方向与本意相反，且生产路径根本不裁工具表）；
        工具只作为偏好写进 ``tool_preference``，不写 ``tools``。
        """
        from yoai.evolution.genes import from_evidence
        return from_evidence(parent, row.tag, items, row, causes)
