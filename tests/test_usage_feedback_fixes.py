"""2026-12-09 真实使用反馈修复的回归测试（#11 / #13 / #14）。

案例来自助手代跑 6 条小任务时真实产生的数据污染，不是凭空构造。
"""

from __future__ import annotations

from yoai.evolution.fingerprint import fingerprint
from yoai.verification.context_assertion import make_context_assertion


class _Context:
    """最小 PersonalContext 替身：只有一条与测试无关的个人事实。"""

    def list_all(self):
        return {"workflow": "用户偏好 vibe coding，基础架构自己掌控"}


def _assertion():
    return make_context_assertion(_Context())


# --- #11 验收器误判工单"验收："条款为记忆断言 ---
def test_meta_section_not_used_as_memory_assertion():
    """真实案例：记忆核验任务被误判 verified_failure。"""
    goal = ("【小任务 1/6 · 记忆核验】\n"
            "请按以下工单执行，全程只读，不要写任何文件、不要改设置：\n"
            "1. 回忆并复述你当前记住的关于我偏好的事实（如果有）；\n"
            "验收：给出可核对的事实条目；不确定就明确说不确定。")
    status, reason, _ = _assertion()(goal, [], {})
    assert status == "not_verifiable", (status, reason)
    assert "回顾" in reason


def test_recall_wording_is_not_write_intent():
    """'记住的关于…事实'是回顾，不是'记住 X=Y'写入意图。"""
    status, _, _ = _assertion()("回忆并复述你当前记住的关于我偏好的事实", [], {})
    assert status == "not_verifiable"


def test_real_write_intent_still_asserted():
    """真写入意图不能被误伤：有意图、有具体值 → 仍判 failure（mock 里没该值）。"""
    status, reason, _ = _assertion()("记住：我的城市是杭州", [], {})
    assert status == "verified_failure" and "杭州" in reason


def test_write_intent_present_returns_success():
    """真写入且值已落盘 → verified_success。

    用 context 里已存在的值做精确匹配；"我偏好 vibe coding" 抽出的候选是
    "我偏好"，与既有事实 "用户偏好 vibe coding" 非子串——那是匹配算法的
    既有局限，不属于本次三项修复范围。
    """
    status, reason, _ = _assertion()("记住：基础架构自己掌控", [], {})
    assert status == "verified_success", (status, reason)


# --- #13 否定式约束被标成能力标签 ---
def test_negative_constraint_does_not_produce_files_tag():
    assert fingerprint("全程只读，不要写任何文件、不要改设置").tags == ()
    assert fingerprint("请回答一句：1+1=几？不要写文件，不要调用工具").tags == ()
    assert fingerprint("不要写代码，只解释概念").tags == ()


def test_positive_file_intent_keeps_files_tag():
    assert "files" in fingerprint("列出文件夹内容（只读）").tags
    assert "files" in fingerprint("再试试能不能落盘？").tags  # 疑问不是禁止


def test_negative_clause_does_not_change_fingerprint_key():
    """屏蔽只用于标签匹配；指纹 key 必须保持稳定（历史数据兼容）。"""
    a = fingerprint("不要写任何文件")
    b = fingerprint("不要写任何文件")
    assert a.key == b.key
    assert a.normalized == "不要写任何文件"


# --- #14 temporal 词典缺日常时间词 ---
def test_temporal_daily_time_words():
    for task in (
        "告诉我当前的日期和星期几",
        "距离本周末还有几天",
        "今天几号？",
        "现在几点，按哪个时区",
    ):
        assert "temporal" in fingerprint(task).tags, task


def test_temporal_not_confused_with_planning():
    """temporal 只补时间词，不抢 planning 的'目标/安排'。"""
    fp = fingerprint("规划一下本周的目标和安排")
    assert "planning" in fp.tags
    assert "temporal" not in fp.tags
