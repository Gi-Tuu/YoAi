"""YoAi Capabilities — 暴露给 Core 内省的宿主业务能力。

这些是普通业务方法，没有任何 Agent 代码。AgentCore 通过内省把它们
变成工具（见 Core 的 discovery/introspect.py）。YoAi 与 Core 的职责边界：
Core 决定"何时调用、如何规划、如何执行"，这里只提供"个人上下文与目标"能力。

本文件还放了长期记忆写入门控 ``MemoryWriteGate``（2026-12-09）：它不是工具，
由 ``agent.py`` 挂到 remember_fact / remember_event 的 ``ToolGovernance.gate`` 上。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Literal

from yoai.context import PersonalContext
from yoai.goals import VALID_STATUS, GoalManager
from yoai.temporal_memory import TemporalMemory

# 目标状态的常见说法 → 规范值。模型说的是中文或 in_progress 这类变体，
# 直接判非法会让它以为没有这个能力（2026-12-09 真实采样：模型只能说"做不到"）。
_STATUS_ALIASES: dict[str, str] = {
    "active": "active", "in_progress": "active", "inprogress": "active",
    "doing": "active", "started": "active", "进行中": "active",
    "开始": "active", "启动": "active", "在做": "active",
    "pending": "pending", "todo": "pending", "not_started": "pending",
    "待开始": "pending", "未开始": "pending", "待办": "pending",
    "done": "done", "completed": "done", "finished": "done",
    "已完成": "done", "完成": "done", "做完了": "done",
    "cancelled": "cancelled", "canceled": "cancelled", "abandoned": "cancelled",
    "已取消": "cancelled", "取消": "cancelled", "放弃": "cancelled",
}
#: 旧的记忆只读工具名：方法保留给内部/测试调用，但不再注册为独立工具，
#: 模型侧统一走 memory_query（2026-12-21 工具合并，7 个只读入口 → 1 个）。
LEGACY_MEMORY_TOOL_NAMES: frozenset[str] = frozenset({
    "all_topics", "events_between", "facts_by_tag", "list_facts",
    "recall_fact", "recent_events", "related_events", "summarize_theme",
})


def _event_view(e: dict[str, Any]) -> dict[str, Any]:
    """memory_query 返回给模型的事件视图：去掉内部记录时间戳 recorded_at，避免误导事件时间推理。"""
    out: dict[str, Any] = {"what": e.get("what", ""), "event_time": e.get("event_time", "")}
    if e.get("speaker"):
        out["speaker"] = e["speaker"]
    if e.get("tag"):
        out["tag"] = e["tag"]
    if str(e.get("evidence") or "").strip():
        out["evidence"] = e["evidence"]
    return out


def _compact_evidence(evidence: str, topic: str, what: str, max_chars: int = 380) -> str:
    """从多轮证据窗口中抽出与主题最相关的完整发言行/句子（保留说话人前缀与相对时间词）。

    单句短证据原样保留；多行窗口按查询词与事件词重叠打分，优先带上相邻因果问答句；
    单行超长时进一步切到句级围绕查询命中居中截取，避免答案在长段后半句被头部硬切丢掉。
    """
    import re
    from yoai.temporal_memory import _match_keys, _STOPWORDS

    ev = str(evidence or "").strip()
    if not ev or len(ev) <= max_chars:
        return ev
    lines = [ln.strip() for ln in ev.split("\n") if ln.strip()]
    if not lines:
        return ev[:max_chars]

    def _keys(txt: str) -> set[str]:
        out: set[str] = set()
        for tok in re.findall(r"[a-z0-9]+", txt.lower()):
            if tok not in _STOPWORDS and (len(tok) > 1 or tok.isdigit()):
                out.update(_match_keys(tok))
        return out

    qk = _keys(topic)
    wk = _keys(what)
    scores: list[float] = []
    for ln in lines:
        lk = _keys(ln)
        sc = 2.2 * len(lk & qk) + 1.0 * len(lk & wk)
        if ":" in ln and len(ln.split(":", 1)[1].strip()) > 15:
            sc += 1.0
        if re.search(r"\b(last|ago|yesterday|week|month|year|weekend)\b|\d", ln.lower()):
            sc += 0.8
        scores.append(sc)
    best_i = max(range(len(lines)), key=lambda i: scores[i])
    picked = {best_i}
    if scores[best_i] > 0:
        neighbors = [j for j in (best_i - 1, best_i + 1) if 0 <= j < len(lines)]
        neighbors.sort(key=lambda j: scores[j], reverse=True)
        for j in neighbors:
            cand = "\n".join(lines[k] for k in sorted(picked | {j}))
            if scores[j] >= max(2.0, scores[best_i] * 0.35) and len(cand) <= max_chars:
                picked.add(j)
                break
    out_txt = "\n".join(lines[k] for k in sorted(picked))
    if len(out_txt) <= max_chars:
        return out_txt
    one = lines[best_i]
    if len(one) <= max_chars:
        return one

    # 单行超长：保留短说话人/日期前缀，围绕句级得分最高句组装，而非从头硬切
    prefix = ""
    body = one
    m_pre = re.match(r"^(\[[^\]]+\]\s*[^:]{1,20}:\s*)", one)
    if m_pre:
        prefix = m_pre.group(1)
        body = one[m_pre.end():]
    else:
        sp_idx = one.find(": ")
        if 0 < sp_idx <= 32:
            prefix = one[: sp_idx + 2]
            body = one[sp_idx + 2:]
    segs = [s.strip() for s in re.split(r"(?<=[.!?;])\s+", body) if s.strip()]
    if len(segs) > 1:
        s_scores = [
            2.5 * len(_keys(s) & qk) + 1.0 * len(_keys(s) & wk)
            + (0.8 if re.search(r"\d|\b(last|ago|yesterday|week|month|year)\b", s.lower()) else 0.0)
            for s in segs
        ]
        bi = max(range(len(segs)), key=lambda k: s_scores[k])
        s_pick = [bi]
        for nb in (bi + 1, bi - 1):
            if 0 <= nb < len(segs):
                cand_ids = sorted(set(s_pick) | {nb})
                cand_txt = prefix + " ".join(segs[k] for k in cand_ids)
                if len(cand_txt) <= max_chars and s_scores[nb] >= max(2.0, s_scores[bi] * 0.3):
                    s_pick = cand_ids
        out_s = (prefix + " ".join(segs[k] for k in s_pick)).strip()
        if len(out_s) <= max_chars and out_s != one:
            return out_s
        one = prefix + segs[bi] if (prefix + segs[bi]).strip() else segs[bi]

    # 单句仍超长：围绕最稀有查询词命中位置开窗，而非从第 0 字符切掉答案尾部
    low_one = one.lower()
    pos = -1
    for tok in sorted((k for k in qk if len(k) >= 3), key=len, reverse=True):
        p = low_one.find(tok)
        if p >= 0:
            pos = p
            break
    if pos < 0:
        pos = 0
    inner_cap = max(40, max_chars - 4)
    start = max(0, min(pos - inner_cap // 3, len(one) - inner_cap))
    end = min(len(one), start + inner_cap)
    sp_r = one.rfind(" ", start, end)
    if sp_r > start + inner_cap // 2:
        end = sp_r
    chunk = one[max(0, start):end].strip()
    return ("…" if start > 0 else "") + chunk + ("…" if end < len(one) else "")


def _compact_event_view(e: dict[str, Any], topic: str, ev_max: int = 380) -> dict[str, Any]:
    out: dict[str, Any] = {"what": e.get("what", ""), "event_time": e.get("event_time", "")}
    ev = _compact_evidence(str(e.get("evidence") or ""), topic, str(e.get("what") or ""), max_chars=ev_max)
    if ev.strip():
        out["evidence"] = ev
    return out


def _what_sig(what: str) -> set[str]:
    import re
    from yoai.temporal_memory import _match_keys, _STOPWORDS
    s: set[str] = set()
    for tok in re.findall(r"[a-z0-9]+", str(what or "").lower()):
        # 数字（含 1~2 位如 5/20/30）必须保留在签名中，否则不同数量/日期的事件会被误判重复
        if tok not in _STOPWORDS and (len(tok) > 2 or tok.isdigit()):
            s.update(_match_keys(tok))
    return s


def _num_sig(what: str) -> frozenset[str]:
    """抽取事件中的数值集合（含小数/千分位归一），用于防止不同数值事件被去重合并。"""
    import re
    out = set()
    for n in re.findall(r"\d[\d,]*(?:\.\d+)?", str(what or "")):
        clean = n.replace(",", "")
        try:
            out.add(str(float(clean)).rstrip("0").rstrip(".") if "." in clean else str(int(clean)))
        except ValueError:
            out.add(clean)
    return frozenset(out)


def _dedup_similar_events(events: list[dict[str, Any]], thresh: float = 0.72) -> list[dict[str, Any]]:
    """合并 overlap 回放窗口造成的近似重复事件，避免计数虚高和挤占展示位。

    两条硬约束：
    1. 数值集合不同的事件永不合并（如 5 km 与 20 km、$20 与 $50 是不同事实/更新）；
    2. 真重复合并时把互补的原文证据行并入保留项（浅拷贝，不改调用方原 dict），不因去重丢证据。
    """
    kept: list[dict[str, Any]] = []
    sigs: list[set[str]] = []
    nums: list[frozenset[str]] = []
    for e in events:
        sig = _what_sig(str(e.get("what", "")))
        ns = _num_sig(str(e.get("what", "")))
        dup_i = -1
        if sig:
            for i, (s, n) in enumerate(zip(sigs, nums)):
                if n != ns:
                    continue
                uni = len(sig | s)
                if uni and len(sig & s) / uni >= thresh:
                    dup_i = i
                    break
        if dup_i < 0:
            kept.append(dict(e) if isinstance(e, dict) else e)
            sigs.append(sig)
            nums.append(ns)
        else:
            old_ev = str(kept[dup_i].get("evidence") or "")
            new_ev = str(e.get("evidence") or "")
            if new_ev and len(old_ev) < 1400:
                extra_lines = [ln for ln in new_ev.split("\n") if ln.strip() and ln.strip() not in old_ev]
                if extra_lines:
                    merged = (old_ev + "\n" + "\n".join(extra_lines)).strip()[:1500]
                    kept[dup_i] = {**kept[dup_i], "evidence": merged}
    return kept


def _utterance_views(
    u_hits: list[dict[str, Any]],
    target: str,
    existing_event_views: list[dict[str, Any]],
    *,
    limit: int = 4,
) -> list[dict[str, Any]]:
    """把原话片段层命中转成与事件同构的精简视图，并去掉已被事件证据覆盖的冗余片段。"""
    import re
    norm_ev = [re.sub(r"\s+", " ", str(v.get("evidence") or "").lower()) for v in existing_event_views]
    picked: list[dict[str, Any]] = []
    picked_sigs: list[set[str]] = []

    def _ctoks(s: str) -> set[str]:
        return {w for w in re.findall(r"[a-z0-9]+", s.lower()) if len(w) >= 3}

    for h in u_hits or []:
        txt = str(h.get("text") or "").strip()
        if not txt:
            continue
        body = _compact_evidence(txt, target, target, max_chars=190) or txt[:185]
        body_clean = body.lstrip("-*0123456789. \n") or txt[:115]
        day = str(h.get("date") or "")
        spk = "assistant" if h.get("speaker") == "assistant" else "user"
        frag = re.sub(r"\s+", " ", body_clean[:42].lower())
        if len(frag) >= 24 and any(frag in ev for ev in norm_ev):
            continue  # 该原句已经出现在某条事件证据里，不重复占位
        csig = _ctoks(body_clean)
        dup = False
        for s in picked_sigs:
            uni = len(csig | s)
            if uni and len(csig & s) / uni >= 0.65:
                dup = True
                break
        if dup:
            continue
        what_body = re.sub(r"\s+", " ", body_clean).strip()
        what = (f"[{'助手原话' if spk == 'assistant' else '用户原话'}] " + what_body[:102])[:120]
        picked.append({
            "what": what,
            "event_time": day,
            "speaker": spk,
            "evidence": f"[{day}] {spk}: {what_body[:185]}" if day else f"{spk}: {what_body[:185]}",
        })
        picked_sigs.append(csig)
        if len(picked) >= max(0, int(limit)):
            break
    return picked


def _pack_budget(views: list[dict[str, Any]], budget_chars: int = 3050) -> list[dict[str, Any]]:
    """按序列化总长预算装填完整条目，保证工具输出在 Core 出站治理预算内 100% 不被截断。"""
    import json
    packed: list[dict[str, Any]] = []
    used = 16
    for v in views:
        ln = len(json.dumps(v, ensure_ascii=False)) + 2
        if packed and used + ln > budget_chars:
            break
        if not packed and used + ln > budget_chars and "evidence" in v:
            v = dict(v)
            v["evidence"] = v["evidence"][: max(80, budget_chars - 200)]
            ln = len(json.dumps(v, ensure_ascii=False)) + 2
        if used + ln > budget_chars + 120:
            break
        packed.append(v)
        used += ln
    return packed


class PersonalCapabilities:
    """把 Personal Context + Goal Manager 包装成一组可内省的工具方法。

    temporal_memory 可选：注入后额外暴露"带发生时间"的事件记忆工具，
    用于时间推理与跨会话聚合。不注入则工具集与旧版完全一致（向后兼容）。
    """

    def __init__(
        self,
        context: PersonalContext,
        goals: GoalManager,
        temporal_memory: TemporalMemory | None = None,
    ) -> None:
        self._context = context
        self._goals = goals
        self._tmem = temporal_memory

    # --- Personal Context 工具 ---
    def remember_fact(self, key: str, value: str, tag: str = "", mode: Literal["replace", "append"] = "replace") -> str:
        """记住一条个人事实或偏好。更新前先用 memory_query 读旧值确认原键名与内容；mode=replace 覆盖单值，mode=append 追加合并去重。"""
        return self._context.remember(key, value, tag=tag, mode=mode)

    def recall_fact(self, key: str) -> str:
        """按名称取回一条已记住的个人事实。"""
        value = self._context.recall(key)
        return "未找到" if value is None else str(value)

    def memory_query(self, mode: str = "facts", key: str = "", tag: str = "",
                     topic: str = "", start: str = "", end: str = "",
                     limit: int = 8) -> Any:
        """只读查询长期记忆（个人事实/事件）。mode：facts=全部事实；fact=按key取；fact_tag=按tag聚合；
        events=按start/end(ISO)列事件；recent=最近limit条；related=按topic找相关事件及原句；
        summary=主题去重事件计数及摘要列表；topics=全部主题。"""
        m = str(mode or "facts").strip().lower()
        if m in ("facts", "list_facts"):
            return self.list_facts()
        if m in ("fact", "recall_fact"):
            if not str(key or "").strip():
                return {"error": "mode=fact 时必须提供 key"}
            return self.recall_fact(str(key).strip())
        if m in ("fact_tag", "facts_by_tag", "tag"):
            target = str(tag or topic or key or "").strip()
            if not target:
                return {"error": "mode=fact_tag 时必须提供 tag（或 topic/key）"}
            return self.facts_by_tag(target)
        if m in ("events", "events_between"):
            if not str(start or "").strip() or not str(end or "").strip():
                return {"error": "mode=events 时必须提供 start 和 end（ISO 8601）"}
            evs = self.events_between(start, end)
            return _pack_budget([_compact_event_view(e, topic or key, 320) for e in evs], 3050)
        if m in ("recent", "recent_events"):
            n = max(1, min(30, int(limit or 10)))
            evs = self.recent_events(n)
            return _pack_budget([_compact_event_view(e, topic or key, 320) for e in evs], 3050)
        if m in ("related", "related_events"):
            target = str(topic or key or tag or "").strip()
            if not target:
                return {"error": "mode=related 时必须提供 topic（或 key/tag）"}
            n = max(1, min(30, int(limit or 8)))
            raw_hits = self.related_events(target, limit=max(n * 3, 24))
            dedup = _dedup_similar_events(raw_hits, thresh=0.78)
            ev_views = [_compact_event_view(e, target, 300) for e in dedup]
            u_hits = self._tmem.search_utterances(target, limit=8) if self._tmem is not None else []
            u_views = _utterance_views(u_hits, target, ev_views[:max(n, 15)], limit=4)
            if u_views:
                head_n = min(len(ev_views), max(n - len(u_views), 6))
                views = (ev_views[:head_n] + u_views + ev_views[head_n:])[:max(n, 15)]
            else:
                views = ev_views[:max(n, 15)]
            return _pack_budget(views, 3050)
        if m in ("summary", "summarize_theme"):
            target = str(topic or key or tag or "").strip()
            if not target:
                return {"error": "mode=summary 时必须提供 topic（或 key/tag）"}
            raw_hits = self.related_events(target, limit=200)
            dedup = _dedup_similar_events(raw_hits, thresh=0.74)
            views = [_compact_event_view(e, target, 190) for e in dedup]
            shown = _pack_budget(views, 2900)
            return {
                "topic": target,
                "count": len(dedup),
                "shown": len(shown),
                "events": shown,
            }
        if m in ("topics", "all_topics"):
            return self.all_topics()
        return {"error": "mode 只能是 facts / fact / fact_tag / events / recent / related / summary / topics"}

    def list_facts(self) -> dict[str, Any]:
        """列出全部已记住的个人事实。"""
        return self._context.list_all()

    def forget_fact(self, key: str) -> str:
        """删除一条已记住的个人事实（按键名精确匹配）。删除不可恢复；
        键名不确定时先用 memory_query(mode='facts') 查准确键名。"""
        removed = self._context.forget(key)
        return f"已删除：{key}" if removed else f"没有名为 {key} 的事实（先用 memory_query(mode='facts') 查）"

    def now(self) -> str:
        """当前本地时间（ISO 8601 带时区）。给事件打 event_time、排序、
        算"多久之前"都需要先取这个真实时钟，不要自己猜时间。"""
        from datetime import datetime
        return datetime.now().astimezone().isoformat(timespec="seconds")

    # --- Goal Manager 工具 ---
    def create_goal(self, title: str, steps: list[str] | None = None) -> str:
        """创建一个长期目标，可附带步骤列表，返回目标 id。"""
        return self._goals.create_goal(title, steps)

    def complete_goal(self, goal_id: str) -> bool:
        """把一个长期目标标记为已完成。"""
        return self._goals.set_status(goal_id, "done")

    def set_goal_status(self, goal_id: str, status: str) -> str:
        """把一个长期目标的状态改成指定状态。

        status 取 pending（待开始）/ active（进行中）/ done（已完成）/ cancelled（已取消），
        也接受中文说法（"进行中""完成""取消"）和 in_progress / completed 这类常见写法。
        goal_id 不确定时先用 list_goals 查准确 id。"""
        goal = self._goals.get_goal(goal_id)
        if goal is None:
            return f"找不到目标 {goal_id}；先用 list_goals 查准确 id。"
        canonical = _STATUS_ALIASES.get(str(status).strip().lower(),
                                        str(status).strip().lower())
        if canonical not in VALID_STATUS:
            return (f"状态只能是 {'/'.join(VALID_STATUS)}（或中文说法"
                    f"「待开始/进行中/已完成/已取消」），收到的是 {status!r}。")
        if not self._goals.set_status(goal_id, canonical):
            return "目标状态未修改，请先在并行路线中汇合或收队。"
        return f"目标 {goal_id}（{goal.get('title', '')}）的状态已改为 {canonical}。"

    def update_goal_steps(self, goal_id: str, steps: list[str],
                          mode: str = "replace") -> str:
        """更新一个**已存在**长期目标的步骤列表。

        要拆解一个目标的步骤时用这个，**不要为"改步骤"另建一个目标**——
        那会在列表里留下同名重复目标。goal_id 不确定时先用 list_goals 查准确 id。

        mode="replace"（默认）整份替换成你给的步骤；mode="append" 追加到现有步骤后面。
        整份替换时，步骤名前加 [x] 表示该步已完成，[ ] 表示未完成。不加标记沿用同名步骤进度。
        目标整体完成仍需更新目标状态。返回更新后的步骤数。"""
        goal = self._goals.get_goal(goal_id)
        if goal is None:
            return f"找不到目标 {goal_id}；先用 list_goals 查准确 id。"
        if mode not in ("replace", "append"):
            return f"mode 只能是 replace（整份替换）或 append（追加），收到的是 {mode!r}。"
        if not self._goals.update_steps(goal_id, steps, mode=mode):
            return f"更新目标 {goal_id} 的步骤失败。"
        updated = self._goals.get_goal(goal_id) or {}
        return (f"目标 {goal_id}（{goal.get('title', '')}）的步骤已更新："
                f"现在共 {len(updated.get('steps') or [])} 条。")

    def list_goals(self) -> list[dict[str, Any]]:
        """列出全部长期目标及其状态。"""
        return self._goals.list_goals()

    # --- 时间记忆工具（可选，注入 temporal_memory 后可用）---
    def remember_event(
        self, what: str, event_time: str = "", tag: str = "",
        topics: list[str] | None = None, speaker: str = "user",
    ) -> str:
        """记住一件发生的事。event_time 用 ISO 8601；topics 填细粒度主题；speaker 填 user 或 assistant。"""
        if self._tmem is None:
            return "时间记忆未启用"
        return self._tmem.remember_event(
            what, event_time=event_time, tag=tag, topics=topics, speaker=speaker
        )

    def events_between(self, start: str, end: str) -> list[dict[str, Any]]:
        """查某段时间（ISO 8601）内发生了哪些事，按时间排序。"""
        if self._tmem is None:
            return []
        return self._tmem.events_between(start, end)

    def facts_by_tag(self, tag: str) -> list[dict[str, Any]]:
        """按主题聚合所有相关事件，用于跨会话汇总（如统计手足总数）。"""
        if self._tmem is None:
            return []
        return self._tmem.facts_by_tag(tag)

    def related_events(self, topic: str, limit: int = 20) -> list[dict[str, Any]]:
        """按细粒度主题（如 jewelry / camping）找出相关事件，跨会话聚合取全。"""
        if self._tmem is None:
            return []
        return self._tmem.related_events(topic, limit=limit)

    def summarize_theme(self, topic: str) -> dict[str, Any]:
        """汇总某主题的全部事件与数量，用于"总共几件/多少次"类求和题。"""
        if self._tmem is None:
            return {"topic": topic, "count": 0, "events": []}
        return self._tmem.summarize_theme(topic)

    def all_topics(self) -> list[str]:
        """列出所有已知主题，帮助发现该查什么。"""
        return [] if self._tmem is None else self._tmem.all_topics()

    def recent_events(self, n: int = 10) -> list[dict[str, Any]]:
        """最近 n 条事件（新的在前）。删除前先用它核对事件的准确原文。"""
        if self._tmem is None:
            return []
        return self._tmem.recent_events(n)

    def forget_event(self, what: str, tag: str = "") -> str:
        """删除一条已记住的事件（按 what 原文精确匹配，tag 可选收窄）。
        删除不可恢复；what 必须用 memory_query(mode='recent' / 'fact_tag') 查到的准确原文，
        不要凭记忆改写。"""
        if self._tmem is None:
            return "时间记忆未启用"
        count = self._tmem.forget(what, tag=tag)
        if count == 0:
            return "没有精确匹配的事件（先用 memory_query(mode='recent' / 'fact_tag') 查准确原文）"
        return f"已删除 {count} 条匹配事件"


# =============================================================================
# 长期记忆写入门控（2026-12-09，工单"临时安排误写长期记忆"）
#
# 问题：周末四轮临时安排里，模型自己调了三次 remember_fact，留下两条"周末长期偏好"；
# 收据 succeeded → 整轮 verified_success。remember_fact 在落盘前没有任何检查。
#
# 参照：OpenClaw 把长期记忆（MEMORY.md：耐久事实、偏好、决定）和日常运行上下文
# （按日期的 daily notes）分开，用户要记就直接说"Remember that…"；并且"记忆不负责执法"，
# 硬控制交给审批 / 沙箱。LangGraph 同样分短期（会话线程内）和长期（跨线程的事实 / 偏好）。
# YoAi 的临时安排本来就在本轮会话上下文里，所以门控只决定"能不能进长期层"。
#
# 判断只看**用户本轮原话**（不看模型参数里写了什么，旧轮授权不延续），综合几条信号，
# 不靠单个关键词：明确的长期要求、否定指令、引号 / 转述、临时安排、稳定自述、写入内容与原话的重合度。
# 低置信时拒绝：内容留在本轮会话上下文，不跨会话落盘。拒绝发生在 Core 的 gate（handler 之前），
# 所以收据是 not_started、没有副作用，也不会被记成 succeeded。
# =============================================================================

_QUOTED = re.compile(r"「[^」]*」|『[^』]*』|“[^”]*”|\"[^\"]*\"|‘[^’]*’|《[^》]*》")
_CLAUSE_END = re.compile(r"[，,。；;！!？?\n]|\.(?=\s|$)")

_NEGATION = re.compile(
    # 完整记录动词：否定整个记录动作
    r"(?:别|不要|不用|无需|不必|勿|没必要|不需要)(?:再|帮我|给我|把它|把这些?|这些?)?"
    r"(?:记住|记下|记录|记成|记为|记作|记到|存下|存成|存起来|保存|写进|写入|当成|当作|作为"
    # 2026-12-10 修正：裸"记"仅当**紧跟否定词且后接句尾/标点/语气词**才算整轮否定
    # （"别记了""不要记"）。「不要记寒暄」是排除某类内容，不是不让记任何事；
    # 旧正则把"不要记"当整轮否定，误伤了含此句的所有记忆写入（评测 prompt）。
    r"|记(?=[，,。；;！!？?\s]|$|了|着|过))"
    r"|(?:只|仅)(?:是|用于|用在|限于|限|针对|适用于|在)?(?:这一?次|本次|今天|这周末?|这个周末|当前|眼下)"
    r"|(?:这一?次|本次)(?:就行|就好|而已|用一下|用完就算)"
    r"|\b(?:don'?t|do not|never)\s+(?:remember|save|store|memori[sz]e)\b"
    r"|\b(?:just|only)\s+for\s+(?:now|this time|today)\b",
    re.IGNORECASE,
)
_EXPLICIT = re.compile(
    r"记住|记下|记一下|记好|牢记|存一下|存下来|存起来|保存下来|写进(?:长期)?记忆|别忘了|别忘记|不要忘了"
    r"|(?:帮我|给我|请|麻烦)记录|记录(?:一下|下来)|记录[:：]|记个|记一笔"
    r"|\b(?:remember(?: that)?|keep in mind|don'?t forget)\b",
    re.IGNORECASE,
)
_EXPLICIT_NOT_REQUEST_AFTER = re.compile(r"^(?:了吗|了没|没有|吗|的|了么)")
_SELF_REMEMBERED_BEFORE = re.compile(r"我(?:已经|都|也)?$")
_ASKED_ME_BEFORE = re.compile(r"[帮让叫给替请]我(?:已经|都|也)?$")
_REPORTED = re.compile(
    r"(?:他|她|他们|她们|别人|有人|朋友|同事|老板|老师|妈妈|爸爸|对方|客户)[^，,。；;]{0,6}"
    r"(?:说|讲|让|叫|要求|告诉|提醒)"
)
_DURABLE = re.compile(
    r"(?:从今以后|从现在(?:起|开始)|以后(?!再)|今后|往后|将来|每次都|一直都|长期|永远|默认)"
    r"(?=[^，,。；;]{0,8}(?:都|每次|给我|帮我|请|要|别|不要|总是|一律|默认|就|按))"
    r"|从今以后|从现在(?:起|开始)"
    r"|\b(?:from now on|going forward|every time)\b",
    re.IGNORECASE,
)
_TEMPORAL = re.compile(
    r"这周末?|这个周末|本周末?|下周|今天|明天|后天|今晚|今早|明早|明晚|当天|这几天|最近几天"
    r"|周[一二三四五六日天末]|星期[一二三四五六日天]|礼拜[一二三四五六日天]"
    r"|上午|下午|中午|晚上|早上|这一?次|本次|临时|暂时"
    r"|\b(?:today|tonight|tomorrow|this (?:weekend|week|time))\b",
    re.IGNORECASE,
)
_PLAN_INTENT = re.compile(r"安排|计划|日程|行程|清单|待办|备忘|规划|排一下|排松|重排|理一下|想|打算|准备|得|要去|要做")
_PLAN_STRONG = re.compile(r"安排|日程|行程|清单|待办|备忘|排一下|排松|重排|理一下")
# 2026-12-09 复审：授权要绑定到"记住"指向的那句话，临时待办要按分句识别
_SENTENCE_END = re.compile(r"[。！!？?；;\n]|\.(?=\s|$)")
_SCOPE_LEAD = re.compile(r"^[\s:：，,、]*(?:that\s+)?", re.IGNORECASE)
_FUTURE_TIME = re.compile(
    r"这周末?|这个周末|本周末?|下周|下个?月|明天|后天|今晚|明早|明晚|待会|一会儿|回头"
    r"|周[一二三四五六日天末]|星期[一二三四五六日天]|礼拜[一二三四五六日天]"
    r"|\b(?:tomorrow|tonight|next (?:week|month)|this (?:weekend|week))\b",
    re.IGNORECASE,
)
_PAST = re.compile(
    r"上周|上个?月|上次|昨天|前天|去年|前年|之前|以前|已经|刚才|刚刚|那天|当时"
    r"|[一-鿿]了(?![吗呢吧啊么嘛])[一-鿿\d]|(?<!不)过(?![一会儿])[一-鿿\d]"
    r"|\b(?:yesterday|last (?:week|month|year|night)|ago|went|bought|got|was|were|had|did)\b",
    re.IGNORECASE,
)
_SELF_STABLE = re.compile(
    r"我(?:叫|的名字(?:是|叫)|名字叫|住在|来自|老家|对[^，,。；;]{1,10}过敏|的生日|生日是|不吃|吃素"
    r"|平时|习惯|通常|一般都?|总是|一直|喜欢|讨厌|偏好|爱吃|爱喝"
    r"|在[^，,。；;]{1,12}(?:工作|上班|上学|读书)"
    r"|是(?:个|一名|一位)?[^，,。；;]{0,8}(?:人|工程师|学生|老师|程序员|设计师|医生))"
    r"|\b(?:my (?:name|birthday)|i (?:am|'m) (?:a|an)|i live|i work|i prefer|i usually|i always|i'?m allergic)\b",
    re.IGNORECASE,
)
_PREFERENCE_LIKE = re.compile(
    r"偏好|喜好|习惯|规则|原则|以后|今后|总是|每次|默认|每天最多|每周最多"
    r"|\b(?:preference|prefer|habit|rule|always|style)\b",
    re.IGNORECASE,
)
_CJK = re.compile(r"[一-鿿]")
_LATIN = re.compile(r"[a-z0-9]{2,}")

GROUNDED_RATIO = 0.5          # 写入内容至少一半的字片段要出现在本轮原话里
# 算重合度前先去掉模型改写时常加的套话（"用户偏好…""User prefers…"），只比实际内容
_GENERIC = re.compile(
    r"用户|偏好|喜欢|习惯|通常|一般|总是|平时|我的?|他的?|她的?"
    r"|\b(?:user'?s?|prefers?|likes?|loves?|usually|always|the|an?|is|are|to)\b",
    re.IGNORECASE,
)


def _tokens(text: str) -> set[str]:
    """中文按连续汉字段取相邻两字（单字段取单字），拉丁按词。"""
    text = (text or "").lower()
    out: set[str] = set()
    for run in re.findall(r"[一-鿿]+", text):
        if len(run) > 1:
            out.update(run[i:i + 2] for i in range(len(run) - 1))
        else:
            out.add(run)
    out.update(_LATIN.findall(text))
    return out


def grounding(value: str, turn: str) -> float:
    """写入内容与本轮原话的重合度（中文按相邻两字、拉丁按词）。"""
    value = str(value or "").strip()
    if not value:
        return 0.0
    tokens = _tokens(_GENERIC.sub(" ", value)) or _tokens(value)
    if not tokens:
        return 1.0 if value in (turn or "") else 0.0
    return len(tokens & _tokens(turn)) / len(tokens)


@dataclass(frozen=True)
class TurnIntent:
    """一轮用户原话里与"长期记忆"有关的信号。"""

    text: str
    explicit: bool = False        # 明确要求长期记住（不在引号里、不是转述、不是提问）
    negated: bool = False         # 明确不让记 / 只用于这次
    temporary: bool = False       # 临时安排（且没有明确的长期要求）
    self_stable: bool = False     # 稳定的个人自述（我叫 / 住在 / 对…过敏 / 习惯…）
    stable_clauses: tuple[str, ...] = ()   # 哪几个分句是稳定自述（分句里没有时间词）
    explicit_scopes: tuple[str, ...] = ()  # "记住"实际指向的内容（只到本句结束）
    plan_clauses: tuple[str, ...] = ()     # 临时待办 / 计划分句（未来时间、安排类词）
    past_clauses: tuple[str, ...] = ()     # 已经发生的事（上周 / 昨天 / 买了…）
    clauses: tuple[str, ...] = ()
    scope_pool_clauses: tuple[str, ...] = ()  # 泛化指代壳（「把这些/上述内容记住」）扩展出的非临时原话分句池
    reasons: tuple[str, ...] = ()


def _sentence_bounds(text: str, pos: int) -> tuple[int, int]:
    start = max((x.end() for x in _SENTENCE_END.finditer(text, 0, pos)), default=0)
    m = _SENTENCE_END.search(text, pos)
    return start, (m.start() if m else len(text))


def _scope_of(text: str, start_pos: int, end_pos: int) -> str:
    """"记住"指向的内容：标记之后到本句结束；标记在句尾（"这个要记住"）时取标记之前。"""
    s_start, s_end = _sentence_bounds(text, start_pos)
    after = _SCOPE_LEAD.sub("", text[end_pos:s_end]).strip()
    if after:
        return after
    return text[s_start:start_pos].strip(" ：:，,、")


# 「把/将 X 记一下」：把/将引导的处置宾语 X（宾语在记忆动词之前，不属于 after 片段）
_BA_OBJ_RE = re.compile(r"(?:^|[，,：:\s]|请|帮我|给我|帮忙|麻烦)[把将]\s*([^，,。；;！？!?\n]{2,80})$")
# 记忆动词后面紧跟的并非宾语、而是叮嘱/请求尾句（「记一下，别记错了」「记住，顺便查下天气」）
_TRAILING_NON_OBJ_RE = re.compile(r"^[，,、\s]*(?:别记错|别忘了|别忘|谢谢|感谢|好吗|行吗|好不好|顺便|另外帮我|帮我)")

# 泛化指代壳填充词：scope 剥掉这些词后为空，说明用户是用指代词指代前文/整段，而不是点名了某一句具体文字
_SCOPE_SHELL_WORDS = (
    "聊天记录", "these facts for later", "for later reference", "for later", "long-term",
    "长期记忆", "个人事实", "长期事实", "长期", "这些", "那些", "这点", "上述", "以上", "上面", "上面说", "上面说的",
    "下面", "以下", "这段", "这篇", "这份", "前文", "刚才", "刚说", "说的", "对话", "聊天", "内容", "要点",
    "细节", "事实", "信息", "记录", "东西", "情况", "事情", "全部", "重要", "请", "帮我", "给我", "帮忙",
    "麻烦", "把", "将", "的", "都", "也", "一下", "全部", "facts", "information", "details", "points",
    "content", "conversation", "chat", "these", "those", "this", "the", "all", "important", "to", "of", "remember",
)
_SCOPE_PUNCT_STRIP = " \t\r\n，,。；;：:、.\"'“”‘’「」『』（）()！!？?-_"


def _is_generic_scope_shell(scope: str) -> bool:
    """判断 scope 是否只是「把这些/上述内容/这些事实/these facts」等纯指代壳，不含具体事实实词。"""
    t = str(scope or "").strip().lower()
    if not t:
        return False
    # 反复剥离壳词（按长度降序避免短词先切碎长词）
    changed = True
    words = sorted(set(_SCOPE_SHELL_WORDS), key=len, reverse=True)
    while changed:
        changed = False
        for w in words:
            if w and w in t:
                t = t.replace(w, " ")
                changed = True
    t = t.strip(_SCOPE_PUNCT_STRIP)
    return not t


def _ba_object_from_prefix(prefix: str) -> str:
    """从「记住/记一下」之前的原文片段提取「把/将 X」里的宾语 X（保留引号内正文文字）。"""
    seg = prefix.rstrip(" \t\r\n，,、：:")
    m = _BA_OBJ_RE.search(seg)
    if not m:
        return ""
    obj = m.group(1).strip()
    # 剥掉外层成对引号但保留引号里的正文（用户特意用引号标出要记住的原话）
    obj = obj.strip(" \t\r\n，,、")
    if len(obj) >= 2 and obj[0] in "「『“\"'" and obj[-1] in "」』”\"'":
        obj = obj[1:-1].strip()
    else:
        obj = obj.strip("「」『』“”\"' ")
    # 排除「把手/把关」等词组误当处置介词
    if not obj or obj.startswith(("手", "关")) and len(obj) <= 3:
        return ""
    return obj


_SPEAKER_LINE_RE = re.compile(r"\b[A-Z][A-Za-z0-9']{1,20}\s*:\s*")
_THIRD_PERSON_SUBJ_RE = re.compile(r"^\s*(?:他|她|他们|她们|我朋友|我同事|我老板|我对象|我老公|我老婆|我儿子|我女儿|朋友|同事)\b|^\s*(?:he|she|they|my friend|my colleague)\b", re.IGNORECASE)


def _is_quoted_or_third_person_statement(clause: str) -> bool:
    """判断 durable 词（always/每次/默认）所在分句是否是在陈述他人习惯或引述对话，而非向当前 AI 下指令。"""
    c = str(clause or "")
    if "帮我" in c or "给我" in c or "help me" in c.lower() or "for me" in c.lower():
        return False
    return bool(_SPEAKER_LINE_RE.search(c) or _THIRD_PERSON_SUBJ_RE.search(c))


def classify_turn(text: str) -> TurnIntent:
    raw = str(text or "")
    # 等长空格替换引号段：既不把引号里的"记住"当成授权，又保证 main 与 raw 索引严格 1:1 对齐
    main = _QUOTED.sub(lambda m: " " * len(m.group(0)), raw)
    reasons: list[str] = []
    negated = bool(_NEGATION.search(main))
    if negated:
        reasons.append("否定指令")

    explicit = False
    scopes: list[str] = []
    has_generic_shell = False
    for m in _EXPLICIT.finditer(main):
        clause_start = max((x.end() for x in _CLAUSE_END.finditer(main, 0, m.start())), default=0)
        before = main[clause_start:m.start()]
        after = main[m.end():m.end() + 3]
        if _EXPLICIT_NOT_REQUEST_AFTER.match(after):
            continue                                 # 记住了吗 / 记住的…：提问或回顾
        if _REPORTED.search(before):
            reasons.append("转述他人的'记住'")
            continue
        if _SELF_REMEMBERED_BEFORE.search(before) and not _ASKED_ME_BEFORE.search(before):
            continue                                 # 我记住了：用户自己的状态（"帮我记住"不算）
        prefix = main[max(0, m.start() - 3):m.start()]
        if re.search(r"(?:别|不要|不用)$", prefix) and not m.group(0).startswith(("别忘", "不要忘")):
            continue                                 # 别记住：交给否定
        explicit = True
        scope = _scope_of(main, m.start(), m.end())
        if scope:
            scopes.append(scope)
            if _is_generic_scope_shell(scope):
                has_generic_shell = True
        # 把字句宾语补救：原 scope 是空/泛化壳/叮嘱尾句时，补上「把/将 X」里的真实宾语 X（从 raw 取保留引号正文）
        raw_s_start, _ = _sentence_bounds(raw, m.start())
        ba_obj = _ba_object_from_prefix(raw[raw_s_start:m.start()])
        if ba_obj:
            tail_raw = raw[m.end():_sentence_bounds(raw, m.start())[1]].strip()
            scope_bad = (not scope) or _is_generic_scope_shell(scope) or bool(_TRAILING_NON_OBJ_RE.match(tail_raw))
            if scope_bad:
                scopes.append(ba_obj)
                # 若宾语本身不是指代壳，说明用户已点名具体宾语，不因壳触发全文泛化扩展
                if not _is_generic_scope_shell(ba_obj) and scope and _is_generic_scope_shell(scope):
                    has_generic_shell = False
    durable = None
    for _dm in _DURABLE.finditer(main):
        _ds, _de = _sentence_bounds(main, _dm.start())
        if _is_quoted_or_third_person_statement(main[_ds:_de]):
            reasons.append("引述/第三人称习惯陈述不作指令收窄")
            continue
        durable = _dm
        break
    if durable and not negated:
        explicit = True
        d_start, d_end = _sentence_bounds(main, durable.start())
        scopes.append(main[d_start:d_end].strip())
        reasons.append("明确的长期范围")
    elif explicit:
        reasons.append("明确要求记住")
    if _QUOTED.search(raw) and _EXPLICIT.search(raw) and not explicit:
        reasons.append("'记住'只出现在引号里")

    temporal = bool(_TEMPORAL.search(main))
    temporary = (not explicit) and (
        (temporal and bool(_PLAN_INTENT.search(main))) or bool(_PLAN_STRONG.search(main))
    )
    if temporary:
        reasons.append("临时安排")
    # 按分句看：一句话里可以既有稳定自述又有临时安排（"我住在杭州，这周末想去西湖"），
    # 只有不带时间词的那个分句算稳定自述，写入内容必须落在它上面。
    clauses = tuple(c.strip() for c in _CLAUSE_END.split(main) if c and c.strip())
    stable = tuple(c for c in clauses if _SELF_STABLE.search(c) and not _TEMPORAL.search(c))
    if stable:
        reasons.append("稳定自述")
    plan = tuple(
        c for c in clauses
        if not _PAST.search(c) and (
            _FUTURE_TIME.search(c) or _PLAN_STRONG.search(c)
            or (_TEMPORAL.search(c) and _PLAN_INTENT.search(c)))
    )
    if plan and not temporary:
        reasons.append("含临时待办分句")
    past = tuple(c for c in clauses if _PAST.search(c) and c not in plan)
    # 泛化指代壳（「请把这些长期事实都记住」「remember these facts for later」）：
    # 把本轮非临时待办、非未来时间、非否定的原话分句（含引号正文）收进扩展授权池；临时计划严格排除。
    scope_pool: tuple[str, ...] = ()
    if explicit and has_generic_shell:
        raw_clauses = tuple(c.strip() for c in re.split(r"[。！!？?；;\n]|\.(?=\s|$)", raw) if c and c.strip())
        pool: list[str] = []
        for rc in raw_clauses:
            for sub in _CLAUSE_END.split(rc):
                sub = sub.strip()
                if not sub or len(sub) < 4:
                    continue
                if _is_generic_scope_shell(sub) or _NEGATION.search(sub) or _EXPLICIT.search(sub):
                    continue
                if sub in plan or (not _PAST.search(sub) and _FUTURE_TIME.search(sub)):
                    continue
                pool.append(sub)
        scope_pool = tuple(dict.fromkeys(pool))
        if scope_pool:
            reasons.append("泛化指代扩展授权池")
    return TurnIntent(text=raw, explicit=explicit, negated=negated, temporary=temporary,
                      self_stable=bool(stable), stable_clauses=stable,
                      explicit_scopes=tuple(dict.fromkeys(scopes)), plan_clauses=plan,
                      past_clauses=past, clauses=clauses, scope_pool_clauses=scope_pool, reasons=tuple(reasons))


def _lang_mismatch(value: str, reference: str) -> bool:
    return bool(_CJK.search(value or "")) != bool(_CJK.search(reference or ""))


@dataclass
class GateRecord:
    tool: str
    allowed: bool
    reason: str


_EXTERNAL_WRITE_TOKENS = (
    "set", "update", "save", "write", "create", "add", "append",
    "put", "store", "patch", "upsert", "insert", "edit", "modify", "config",
)
_EXTERNAL_READONLY_TOKENS = frozenset({
    "list", "get", "read", "query", "search", "find", "show", "fetch",
    "describe", "status", "view", "count",
})


def external_write_tool_names(names: Any) -> tuple[str, ...]:
    """从外部（宿主/MCP/插件）工具名中筛出写入类专用工具名，排除纯只读查询工具。"""
    out: list[str] = []
    seen: set[str] = set()
    for item in sorted({str(n or "").strip() for n in (names or ()) if str(n or "").strip()}):
        key = item.lower()
        if key in seen:
            continue
        parts = [p for p in re.split(r"[_\-]+", key) if p]
        if not parts:
            continue
        if parts[0] in _EXTERNAL_READONLY_TOKENS or parts[-1] in _EXTERNAL_READONLY_TOKENS:
            continue
        if any(any(tok in seg for tok in _EXTERNAL_WRITE_TOKENS) for seg in parts):
            seen.add(key)
            out.append(item)
    return tuple(out)


@dataclass
class MemoryWriteGate:
    """长期记忆写入门控：每轮 ``begin_turn``，按本轮原话放行或拦截。

    没有开始过对话轮（例如测试或宿主直接调执行器）时不表态，保持旧行为。
    """

    intent: TurnIntent | None = None
    records: list[GateRecord] = field(default_factory=list)
    #: 无人值守（定时 / 业务任务）运行期：长期记忆写入一律拒绝，防网页注入污染记忆
    unattended: bool = False
    #: 当前环境里的专用外部写入工具名（如业务 KV/配置/表单写入工具）：供拒绝文案给模型可执行自救路径
    external_write_tools: tuple[str, ...] = ()

    def begin_turn(self, text: str) -> TurnIntent:
        self.intent = classify_turn(text)
        self.records = []
        return self.intent

    def end_turn(self) -> None:
        """本轮结束：之后的写入不再沿用这一轮的判断（记录保留，供事后查看）。"""
        self.intent = None

    def blocked_tools(self) -> list[str]:
        return [r.tool for r in self.records if not r.allowed]

    # --- 判定 ---
    def decide(self, tool: str, arguments: dict[str, Any]) -> tuple[bool, str]:
        intent = self.intent
        if self.unattended and tool in ("remember_fact", "remember_event"):
            why = "无人值守任务不能直接写入长期记忆，需等用户确认"
            self.records.append(GateRecord(tool=tool, allowed=False, reason=why))
            return False, why
        if intent is None:
            return True, "未在对话轮内，门控不表态"
        args = arguments or {}
        if tool == "remember_fact":
            value = str(args.get("value", ""))
            ok, why = self._decide_fact(intent, value)
        elif tool == "remember_event":
            text = " ".join([str(args.get("what", "")), str(args.get("tag", "")),
                             " ".join(str(t) for t in (args.get("topics") or []))])
            ok, why = self._decide_event(intent, text, str(args.get("what", "")))
        else:
            ok, why = True, "非长期记忆工具"
        self.records.append(GateRecord(tool=tool, allowed=ok, reason=why))
        return ok, why

    def _explicit_match(self, intent: TurnIntent, value: str) -> tuple[bool, str]:
        """授权只覆盖"记住"指向的那句话（2026-12-09 复审：不能拿整轮文本比）。"""
        scope = " ".join(intent.explicit_scopes)
        if not scope:
            return False, "找不到用户要求记住的具体内容"
        score = grounding(value, scope)
        if score >= GROUNDED_RATIO:
            return True, "用户本轮明确要求长期记住"
        if _lang_mismatch(value, scope):
            return False, ("要写的内容和用户原话不是同一种语言，无法核对是不是用户要求记住的那句话；"
                           "请用用户原话的说法写入")
        return False, f"要写的内容不是用户本轮要求记住的那句话（重合度 {score:.0%}）"

    def _decide_fact(self, intent: TurnIntent, value: str) -> tuple[bool, str]:
        if intent.negated:
            return False, "用户本轮明确说不要记 / 只用于这次"
        explicit_miss = ""
        if intent.explicit:
            ok, why = self._explicit_match(intent, value)
            if ok:
                return True, why
            explicit_miss = why
        if intent.stable_clauses and grounding(value, " ".join(intent.stable_clauses)) >= GROUNDED_RATIO:
            return True, "用户本轮的稳定自述"
        if intent.plan_clauses and grounding(value, " ".join(intent.plan_clauses)) >= GROUNDED_RATIO:
            return False, "这是本轮的临时安排，用户没有要求长期记住"
        # 泛化指代壳扩展池：仅匹配非临时计划分句，且 value 不能落在某个临时待办分句上
        if intent.scope_pool_clauses:
            pool_txt = " ".join(intent.scope_pool_clauses)
            if grounding(value, pool_txt) >= GROUNDED_RATIO and not any(
                grounding(value, pc) >= GROUNDED_RATIO and not _PAST.search(pc)
                for pc in intent.plan_clauses
            ):
                return True, "用户要求记住的上述/这些内容中的原话事实"
        if explicit_miss:
            return False, explicit_miss
        if intent.temporary:
            return False, "这是本轮的临时安排，用户没有要求长期记住"
        return False, "用户本轮没有明确要求长期记住，暂不跨会话写入"

    def _decide_event(self, intent: TurnIntent, text: str, what: str) -> tuple[bool, str]:
        if intent.negated:
            return False, "用户本轮明确说不要记 / 只用于这次"
        if _PREFERENCE_LIKE.search(text) and (intent.explicit or intent.stable_clauses):
            # 把用户本人偏好伪装成事件写进时间线是 remember_fact 的同条绕路，按事实的规则判；
            # 非 explicit 且无本人稳定自述时（如转述他人喜好或抽取的 preference 标签事件），
            # 继续走下方临时/未来/否定与普通事件校验，不再一概误杀为「用户本人未要求」。
            return self._decide_fact(intent, what)
        if intent.explicit_scopes and grounding(what, " ".join(intent.explicit_scopes)) >= GROUNDED_RATIO:
            return True, "用户本轮明确要求记录这件事"
        # 2026-12-09 二次复审：改述能绕开"和计划分句的重合度"（"这个周六去超市"→"星期六采购日用品"），
        # 所以不再只靠黑名单。先看事件自身：带未来时间、没有已发生标记 → 临时待办。
        if _FUTURE_TIME.search(what) and not _PAST.search(what):
            return False, "这是一件还没发生的临时待办，用户没有要求记录"
        if intent.plan_clauses and grounding(what, " ".join(intent.plan_clauses)) >= GROUNDED_RATIO:
            return False, "这是本轮的临时待办 / 计划，用户没有要求记录"
        # 白名单：本轮有明确"记住"、临时安排或待办分句时，事件必须落在允许的内容上——
        # 已经发生的事、稳定自述；没有"记住"时再加上不属于待办的普通分句。落不上就拒绝。
        if intent.explicit or intent.temporary or intent.plan_clauses:
            allowed = [*intent.past_clauses, *intent.stable_clauses]
            if intent.scope_pool_clauses:
                allowed = [*allowed, *intent.scope_pool_clauses]
            if not intent.explicit and not intent.temporary:
                allowed += [c for c in intent.clauses
                            if c not in intent.plan_clauses and c not in allowed]
            if allowed and grounding(what, " ".join(allowed)) >= GROUNDED_RATIO:
                return True, "本轮提到的已经发生的事 / 稳定情况"
            if intent.explicit:
                return False, "用户本轮只要求记住指定的内容，这件事不在其中"
            return False, "这是本轮的临时安排，用户没有要求记录"
        return True, "普通事件记录"

    def authorized_transcript(self, text: str, source: str, *, record: bool = True) -> str | None:
        """规则兜底 / 数字补充（不经过工具）写入前取"允许写的那部分原话"；None = 不写。

        - 否定 → 不写；
        - 有明确"记住" → 只给它指向的那句话，再加稳定自述分句；
        - 临时安排的一轮 → 只给稳定自述和已经发生的事；
        - 其他 → 去掉临时待办分句后的原话（没有待办分句时原样返回）。
        """
        if self.unattended:
            if record:
                self.records.append(GateRecord(tool=source, allowed=False, reason="无人值守不写长期记忆"))
            return None
        intent = classify_turn(text) if self.intent is None else self.intent
        if intent.negated:
            parts: list[str] = []
        elif intent.explicit:
            scope = " ".join(intent.explicit_scopes)
            parts = [*intent.explicit_scopes,
                     *(c for c in intent.stable_clauses if grounding(c, scope) < GROUNDED_RATIO)]
        elif intent.temporary:
            parts = [*intent.stable_clauses, *intent.past_clauses]
        elif not intent.plan_clauses:
            parts = [text]
        else:
            parts = [c for c in intent.clauses if c not in intent.plan_clauses]
        authorized = "，".join(dict.fromkeys(p for p in parts if p)) or None
        if record:
            self.records.append(GateRecord(
                tool=source, allowed=authorized is not None,
                reason=("" if authorized is not None
                        else ("否定指令" if intent.negated else "临时安排")),
            ))
        return authorized

    def episodic_transcript(self, text: str) -> str | None:
        """原话情景索引层的门控口径：保留完整对话原话（含计划安排，带时间戳可考），
        只尊重明确的「别记/忘掉」否定指令与无人值守禁写——不像长期事实写入那样丢弃临时计划分句，
        否则用户事后问「我上次说要去哪出差」时原话层反而缺失。
        """
        if self.unattended:
            return None
        intent = classify_turn(text) if self.intent is None else self.intent
        if intent.negated:
            return None
        clean = str(text or "").strip()
        return clean or None

    def allow_transcript_write(self, text: str, source: str) -> bool:
        return self.authorized_transcript(text, source) is not None

    def gate_for(self, tool: str):
        """给 ToolGovernance.gate 用的函数：(arguments, subject) -> GateDecision。"""
        from yai_core.governance import GateDecision

        def _gate(arguments: dict[str, Any], subject: Any) -> GateDecision:
            ok, why = self.decide(tool, arguments)
            if ok:
                return GateDecision()
            msg = f"未写入长期记忆：{why}。这条内容尚未写入长期记忆；不要告诉用户已经记住。"
            if self.external_write_tools:
                names = "、".join(self.external_write_tools[:3])
                msg += (
                    f"当前环境提供专用存储/配置写入工具（如 {names}）：若该内容属于当前业务或应用的"
                    "配置项、字段或记录（包含新增字段/条目），请改用对应专用工具写入并确认返回成功，"
                    "不要用本工具代替。"
                )
            if self.intent is not None and self.intent.explicit and not self.intent.negated:
                # 用户本轮明明已说了「记住/记一下」，被拒多因模型把原话换算格式或概括改写导致重合度不足；
                # 必须点破这一点教模型原话重发，而不是让它误以为用户没说清楚（否则容易转去幻觉汇报）。
                msg += (
                    "用户本轮已明确要求记住该内容：若该内容不属于上述专用业务存储而确需写入个人长期记忆，"
                    "请保留用户原话中的关键名词和数值、用原话短语作为 value 重新调用本工具"
                    "（不要自行换算成纯数字格式或概括改写）。"
                )
            elif not self.external_write_tools:
                msg += f"如果用户希望以后都按这个来，请他明确说\u201c记住……\u201d。"
            return GateDecision(reject=msg)

        return _gate
