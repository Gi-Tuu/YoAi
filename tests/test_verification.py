"""真实验收器测试：收据判定、状态断言、组合器、证据链闭环。离线。"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from yai_core.types import Evidence  # noqa: E402

from yoai.verification import (  # noqa: E402
    ReceiptVerifier, StateAssertionVerifier, build_default_verifier,
    make_context_assertion,
)


def _receipt(tool, status, ok):
    return Evidence(kind="receipt", summary=f"{tool}: {status}", ok=ok,
                    detail={"tool": tool, "status": status})


# --- ReceiptVerifier ---
def test_receipt_all_success():
    r = asyncio.run(ReceiptVerifier().verify("t", evidence=[_receipt("a", "succeeded", True)]))
    assert r.status == "verified_success" and r.confidence > 0.8


def test_receipt_any_failed():
    r = asyncio.run(ReceiptVerifier().verify("t", evidence=[
        _receipt("a", "succeeded", True), _receipt("b", "failed", False),
    ]))
    assert r.status == "verified_failure" and "失败" in r.reason


def test_receipt_unknown():
    r = asyncio.run(ReceiptVerifier().verify("t", evidence=[
        Evidence(kind="receipt", summary="a: unknown", ok=None),
    ]))
    assert r.status == "unknown"


# --- 只读工具 unknown 收据（2026-12-12）：handler 已跑且报错、只读无副作用 → 按失败计 ---
def test_read_tool_unknown_receipt_is_failure():
    r = asyncio.run(ReceiptVerifier().verify("t", evidence=[
        _receipt("file_read", "unknown", None),
    ]))
    assert r.status == "verified_failure" and "只读" in r.reason


def test_write_tool_unknown_stays_unknown():
    """写工具 unknown 仍保守：副作用可能已发生，不能判确定失败（Core 原口径）。"""
    r = asyncio.run(ReceiptVerifier().verify("t", evidence=[
        _receipt("file_create", "unknown", None),
    ]))
    assert r.status == "unknown"


def test_read_unknown_plus_success_is_failure_not_partial():
    r = asyncio.run(ReceiptVerifier().verify("t", evidence=[
        _receipt("list_facts", "succeeded", True),
        _receipt("file_read", "unknown", None),
    ]))
    assert r.status == "verified_failure"


def test_write_unknown_plus_success_stays_partial():
    r = asyncio.run(ReceiptVerifier().verify("t", evidence=[
        _receipt("list_facts", "succeeded", True),
        _receipt("remember_fact", "unknown", None),
    ]))
    assert r.status == "partial"


def test_read_tool_not_started_stays_unknown():
    """not_started 是 handler 没跑起来（权限/参数拒绝），不是已确认失败，不重分类。"""
    r = asyncio.run(ReceiptVerifier().verify("t", evidence=[
        _receipt("file_read", "not_started", None),
    ]))
    assert r.status == "unknown"


def test_receipt_no_evidence():
    r = asyncio.run(ReceiptVerifier().verify("t", evidence=[]))
    assert r.status == "not_verifiable"  # 无证据不假装成功


# --- StateAssertionVerifier ---
class FakeContext:
    def __init__(self, facts):
        self._facts = facts

    def list_all(self):
        return self._facts


def test_context_assertion_success():
    ctx = FakeContext({"城市": "杭州"})
    v = StateAssertionVerifier(make_context_assertion(ctx))
    r = asyncio.run(v.verify("记住我的城市是杭州", evidence=[_receipt("remember_fact", "succeeded", True)]))
    assert r.status == "verified_success" and "杭州" in r.reason


def test_context_assertion_failure_catches_false_claim():
    """模型说记住了但状态没落盘 → 硬判失败（验收器的核心价值）。"""
    ctx = FakeContext({})
    v = StateAssertionVerifier(make_context_assertion(ctx))
    r = asyncio.run(v.verify("记住我的城市是杭州", evidence=[_receipt("remember_fact", "succeeded", True)]))
    assert r.status == "verified_failure"


def test_context_assertion_no_memory_intent():
    ctx = FakeContext({"城市": "杭州"})
    v = StateAssertionVerifier(make_context_assertion(ctx))
    r = asyncio.run(v.verify("今天天气如何", evidence=[]))
    assert r.status == "not_verifiable"  # 无可验意图，跳过


def test_assertion_no_fn():
    v = StateAssertionVerifier(None)
    r = asyncio.run(v.verify("记住X", evidence=[]))
    assert r.status == "not_verifiable"


def test_assertion_exception_is_safe():
    def bad(goal, evidence, meta):
        raise RuntimeError("boom")
    v = StateAssertionVerifier(bad)
    r = asyncio.run(v.verify("记住X", evidence=[]))
    assert r.status == "not_verifiable" and "boom" in r.reason


def test_assertion_illegal_status():
    v = StateAssertionVerifier(lambda g, e, m: ("success", "bad", 1.0))
    r = asyncio.run(v.verify("记住X", evidence=[]))
    assert r.status == "not_verifiable" and "非法状态" in r.reason


# --- 组合器 ---
def test_composite_worst_case_priority():
    ctx = FakeContext({})  # 状态未落盘
    verifier = build_default_verifier(make_context_assertion(ctx))
    # 收据成功但状态断言失败 → 组合取失败（最坏优先）
    r = asyncio.run(verifier.verify("记住城市是杭州", evidence=[_receipt("remember_fact", "succeeded", True)]))
    assert r.status == "verified_failure"


def test_composite_both_success():
    ctx = FakeContext({"城市": "杭州"})
    verifier = build_default_verifier(make_context_assertion(ctx))
    r = asyncio.run(verifier.verify("记住城市是杭州", evidence=[_receipt("remember_fact", "succeeded", True)]))
    assert r.status == "verified_success"


def test_composite_no_assertion_only_receipt():
    verifier = build_default_verifier(None)
    r = asyncio.run(verifier.verify("t", evidence=[_receipt("a", "succeeded", True)]))
    assert r.status == "verified_success"


# --- 组合器：不适用的验收器不参与合并（2026-11-27，真实数据 44 条 partial 的根因） ---
def test_composite_skips_not_applicable_assertion():
    """"记住我偏好深色主题"抽不出"X 是 Y"，记忆断言只能说不适用；工具全成功 → 成功，不是 partial。"""
    ctx = FakeContext({"偏好": "深色主题"})
    verifier = build_default_verifier(make_context_assertion(ctx))
    r = asyncio.run(verifier.verify("记住我偏好深色主题",
                                    evidence=[_receipt("remember_fact", "succeeded", True)]))
    assert r.status == "verified_success"
    assert "不适用" in r.reason


def test_composite_all_not_applicable_stays_not_verifiable():
    """纯聊天：没有工具收据、也没有记忆意图 → 仍然 not_verifiable，不假装成功。"""
    ctx = FakeContext({})
    verifier = build_default_verifier(make_context_assertion(ctx))
    r = asyncio.run(verifier.verify("下午好！", evidence=[]))
    assert r.status == "not_verifiable"


def test_composite_failure_still_wins_over_skips():
    ctx = FakeContext({})
    verifier = build_default_verifier(make_context_assertion(ctx))
    r = asyncio.run(verifier.verify("今天天气如何", evidence=[
        _receipt("web_search", "succeeded", True), _receipt("web_fetch", "failed", False),
    ]))
    assert r.status == "verified_failure"


def test_composite_unknown_receipt_is_not_promoted():
    verifier = build_default_verifier(None)
    r = asyncio.run(verifier.verify("t", evidence=[
        Evidence(kind="receipt", summary="file_create: not_started", ok=None),
    ]))
    assert r.status == "unknown"


def test_composite_treats_crashing_verifier_as_not_applicable():
    from yoai.verification import SkipUndecidedComposite

    class Boom:
        async def verify(self, goal, *, evidence=(), metadata=None):
            raise RuntimeError("炸了")

    composite = SkipUndecidedComposite([ReceiptVerifier(), Boom()])
    r = asyncio.run(composite.verify("t", evidence=[_receipt("a", "succeeded", True)]))
    assert r.status == "verified_success" and "炸了" in r.reason
    only_boom = asyncio.run(SkipUndecidedComposite([Boom()]).verify("t", evidence=[]))
    assert only_boom.status == "not_verifiable"


def test_attribution_uses_hard_verification_not_status(tmp_path):
    """关键：status=ok 但 verified_failure 时，归因不能当成功。"""
    from yoai.evidence import EvidenceStore, AttributionEngine, ExecutionEvidence, ATTRIBUTION_CAPABILITY

    store = EvidenceStore(tmp_path / "e.json")
    ev = ExecutionEvidence.create(
        session_id="s", task="记住城市", task_fingerprint="k",
        fingerprint_tags=("memory",), sample_class="evolution",
        expert_id="e", parent_id=None, strategy="direct", status="ok",
        tool_calls=(),  # 谎称：没调工具
        verification={"status": "verified_failure", "reason": "状态未落盘"},
    )
    store.add(ev)
    a = AttributionEngine(store).attribute(ev)
    assert a.cause != "none"  # 不能当成功放过


# --- 长期记忆门控（2026-12-09）：被拦下的写入不算成功、也不把普通任务判失败 ---
def test_receipt_drops_gate_blocked_memory_write():
    blocked = ReceiptVerifier(lambda: ["remember_fact"])
    only = asyncio.run(blocked.verify("这周末想理一下", evidence=[
        _receipt("remember_fact", "not_started", None)]))
    assert only.status == "not_verifiable" and "门控拦下" in only.reason

    mixed = asyncio.run(blocked.verify("这周末想理一下", evidence=[
        _receipt("remember_fact", "not_started", None), _receipt("list_facts", "succeeded", True)]))
    assert mixed.status == "verified_success"
    assert "list_facts" in mixed.reason and "门控拦下" in mixed.reason
    assert all("remember_fact" not in str(e.summary) for e in mixed.evidence)


def test_receipt_without_gate_record_keeps_old_rule():
    """没被门控拦的 not_started（例如参数错误）仍按原规则判，不被悄悄剔除。"""
    r = asyncio.run(ReceiptVerifier(lambda: []).verify("t", evidence=[
        _receipt("remember_fact", "not_started", None)]))
    assert r.status == "unknown"
    r = asyncio.run(ReceiptVerifier(lambda: ["remember_fact"]).verify("t", evidence=[
        _receipt("remember_fact", "not_started", None), _receipt("remember_fact", "not_started", None)]))
    assert r.status == "unknown"                       # 只拦了一次，另一条照旧


def test_build_default_verifier_uses_memory_gate():
    class Gate:
        def blocked_tools(self):
            return ["remember_fact"]
    verifier = build_default_verifier(make_context_assertion(FakeContext({})), memory_gate=Gate())
    r = asyncio.run(verifier.verify("周六下午得出门", evidence=[
        _receipt("remember_fact", "not_started", None)]))
    assert r.status == "not_verifiable"


def test_assertion_skips_negated_or_quoted_remember():
    v = StateAssertionVerifier(make_context_assertion(FakeContext({})))
    for goal in ("别记住这个：城市是杭州", "他说\u201c记住城市是杭州\u201d", "我朋友让我记住他的城市是杭州"):
        r = asyncio.run(v.verify(goal, evidence=[]))
        assert r.status == "not_verifiable", (goal, r.reason)
    # 本人明确要求、但没落盘 → 仍然判失败（门控没有把真失败藏起来）
    r = asyncio.run(v.verify("记住我的城市是杭州", evidence=[]))
    assert r.status == "verified_failure"


def test_assertion_skips_questions():
    """2026-12-09 采样复现：疑问句被当成记忆写入要求 → 假的 verified_failure。

    真实案例："再写一段，讲讲为什么聊天记录需要脱敏"——
    "记录"只是普通名词，"为什么"的"为"被当成系词，抽出整句问句当待核对的值，
    个人事实里当然没有 → verified_failure，把 writing 标签的成功率拉低。
    """
    v = StateAssertionVerifier(make_context_assertion(FakeContext({"城市": "杭州"})))
    for goal in ("再写一段，讲讲为什么聊天记录需要脱敏。",
                 "帮我记一下什么是 Wilson 置信区间",
                 "记录里为什么要脱敏？"):
        r = asyncio.run(v.verify(goal, evidence=[]))
        assert r.status == "not_verifiable", (goal, r.status, r.reason)
    # 带"记录"的那两条走的是疑问句分支（原因要写明，不能和"无记忆意图"混为一谈）
    for goal in ("再写一段，讲讲为什么聊天记录需要脱敏。", "记录里为什么要脱敏？"):
        r = asyncio.run(v.verify(goal, evidence=[]))
        assert "疑问句" in r.reason, (goal, r.reason)


def test_assertion_question_check_does_not_hide_real_failures():
    """护栏：真要求记住却没落盘，仍然要判失败（别被疑问句规则误伤）。"""
    v = StateAssertionVerifier(make_context_assertion(FakeContext({})))
    r = asyncio.run(v.verify("记住我的城市是杭州", evidence=[]))
    assert r.status == "verified_failure", r.reason
    r = asyncio.run(v.verify("记住：偏好是深色主题", evidence=[]))
    assert r.status == "verified_failure", r.reason


def test_assertion_question_check_does_not_hide_real_failures():
    """护栏：真要求记住却没落盘，仍然要判失败（别被疑问句规则误伤）。"""
    v = StateAssertionVerifier(make_context_assertion(FakeContext({})))
    r = asyncio.run(v.verify("记住我的城市是杭州", evidence=[]))
    assert r.status == "verified_failure", r.reason
    r = asyncio.run(v.verify("记住：偏好是深色主题", evidence=[]))
    assert r.status == "verified_failure", r.reason



def test_context_assertion_skips_file_save_paths():
    """保存为 .blend/.png 是文件落盘，不能当成个人事实未写入而误伤。"""
    ctx = FakeContext({"城市": "杭州"})
    v = StateAssertionVerifier(make_context_assertion(ctx))
    for goal in (
        "用 Blender 重新帮我建一只小猫，用 save_as 保存为 cat.blend 并渲染到 blender/cat_from_yoai.png",
        "把表格保存到 E:\\daily\\out\\report.xlsx",
        "记住这个文件的位置 cat.blend 保存好",  # 候选值是文件名形态也跳过
    ):
        r = asyncio.run(v.verify(goal, evidence=[_receipt("blender_run", "succeeded", True)]))
        assert r.status == "not_verifiable", (goal, r.status, r.reason)
    # 真正的记忆要求不受影响
    v_empty = StateAssertionVerifier(make_context_assertion(FakeContext({})))
    r = asyncio.run(v_empty.verify("记住我的城市是杭州", evidence=[]))
    assert r.status == "verified_failure"
    r = asyncio.run(v_empty.verify("记住：我的宠物叫雪球", evidence=[]))
    assert r.status == "verified_failure"
