"""证据标签补全 + 网关错误识别（evidence/tags.py、collector.finish、fingerprint 词典）。"""

from __future__ import annotations

from yai_core.types import AgentEvent, EventType

from yoai.evidence import ExecutionEvidence, ExecutionEvidenceCollector, SAMPLE_EVOLUTION
from yoai.evidence.outcome import FAILURE, outcome
from yoai.evidence.tags import (
    enrich_tags, gateway_error, is_follow_up, previous_session_tags, tool_tags,
)
from yoai.evolution.fingerprint import fingerprint


# --- 工具 → 标签 ---
def test_tool_tags_mapping():
    assert tool_tags(["file_list", "proj_inspect", "file_ro_inspect"]) == ("files",)
    assert tool_tags(["remember_fact", "web_search"]) == ("memory", "research")
    assert tool_tags(["shell_run", "now", "list_tools", "request_capability"]) == ()


# --- 接话短句 ---
def test_follow_up_detection():
    for text in ("？", "！", "现在呢？", "再试一次", "这次好了吗？", "先做呢？"):
        assert is_follow_up(text), text
    assert not is_follow_up("我刚刚上完课，有点累，想随便聊聊天气和周末安排")
    # 真实数据里被阈值 12 误判成接话的新话题
    assert not is_follow_up("测试一下流式效果")
    assert not is_follow_up("如果让你自己改UI，可行吗？")


# --- 合并优先级 ---
def test_enrich_priority_and_sources():
    tags, src = enrich_tags("记住城市", ("memory",), ["file_list"], ("research",))
    assert tags == ("files", "memory") and src == {"files": "tool", "memory": "text"}
    tags, src = enrich_tags("？", (), [], ("files",))
    assert tags == ("files",) and src == {"files": "inherited"}
    tags, _ = enrich_tags("？", (), ["web_fetch"], ("files",))          # 有直接证据就不继承
    assert tags == ("research",)
    tags, _ = enrich_tags("帮我把这周的会议纪要整理成一份正式报告发给团队", (), [], ("files",))
    assert tags == ()                                                    # 长句不继承
    tags, _ = enrich_tags("再试一次", (), [], ("chat",))
    assert tags == ()                                                    # 问候不继承


def test_previous_session_tags_picks_latest_in_same_session():
    items = [
        {"session_id": "s1", "created_at": "2026-11-24T01", "fingerprint_tags": ["memory"]},
        {"session_id": "s1", "created_at": "2026-11-24T03", "fingerprint_tags": ["files"]},
        {"session_id": "s2", "created_at": "2026-11-24T05", "fingerprint_tags": ["research"]},
        {"session_id": "s1", "created_at": "2026-11-24T04", "fingerprint_tags": ["writing"],
         "sample_class": "trial"},                                       # 试用样本不算
    ]
    assert previous_session_tags(items, "s1") == ("files",)
    assert previous_session_tags(items, "s1", before="2026-11-24T02") == ("memory",)
    assert previous_session_tags(items, "") == ()


# --- 网关错误 ---
def test_gateway_error_only_at_start():
    assert gateway_error("[模型网关错误] HTTP 400：bad")["stage"] == "gateway"
    assert gateway_error("  [模型网关错误] x") is not None
    assert gateway_error("这条回复解释了 [模型网关错误] 是什么") is None
    assert gateway_error("") is None


def _done(final_text="好的"):
    return AgentEvent(EventType.DONE, {"strategy": "react", "status": "ok", "final_text": final_text})


def test_collector_adds_tool_tags_inherits_and_flags_gateway():
    c = ExecutionEvidenceCollector()
    c.observe(AgentEvent(EventType.TOOL_CALL, {"tool": "file_list"}))
    c.observe(_done())
    ev = c.finish(session_id="s", task="那看看这个", task_fingerprint="k", fingerprint_tags=(),
                  sample_class=SAMPLE_EVOLUTION, expert_id=None, parent_id=None)
    assert ev.fingerprint_tags == ("files",) and ev.tag_sources == {"files": "tool"}

    c = ExecutionEvidenceCollector()
    c.observe(_done())
    ev = c.finish(session_id="s", task="？", task_fingerprint="k", fingerprint_tags=(),
                  sample_class=SAMPLE_EVOLUTION, expert_id=None, parent_id=None,
                  previous_tags=("memory",))
    assert ev.fingerprint_tags == ("memory",) and ev.tag_sources == {"memory": "inherited"}

    c = ExecutionEvidenceCollector()
    c.observe(_done("[模型网关错误] HTTP 400：tool_use ids were found without tool_result"))
    ev = c.finish(session_id="s", task="t", task_fingerprint="k", fingerprint_tags=(),
                  sample_class=SAMPLE_EVOLUTION, expert_id=None, parent_id=None)
    assert ev.status == "ok"                                   # 不改 Core 报的状态
    assert ev.errors[-1]["stage"] == "gateway"
    assert outcome(ev) == FAILURE                              # 但统计上算失败


def test_tag_sources_round_trip():
    ev = ExecutionEvidence.create(task="t", fingerprint_tags=("files",), tag_sources={"files": "tool"})
    again = ExecutionEvidence.from_dict(ev.to_dict())
    assert again.tag_sources == {"files": "tool"}
    old = ExecutionEvidence.from_dict({"task": "t"})                   # 旧数据没有这个字段
    assert old.tag_sources == {}


# --- 词典 ---
def test_fingerprint_files_tag():
    assert "files" in fingerprint("看看这个文件夹：X:\\sample\\dir").tags
    assert "files" in fingerprint("那看看这个：X:\\sample\\dir").tags           # 只有盘符路径
    assert "files" in fingerprint("再试试能不能落盘？").tags
    assert "files" not in fingerprint("更新一下我的 profile").tags            # 不误中 profile
    assert "chat" in fingerprint("下午好！").tags
