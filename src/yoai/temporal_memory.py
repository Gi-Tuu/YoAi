"""YoAi 时间记忆层（覆盖层）— 事实带"发生时间"，支持时间范围与主题聚合。

背景：LongMemEval 全量基线暴露 temporal-reasoning 37.6% / multi-session 36.8%。
根因之一：原 PersonalContext 只有 KV + datetime.now() 记录时间，
- 没有"事实发生时间"（event_time），无法回答"三周前做了什么"
- 没有按主题聚合，无法把散落多会话的信息（3姐妹+1兄弟）汇总成 4

本模块是**YoAi 内的覆盖层**，不修改原 Core 项目，也不替换 PersonalContext：
- 独立 JSON 文件，原子写 + 损坏隔离（沿用既有约定）
- event_time（事件发生）与 recorded_at（记录时刻）分离
- 提供时间范围检索、主题聚合、时间线三种查询

不假设调用方给时间：event_time 缺省时用 recorded_at，向后兼容。
"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from yoai.shared_state import SharedJsonFile, file_signature, synced


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


_STOPWORDS = frozenset({
    "the", "and", "was", "were", "did", "do", "does", "she", "her", "he", "him", "his",
    "they", "their", "what", "when", "where", "who", "why", "how", "many", "much", "for",
    "with", "that", "this", "from", "have", "has", "had", "you", "your", "about", "tell",
    "between", "mention", "mentioned", "user", "said", "say", "talk", "talked",
})

_U_STOP = frozenset({
    "the", "a", "an", "is", "are", "was", "were", "do", "does", "did", "you", "your",
    "i", "me", "my", "we", "our", "what", "which", "who", "when", "where", "how",
    "many", "much", "can", "could", "please", "tell", "about", "it", "this", "that",
    "to", "of", "for", "in", "on", "at", "and", "or", "with", "from", "by", "as",
    "be", "been", "have", "has", "had", "s", "t", "he", "she", "they", "them", "his", "her",
})


def _split_utterance_text(text: str, *, max_chars: int = 850, overlap: int = 110) -> list[str]:
    """把一轮长发言切成重叠片段：优先在换行/句号边界落刀，避免切断实体与数字。"""
    import re
    t = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(t) <= max_chars:
        return [t] if t else []
    out: list[str] = []
    start = 0
    n = len(t)
    while start < n:
        end = min(n, start + max_chars)
        if end < n:
            window = t[max(start + max_chars // 2, end - 220): end + 1]
            cuts = [m.end() for m in re.finditer(r"[.!?]\s+", window)]
            cut_pos = (max(start + max_chars // 2, end - 220) + cuts[-1]) if cuts else -1
            if cut_pos <= start:
                cut_pos = end
            end = min(n, cut_pos)
        piece = t[start:end].strip()
        if piece:
            out.append(piece)
        if end >= n:
            break
        start = max(start + 1, end - overlap)
    return out


def _ends_cvc(s: str) -> bool:
    """轻量 CVC（辅音-单短元音-辅音，末字母非 w/x/y）判定，供 Porter Step 1b 词形还原。"""
    vowels = "aeiou"
    if len(s) < 3 or s[-1] in ("w", "x", "y") or s[-1] in vowels:
        return False
    if s[-2] not in vowels:
        return False
    return s[-3] not in vowels


def _stem_en(w: str) -> str:
    """轻量零依赖英文词形归一（对齐 Porter Step 1b 互斥分支，处理 painted/paint、hiking/hike、running/run）。"""
    w = w.lower()
    if len(w) > 6 and w.endswith("ies"):
        return w[:-3] + "y"
    base = None
    if len(w) > 5 and w.endswith("ing"):
        base = w[:-3]
    elif len(w) > 4 and w.endswith("ed"):
        base = w[:-2]
    if base is not None:
        if base.endswith(("at", "bl", "iz")):
            return base + "e"
        if len(base) > 2 and base[-1] == base[-2] and base[-1] not in ("l", "s", "z"):
            return base[:-1]
        if _ends_cvc(base):
            return base + "e"
        return base
    if len(w) > 4 and w.endswith("es") and not w.endswith(("ses", "ies")):
        return w[:-2]
    if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
        return w[:-1]
    return w


def _query_terms(text: str) -> list[str]:
    """从多词查询里抽取有效词项（英文词干 + 中文相邻二字词），供重叠召回使用。"""
    import re
    t = str(text or "").lower()
    terms: list[str] = []
    for w in re.findall(r"[a-z][a-z0-9\-]{2,}", t):
        if w not in _STOPWORDS:
            terms.append(_stem_en(w))
    for run in re.findall(r"[一-鿿]+", t):
        if len(run) == 1:
            terms.append(run)
        else:
            for i in range(len(run) - 1):
                terms.append(run[i:i + 2])
    # 保序去重，避免重复词放大权重
    return list(dict.fromkeys(terms))


def _text_tokens(text: str, *, drop_stopwords: bool = False) -> list[str]:
    """抽取小写英文词元（含数字）与中文二字词，用于 BM25 词频统计。"""
    import re
    t = str(text or "").lower()
    out: list[str] = []
    for w in re.findall(r"[a-z0-9][a-z0-9\-]*", t):
        if drop_stopwords and w in _STOPWORDS:
            continue
        out.append(w)
    for run in re.findall(r"[一-鿿]+", t):
        if len(run) == 1:
            out.append(run)
        else:
            for i in range(len(run) - 1):
                out.append(run[i:i + 2])
    return out


def re_match_name(name: str, text: str) -> bool:
    """按整词匹配人名（大小写已在外层小写化）。"""
    import re
    return re.search(rf"\b{re.escape(name)}\b", text) is not None


def _match_keys(token: str) -> list[str]:
    """一个词元的匹配键集合：原词 + 词干（保证 hike 与 hiking、paint 与 painted 都能命中同一索引）。"""
    s = _stem_en(token)
    return [s] if s == token else [token, s]


def _field_counters(text: str, *, drop_stopwords: bool = False) -> dict[str, int]:
    from collections import Counter
    c: dict[str, int] = {}
    for tok in _text_tokens(text, drop_stopwords=drop_stopwords):
        for k in _match_keys(tok):
            c[k] = c.get(k, 0) + 1
    return c


def _event_term_set(e: dict[str, Any]) -> set[str]:
    t = (str(e.get("what", "")) + " " + " ".join(str(x) for x in (e.get("topics") or []))).lower()
    return set(_field_counters(t, drop_stopwords=False).keys())


def _split_clauses(text: str) -> list[str]:
    """把一段英文/中文文本切成独立分句（按句末标点与换行），保留非空分句。"""
    import re
    parts = re.split(r"(?<=[.!?])\s+|\n+", str(text or ""))
    return [p.strip() for p in parts if p and p.strip()]


def link_evidence_to_events(
    events: list[dict[str, Any]],
    turns: list[dict[str, Any]],
    *,
    session_date: str = "",
    max_chars: int = 1080,
) -> list[dict[str, Any]]:
    """确定性（0 模型 token）把每条事件关联回原文对话中最相关的 1~2 轮原句。

    背景：模型写 remember_event 时会对原句做压缩改写（如漏掉书名、颜色、修饰词或把时间词换成概述），
    仅保存 what 会让下游问答丢失 exact words。原文本就在写入侧上下文里，程序端直接按词重叠检索原句挂到
    事件的 ``evidence`` 字段（带 session_date 与说话人名），无需模型多输出 quote 参数、不增加写入 token。
    返回新列表（原地修改传入的 ev dict 副本，不修改未传入对象以外的外部状态由调用方决定——此处原地填充 events 项并返回）。
    """
    import math
    if not events or not turns:
        return events

    turn_texts: list[str] = []
    turn_c: list[dict[str, int]] = []
    df: dict[str, int] = {}
    for d in turns:
        sp = str(d.get("speaker", "")).strip()
        txt = str(d.get("text", "")).strip()
        if d.get("blip_caption"):
            txt += f" (shared {d['blip_caption']})"
        full = f"{sp}: {txt}" if sp else txt
        turn_texts.append(full)
        c = _field_counters(full, drop_stopwords=True)
        turn_c.append(c)
        for k in c:
            df[k] = df.get(k, 0) + 1

    n_turns = max(1, len(turns))
    idf = {k: math.log(1.0 + (n_turns - v + 0.5) / (v + 0.5)) for k, v in df.items()}
    prefix = f"[{session_date}] " if session_date else ""

    for ev in events:
        if str(ev.get("evidence") or "").strip():
            continue  # 已显式带证据的不覆盖
        q_c = _field_counters(str(ev.get("what", "")), drop_stopwords=True)
        for t in (ev.get("topics") or []):
            for tk, tv in _field_counters(str(t), drop_stopwords=True).items():
                q_c[tk] = q_c.get(tk, 0) + int(round(tv * 1.5)) or 1
        if not q_c:
            continue
        scored: list[tuple[float, int]] = []
        for ti, tc in enumerate(turn_c):
            s = 0.0
            for k in q_c:
                tf = tc.get(k, 0)
                if tf:
                    w = idf.get(k, 1.0)
                    if any(ch.isdigit() for ch in k) or len(k) >= 6:
                        w *= 1.3
                    s += w * min(tf, 2.5)
            if s > 0:
                scored.append((s, ti))
        if not scored:
            continue
        scored.sort(key=lambda x: (-x[0], x[1]))
        best_i = scored[0][1]
        # 连续对话窗口（前后各 2 轮）：因果、理由与补充细节常在相邻短消息里，保留完整场景
        win = list(range(max(0, best_i - 2), min(n_turns, best_i + 3)))

        def _assemble(indices: list[int]) -> str:
            return prefix + "\n".join(turn_texts[j] for j in sorted(indices))

        full_ev = _assemble(win)
        # 超预算时优先剔除离最佳轮最远的整条消息，绝不把一句话拦腰切碎
        while len(full_ev) > max_chars and len(win) > 1:
            far = max(win, key=lambda j: (abs(j - best_i), j > best_i))
            win.remove(far)
            full_ev = _assemble(win)
        if len(full_ev) > max_chars:
            full_ev = full_ev[: max_chars - len(prefix)]
        ev["evidence"] = full_ev
    return events


class TemporalMemory(SharedJsonFile):
    """带事件发生时间的个人事件记忆，支持时间范围与主题聚合。"""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._events: list[dict[str, Any]] = []
        # 原话片段层（双层记忆底层）：与摘要事件并存，独立 sidecar 文件 + 独立签名缓存。
        # 解决「摘要模型漏写某句细节时，该轮原话连 evidence 都没机会进库」的架构漏洞。
        self._u_path = self.path.with_name(f"{self.path.stem}.utterances.json")
        self._utterances: list[dict[str, str]] = []
        self._u_sig: tuple[int, int] | None = None
        self._u_built = False
        self._u_docs_terms: list[dict[str, int]] = []
        self._u_df: dict[str, int] = {}
        self._u_dl: list[int] = []
        self._u_avgdl = 1.0
        self._u_ngrams: list[set[str]] = []
        # 写入可观测（阶段A）：只计条数/来源，不记内容、不落盘。
        # 生产侧此前无指标，"模型记0条"会悄悄发生；这里提供基线数据。
        self.write_stats: dict[str, Any] = self._empty_write_stats()
        self._init_shared()   # 多会话共享同一文件：读写前自动同步（见 shared_state.py）
        self._load_utters()

    def _reset_state(self) -> None:
        self._events = []     # 只清文件数据；write_stats 是本实例的计数，不随文件重载

    @staticmethod
    def _empty_write_stats() -> dict[str, Any]:
        return {"calls": 0, "events": 0, "model": 0, "fallback": 0, "supplement": 0}

    def reset_write_stats(self) -> None:
        """每轮对话开始时清零，使 last_write_stats 反映本轮。"""
        self.write_stats = self._empty_write_stats()

    def last_write_stats(self) -> dict[str, Any]:
        """本轮写入快照：总调用/写入条数 + 按来源(model/fallback/supplement)分。

        只读返回副本，调用方改动不影响内部计数。
        """
        return dict(self.write_stats)

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                self._events = raw
        except (json.JSONDecodeError, OSError):
            backup = self.path.with_suffix(self.path.suffix + ".corrupt")
            try:
                self.path.replace(backup)
            except OSError:
                pass
            self._events = []

    def _save(self) -> None:
        fd, tmp = tempfile.mkstemp(
            dir=str(self.path.parent), prefix=".yoai-tmem-", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(self._events, fh, ensure_ascii=False, indent=2)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
        self._mark_saved()

    # ---------- 原话片段索引层（0 模型 token 的确定性检索底座） ----------

    def _sync_utters_locked(self) -> None:
        sig = file_signature(self._u_path)
        if sig != self._u_sig:
            self._load_utters()

    def _load_utters(self) -> None:
        self._u_built = False
        self._u_docs_terms, self._u_df, self._u_dl, self._u_ngrams = [], [], {}, []
        raw: Any = None
        try:
            if self._u_path.exists():
                raw = json.loads(self._u_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            raw = None
        self._utterances = [
            {"d": str(r.get("d", "")), "r": str(r.get("r", "user")), "x": str(r.get("x", ""))}
            for r in (raw if isinstance(raw, list) else [])
            if isinstance(r, dict) and str(r.get("x", "")).strip()
        ]
        self._u_sig = file_signature(self._u_path)

    def _save_utters_locked(self) -> None:
        fd, tmp = tempfile.mkstemp(
            dir=str(self._u_path.parent), prefix=".yoai-uttr-", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(self._utterances, fh, ensure_ascii=False, separators=(",", ":"))
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self._u_path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
        self._u_sig = file_signature(self._u_path)
        self._u_built = False

    def _build_utters_index_locked(self) -> None:
        if self._u_built:
            return
        docs_terms: list[dict[str, int]] = []
        df: dict[str, int] = {}
        dls: list[int] = []
        ngrams: list[set[str]] = []
        for u in self._utterances:
            toks = [t for t in _text_tokens(u["x"].lower()) if len(t) >= 2 or t.isdigit()]
            tf: dict[str, int] = {}
            for t in toks:
                for k in (_match_keys(t) or (t,)):
                    tf[k] = tf.get(k, 0) + 1
            for k in tf:
                df[k] = df.get(k, 0) + 1
            docs_terms.append(tf)
            dls.append(max(1, len(toks)))
            bg: set[str] = set()
            for a, b in zip(toks, toks[1:]):
                if a not in _U_STOP and b not in _U_STOP:
                    bg.add(f"{a} {b}")
            ngrams.append(bg)
        self._u_docs_terms, self._u_df, self._u_dl = docs_terms, df, dls
        self._u_avgdl = (sum(dls) / len(dls)) if dls else 1.0
        self._u_ngrams = ngrams
        self._u_built = True

    def remember_utterances(
        self, turns: list[dict[str, Any]], *, session_date: str = "", max_turn_chars: int = 850
    ) -> int:
        """把原始对话轮写入原话片段索引（确定性分片、去重，0 模型 token）。

        长发言按段落/句号边界切成 ~max_turn_chars 重叠片段，避免长推荐列表后半段被截掉。
        调用方负责先过 MemoryWriteGate（生产链路在 agent._transcript_supplements 内已过滤）。
        """
        import re
        day_default_m = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", str(session_date or ""))
        day_default = (
            f"{day_default_m.group(1)}-{int(day_default_m.group(2)):02d}-{int(day_default_m.group(3)):02d}"
            if day_default_m else str(session_date or "")[:10]
        )
        added = 0
        with self._sync_lock:
            self._sync_utters_locked()
            existing = {(u["d"], u["x"]) for u in self._utterances}
            for turn in turns or []:
                if not isinstance(turn, dict):
                    continue
                raw_role = str(turn.get("role") or turn.get("speaker") or "").strip().lower()
                role = "assistant" if "assistant" in raw_role else ("user" if "user" in raw_role else "")
                if not role:
                    continue
                txt = str(turn.get("content") or turn.get("text") or "").strip()
                if len(txt) < 4:
                    continue
                day = day_default
                raw_d = str(turn.get("date") or turn.get("event_time") or "").strip()
                m_d = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", raw_d) or re.search(
                    r"(\d{4})-(\d{1,2})-(\d{1,2})", str(turn.get("speaker") or "")
                )
                if m_d:
                    day = f"{m_d.group(1)}-{int(m_d.group(2)):02d}-{int(m_d.group(3)):02d}"
                for piece in _split_utterance_text(txt, max_chars=max_turn_chars):
                    key = (day, piece)
                    if key in existing:
                        continue
                    self._utterances.append({"d": day, "r": role, "x": piece})
                    existing.add(key)
                    added += 1
            if added:
                if len(self._utterances) > 60000:  # 极端长期累计上限：保最近 6 万片
                    self._utterances = self._utterances[-60000:]
                self._save_utters_locked()
        return added

    def search_utterances(self, query: str, *, limit: int = 8) -> list[dict[str, str]]:
        """在原话片段层做 BM25 + 相邻短语加成检索，按分数降序返回原文片段。"""
        import math
        raw_q = _text_tokens(str(query or "").lower())
        q_terms: list[str] = []
        seen_q: set[str] = set()
        for t in raw_q:
            if t in _U_STOP or (len(t) < 2 and not t.isdigit()):
                continue
            for k in (_match_keys(t) or (t,)):
                if k not in _U_STOP and k not in seen_q:
                    seen_q.add(k)
                    q_terms.append(k)
        if not q_terms:
            return []
        q_clean = [t for t in raw_q if t not in _U_STOP and len(t) >= 2]
        q_bigrams = {f"{a} {b}" for a, b in zip(q_clean, q_clean[1:])}

        with self._sync_lock:
            self._sync_utters_locked()
            if not self._utterances:
                return []
            self._build_utters_index_locked()
            n_docs = len(self._u_docs_terms)
            k1, b = 1.4, 0.75
            need_cov = min(3, len(q_terms))
            scored: list[tuple[float, int]] = []
            for i, tf in enumerate(self._u_docs_terms):
                distinct_hit = 0
                s = 0.0
                for t in q_terms:
                    f = tf.get(t, 0)
                    if not f:
                        continue
                    distinct_hit += 1
                    idf = math.log(1.0 + (n_docs - self._u_df.get(t, 0) + 0.5) / (self._u_df.get(t, 0) + 0.5))
                    s += idf * (f * (k1 + 1.0)) / (f + k1 * (1.0 - b + b * self._u_dl[i] / self._u_avgdl))
                if s <= 0 or distinct_hit == 0:
                    continue
                # 多词查询覆盖率因子：只蹭到 1 个泛词的文档不应压过命中 2~3 个主题词的文档
                cov = 0.45 + 0.55 * min(1.0, distinct_hit / need_cov)
                phrase_bonus = 1.6 * sum(1 for bg in q_bigrams if bg in self._u_ngrams[i])
                scored.append((s * cov + phrase_bonus, i))
            scored.sort(key=lambda x: -x[0])
            return [
                {
                    "date": str(self._utterances[i]["d"]),
                    "speaker": str(self._utterances[i]["r"]),
                    "text": str(self._utterances[i]["x"]),
                }
                for _sc, i in scored[: max(1, int(limit or 8))]
            ]

    @synced
    def remember_event(
        self,
        what: str,
        *,
        event_time: str = "",
        tag: str = "",
        topics: list[str] | None = None,
        speaker: str = "user",
        evidence: str = "",
        _source: str = "model",
    ) -> str:
        """记一件事。event_time 是事件发生时间（ISO 8601），缺省用当前时间。

        topics 是细粒度主题标签（如 ["jewelry", "acquisition"]）——粗 tag 只按题型分，
        无法把散落多会话的同类事件聚起来（LongMemEval multi-session 36.8% 的根因）。
        speaker 区分"用户说的"与"助手说的"——LongMemEval assistant 类题问的是
        "你之前提到的资源/结论"，答案在助手话里；旧版只记用户话导致该类暴跌。
        evidence 可选存原文依据片段，供检索时回读 exact words，缺省为空不影响旧数据。
        """
        recorded = _now()
        item: dict[str, Any] = {
            "what": str(what),
            "event_time": str(event_time) if event_time else recorded,
            "recorded_at": recorded,
            "tag": str(tag),
            "topics": [str(t) for t in (topics or [])],
            "speaker": str(speaker) if speaker in ("user", "assistant") else "user",
        }
        if str(evidence or "").strip():
            item["evidence"] = str(evidence).strip()
        self._events.append(item)
        self._save()
        # 旁路计数：不记内容、不影响写入行为
        self.write_stats["calls"] += 1
        self.write_stats["events"] += 1
        bucket = _source if _source in ("model", "fallback", "supplement") else "model"
        self.write_stats[bucket] += 1
        return f"已记住事件：{what}"

    @synced
    def events_between(self, start: str, end: str) -> list[dict[str, Any]]:
        """查 [start, end] 区间内发生的事件（按 event_time 过滤，字典序可比 ISO 8601）。"""
        lo, hi = str(start), str(end)
        out = [e for e in self._events if lo <= e["event_time"] <= hi]
        return sorted(out, key=lambda e: e["event_time"])

    @synced
    def facts_by_tag(self, tag: str) -> list[dict[str, Any]]:
        """按主题聚合某类事实（跨会话汇总用）。"""
        return [e for e in self._events if e["tag"] == tag]

    @synced
    def forget(self, what: str, *, tag: str = "") -> int:
        """删除匹配的事件/事实，返回删除条数（0=没有匹配）。

        what **精确匹配** what 字段（模型应先 list_facts / facts_by_tag 拿到
        准确原文再删，避免误删）。tag 可选进一步收窄；删除不可恢复。
        """
        needle = str(what).strip()
        if not needle:
            return 0
        matched = [
            e for e in self._events
            if e.get("what") == needle and (not tag or e.get("tag") == tag)
        ]
        if not matched:
            return 0
        self._events = [e for e in self._events if e not in matched]
        self._save()
        return len(matched)

    @synced
    def recent_events(self, n: int = 10) -> list[dict[str, Any]]:
        """最近 n 条事件（按记录时间倒序），删除前核对精确原文用。"""
        try:
            limit = max(1, min(50, int(n)))
        except (TypeError, ValueError):
            limit = 10
        return list(reversed(self._events[-limit:]))

    @synced
    def timeline(self) -> list[dict[str, Any]]:
        """返回按事件发生时间排序的完整时间线。"""
        return sorted(self._events, key=lambda e: e["event_time"])

    @synced
    def related_events(self, topic: str, limit: int = 20) -> list[dict[str, Any]]:
        """按细粒度主题取相关事件（跨会话聚合的核心）。

        采用多字段加权 Okapi BM25（what 主字段、topics 次主字段、tag 与 evidence 原文片段辅助召回），
        以 IDF 抑制人名等泛词、突出稀有内容词，并给完整短语/相邻词组命中加成；只返回有实际
        词项命中的事件，避免高频人名查询退化成"按时间最老前 N 条"。
        """
        import math
        from collections import Counter

        query_raw = str(topic).strip()
        if not query_raw:
            return []
        max_n = max(1, int(limit or 20))
        key = query_raw.lower()

        q_tokens = [t for t in _text_tokens(key, drop_stopwords=True)]
        if not q_tokens:
            q_tokens = _text_tokens(key, drop_stopwords=False)
        # 查询中每个词元展开匹配键（原词 + 词干），权重拆分到各键上避免词干双算放大
        q_weights: dict[str, float] = {}
        for tok in q_tokens:
            keys = _match_keys(tok)
            w_per = 1.0 / len(keys)
            for k in keys:
                q_weights[k] = q_weights.get(k, 0.0) + w_per
        if not q_weights:
            return []

        # 相邻词组（2 词短语）用于连续短语命中加成
        bigrams: list[str] = []
        for i in range(len(q_tokens) - 1):
            bigrams.append(f"{q_tokens[i]} {q_tokens[i + 1]}")

        # 构建各字段 BM25 统计（事件量千级时纯 Python 数毫秒完成）
        field_weights = {"what": 1.0, "topics": 1.6, "tag": 1.2, "evidence": 0.8}
        docs_by_field: dict[str, list[dict[str, int]]] = {f: [] for f in field_weights}
        df_by_field: dict[str, Counter[str]] = {f: Counter() for f in field_weights}
        for e in self._events:
            topics_txt = " ".join(str(x) for x in (e.get("topics") or []))
            texts = {
                "what": str(e.get("what", "")),
                "topics": topics_txt,
                "tag": str(e.get("tag", "")),
                "evidence": str(e.get("evidence", "") or ""),
            }
            for f, txt in texts.items():
                c = _field_counters(txt, drop_stopwords=True) if txt else {}
                docs_by_field[f].append(c)
                for k in c:
                    df_by_field[f][k] += 1

        n_docs = max(1, len(self._events))
        k1, b = 1.2, 0.6
        avgdl = {
            f: (sum(sum(c.values()) for c in docs_by_field[f]) / n_docs) if self._events else 1.0
            for f in field_weights
        }
        df_union_all: Counter[str] = Counter()
        for i in range(len(self._events)):
            ukeys: set[str] = set()
            for f in ("what", "topics", "tag"):
                ukeys.update(docs_by_field[f][i].keys())
            for k in ukeys:
                df_union_all[k] += 1
        idf_all: dict[str, float] = {}
        for k in q_weights:
            df_union = df_union_all.get(k, 0)
            idf_all[k] = math.log(1.0 + (n_docs - df_union + 0.5) / (df_union + 0.5))

        # 识别库内高频主角人名（speaker 或 what 中的大写开头词），用于主体一致性匹配
        import re as _re
        _non_name = {
            "what", "when", "where", "who", "why", "how", "which", "did", "does", "do",
            "is", "are", "was", "were", "can", "could", "would", "will", "has", "have",
            "the", "last", "first", "recently", "many", "much", "for", "in", "on", "at",
        }
        cap_counts: Counter[str] = Counter()
        for e in self._events:
            for m in _re.findall(r"\b[A-Z][a-z]{2,}\b", str(e.get("what", ""))):
                if m.lower() not in _non_name:
                    cap_counts[m.lower()] += 1
            sp = str(e.get("speaker") or "").strip().lower()
            if sp and sp not in _STOPWORDS:
                cap_counts[sp] += 4
        known_names = {w for w, c in cap_counts.items() if c >= 3}
        q_raw_caps = {m.lower() for m in _re.findall(r"\b[A-Z][a-z]{2,}\b", query_raw)}
        q_names = (q_raw_caps & known_names) or {t for t in q_tokens if t in known_names}
        # 非人名、非时序/数量框架词的核心内容词：若查询有内容词，要求主字段至少命中一个内容词，
        # 避免只靠人名 melanie/caroline 的基础分把毫无主题关联的日常流水全召回。
        _frame_words = {
            "recently", "recent", "latest", "lately", "item", "items", "thing", "things",
            "event", "events", "activity", "activities", "kind", "types", "type", "lot",
        }
        content_keys: set[str] = set()
        for tok in q_tokens:
            if tok in known_names or tok in _frame_words or len(tok) < 2:
                continue
            content_keys.update(_match_keys(tok))

        scored: list[tuple[float, str, dict[str, Any], float, bool]] = []
        c_core_keys_by_doc: list[set[str]] = []
        for i in range(len(self._events)):
            ks: set[str] = set()
            for f in ("what", "topics", "tag"):
                ks.update(docs_by_field[f][i].keys())
            c_core_keys_by_doc.append(ks)
        for i, e in enumerate(self._events):
            core_s = 0.0
            ev_s = 0.0
            for f, fw in field_weights.items():
                c = docs_by_field[f][i]
                if not c:
                    continue
                dl = max(1.0, sum(c.values()))
                adl = max(1.0, avgdl[f])
                s_f = 0.0
                for k, qw in q_weights.items():
                    tf = c.get(k, 0)
                    if tf:
                        s_f += qw * idf_all[k] * (tf * (k1 + 1.0)) / (tf + k1 * (1.0 - b + b * dl / adl))
                if f == "evidence":
                    ev_s += fw * s_f
                else:
                    core_s += fw * s_f
            if core_s <= 0 and ev_s <= 0:
                continue
            what_low = str(e.get("what", "")).lower()
            ev_low = str(e.get("evidence", "") or "").lower()
            if core_s > 0 and len(key) >= 3 and key in what_low:
                core_s += 6.0
            elif core_s > 0 and len(key) >= 3 and key in " ".join(str(x) for x in (e.get("topics") or [])).lower():
                core_s += 4.0
            for bg in bigrams:
                if bg in what_low:
                    core_s += 2.5 if core_s > 0 else 0.0
                elif bg in ev_low and core_s > 0:
                    ev_s += 0.3
            # 证据窗口作补充但不喧宾夺主：evidence 加分封顶在 core 得分的 80%（无 core 命中时最多 +1.2 兜底），
            # 既让 what 摘要没写全的细节句能抬升真正相关事件，又防止 5 轮窗口无关句子把婚礼/学步等无关事件顶到前列。
            score = core_s + min(ev_s, core_s * 0.8 + 1.2)

            core_has_content = False
            if content_keys:
                c_core_union: set[str] = c_core_keys_by_doc[i]
                core_has_content = bool(c_core_union & content_keys)
            else:
                core_has_content = core_s > 0

            has_subj = False
            if q_names and core_s > 0:
                if any(re_match_name(nm, what_low) for nm in q_names):
                    has_subj = True
                    score *= 1.45
                elif any(re_match_name(nm, what_low[:48]) for nm in known_names):
                    score *= 0.45
            if not core_has_content:
                score *= 0.12
            scored.append((score, str(e.get("event_time", "")), e, core_s, has_subj))

        scored.sort(key=lambda x: (-x[0], x[1]))
        if not scored:
            return []

        # 1) 时序意图感知：问"最近/lately"按时近排序，问"最早/first time"按时远排序（显式年份除外）
        has_year = bool(_re.search(r"\b(?:19|20)\d{2}\b", query_raw))
        is_recent_q = (not has_year) and any(w in key for w in ("recently", "recent", "latest", "most recent", "lately"))
        is_first_q = (not has_year) and (not is_recent_q) and any(w in key for w in ("first time", "earliest", "originally", "for the first"))
        if is_recent_q or is_first_q:
            cand = scored
            if q_names:
                same_subj = [x for x in scored if x[4]]
                if len(same_subj) >= 2:
                    cand = same_subj
            max_cs = max((x[3] for x in cand), default=0.0)
            pool = [x for x in cand if x[3] >= max_cs * 0.30 and x[3] > 0]
            if not pool:
                pool = cand[:max_n]
            if is_recent_q:
                pool.sort(key=lambda x: (x[1] or "", x[0]), reverse=True)
            else:
                pool.sort(key=lambda x: (x[1] or "9999", -x[0]))
            return [x[2] for x in pool[:max_n]]

        # 2) 通用查询：保持 BM25 第 1 名精确头部不动，后续用 MMR 降低同义重复、提升跨角度覆盖
        pool = scored[:min(len(scored), max(max_n * 3, 24))]
        max_s = pool[0][0] or 1.0
        tok_sets = []
        for item in pool:
            e = item[2]
            tset = {k for k in _field_counters(str(e.get("what", "")), drop_stopwords=True) if len(k) > 2}
            tok_sets.append(tset)

        selected_idx = [0]
        used = {0}
        while len(selected_idx) < max_n and len(used) < len(pool):
            best_j = -1
            best_mm = -1e9
            for j in range(len(pool)):
                if j in used:
                    continue
                tj = tok_sets[j]
                sim_max = 0.0
                for si in selected_idx:
                    ts = tok_sets[si]
                    uni = len(tj | ts)
                    if uni:
                        sim_max = max(sim_max, len(tj & ts) / uni)
                mm = 0.74 * (pool[j][0] / max_s) - 0.26 * sim_max
                if sim_max > 0.88:
                    mm -= 0.6
                if mm > best_mm:
                    best_mm = mm
                    best_j = j
            if best_j < 0:
                break
            used.add(best_j)
            selected_idx.append(best_j)
        return [pool[i][2] for i in selected_idx]

    @synced
    def summarize_theme(self, topic: str) -> dict[str, Any]:
        """主题聚合摘要：列出该主题下所有匹配事件 + 真实数量（不截断在默认 top-k），供求和/列举。"""
        events = self.related_events(topic, limit=200)
        return {
            "topic": topic,
            "count": len(events),
            "events": [
                (
                    {"what": e["what"], "event_time": e["event_time"], "evidence": e["evidence"]}
                    if e.get("evidence") else
                    {"what": e["what"], "event_time": e["event_time"]}
                )
                for e in events
            ],
        }

    @synced
    def all_topics(self) -> list[str]:
        """列出所有已知主题（帮助模型发现该查什么）。"""
        seen: set[str] = set()
        for e in self._events:
            for t in e.get("topics", []):
                if t:
                    seen.add(t)
        return sorted(seen)

    @synced
    def remember_from_transcript(
        self,
        turns: list[dict[str, str]],
        *,
        event_dates: list[str] | None = None,
        topic_extractor=None,
        include_assistant: bool = True,
    ) -> int:
        """从对话轮次里确定性抽取事实并写入（模型自记失败时的兜底保障）。

        产品背景：实测 deepseek 思考模型在读长对话时，40% 的题会把 reasoning
        泄漏成答案、一个工具都不调，导致记忆为空。记忆写入不能完全依赖模型自愿，
        需要确定性兜底保证"对话里的事实不丢"。

        include_assistant=True 时也抽取助手回复里的事实性句子——LongMemEval 的
        assistant 类题问"你之前提到的资源/结论"，答案只在助手话里。旧版只记用户话，
        导致该类在 retrieval 模式暴跌 67.8pp。助手话只取含数字/URL/明确结论的句子，
        避免把整段建议塞进记忆造成噪音。

        turns: [{"role": "user"/"assistant", "content": "..."}]
        event_dates: 每轮对应的 ISO 日期（可选）
        topic_extractor: callable(content)->list[str]，缺省只按空 topics 写
        """
        import re
        added = 0
        dates = event_dates or []

        # 数字事实正则兜底（借鉴 AMBRACE response_parser.py 的关键词抽取思路）：
        # 模型自记常把数字藏在句子中段而漏掉（如 "I come from a family with 3 sisters"
        # 被摘成前半段）。用规则从整段话里抓"数字+名词"，不受分句位置限制。
        # 纯函数、零模型、逐字保留数字——与 AMBRACE "内容不造句"护栏一致。
        _NUM_FACT = re.compile(
            r"\b(\d+|a|an|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)\s+"
            r"(sisters?|brothers?|siblings?|children|kids|cats?|dogs?|pets?|"
            r"necklaces?|earrings?|rings?|bracelets?|mugs?|cups?|books?|courses?|"
            r"trips?|miles?|days?|weeks?|months?|years?|hours?|minutes?)\b",
            re.IGNORECASE,
        )
        _WORD_NUM = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4,
                     "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
                     "ten": 10, "eleven": 11, "twelve": 12}

        for i, turn in enumerate(turns):
            if not isinstance(turn, dict):
                continue
            role = str(turn.get("role", ""))
            content = str(turn.get("content", "")).strip()
            if not content or role not in ("user", "assistant"):
                continue

            if role == "assistant" and not include_assistant:
                continue

            # 取第一个分句边界（。！？!?.）之前的第一段；太短说明整句是请求/寒暄，跳过
            m = re.search(r"[。！？.!?]", content)
            if m:
                first = content[:m.start()].strip()
                if len(first) < 6:
                    continue
            else:
                first = content
            fact = first[:400]

            if role == "assistant":
                # 只记助手话里有"事实信号"的句子：数字/金额/百分号/URL/专有名词
                # 排除 "Sure, here's..."/"As an AI..." 这类无信息的开场白
                _NO_FACT_PREFIX = (
                    "sure", "certainly", "of course", "as an ai", "i'd be happy",
                    "i would be happy", "here's", "here is", "great question",
                    "absolutely", "thanks", "thank you", "i understand",
                )
                low = fact.lower()
                if low.startswith(_NO_FACT_PREFIX):
                    continue
                has_fact = bool(re.search(r"[$€£]|\d+%|https?://|www\.|\b[A-Z][a-z]{2,}", fact))
                if not has_fact or len(fact) > 300:
                    continue

            date = str(dates[i]) if i < len(dates) else ""
            topics = topic_extractor(fact) if topic_extractor else []
            self.remember_event(fact, event_time=date, topics=topics, speaker=role,
                                _source="fallback")
            added += 1

            # 数字兜底：从整段话（不只 first）抓"数字+名词"，逐字保留原话短语。
            # 直击模型自记把句中数字漏掉的问题（如 "family with 3 sisters"）。
            if role == "user":
                existing = {e["what"].lower() for e in self._events}
                for mnum in _NUM_FACT.finditer(content):
                    phrase = mnum.group(0).strip()
                    # 造一条可核对的事实：保留数字与名词，附最简上下文
                    num_fact = f"用户提到 {phrase}"
                    if num_fact.lower() in existing:
                        continue
                    self.remember_event(
                        num_fact, event_time=date,
                        topics=(topic_extractor(num_fact) if topic_extractor else []),
                        speaker="user", _source="fallback",
                    )
                    existing.add(num_fact.lower())
                    added += 1
        return added

    @synced
    def supplement_number_facts(
        self,
        turns: list[dict[str, str]],
        *,
        event_dates: list[str] | None = None,
        topic_extractor=None,
    ) -> int:
        """无条件补充数字事实（模型自记后也跑，作为独立补充层）。

        与 fallback 的区别：fallback 只在模型记 0 条时整体接管；这里是**叠加**——
        模型记了 20 条寒暄但漏了 "3 sisters"，本方法从整段话里按规则补上数字，
        不删改模型已记的内容。纯函数、逐字保留数字。
        """
        import re
        _NUM_FACT = re.compile(
            r"\b(\d+|a|an|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)\s+"
            r"(sisters?|brothers?|siblings?|children|kids|cats?|dogs?|pets?|"
            r"necklaces?|earrings?|rings?|bracelets?|mugs?|cups?|books?|courses?|"
            r"trips?|miles?|days?|weeks?|months?|years?|hours?|minutes?)\b",
            re.IGNORECASE,
        )
        added = 0
        dates = event_dates or []
        existing = {e["what"].lower() for e in self._events}
        for i, turn in enumerate(turns):
            if not isinstance(turn, dict) or str(turn.get("role", "")) != "user":
                continue
            content = str(turn.get("content", "")).strip()
            date = str(dates[i]) if i < len(dates) else ""
            for m in _NUM_FACT.finditer(content):
                phrase = m.group(0).strip()
                num_fact = f"用户提到 {phrase}"
                if num_fact.lower() in existing:
                    continue
                self.remember_event(
                    num_fact, event_time=date,
                    topics=(topic_extractor(num_fact) if topic_extractor else []),
                    speaker="user", _source="supplement",
                )
                existing.add(num_fact.lower())
                added += 1
        return added

    @synced
    def supplement_assistant_entities(
        self,
        turns: list[dict[str, str]],
        *,
        event_dates: list[str] | None = None,
        topic_extractor=None,
    ) -> int:
        """补充助手话编号列表里的专有实体（assistant 类题的答案常在第2+项）。

        借鉴 AMBRACE "内容不造句"护栏：逐字取实体名，不改写、不脑补。
        实证：assistant 失败题中 24/29 的助手话含编号/多实体列举，
        模型自记常只记第1项、漏掉答案需要的第2项（如 Patagonia 记了、Southwest 漏了）。
        只抓编号列表项开头的专名（如 "1. Patagonia - ..." "2. Southwest Airlines - ..."），
        不抓大段描述，避免噪音。
        """
        import re
        _LIST_ITEM = re.compile(
            r"(?:^|\n)\s*\d+[\.\)]\s+"       # 行首编号 1. / 1)
            r"([A-Z][A-Za-z0-9&'\-]*(?:\s+[A-Z][A-Za-z0-9&'\-]*){0,3})"  # 专名(最多4词)
            r"\s*[-–:]"
        )
        added = 0
        dates = event_dates or []
        existing = {e["what"].lower() for e in self._events}
        for i, turn in enumerate(turns):
            if not isinstance(turn, dict) or str(turn.get("role", "")) != "assistant":
                continue
            content = str(turn.get("content", "")).strip()
            date = str(dates[i]) if i < len(dates) else ""
            for m in _LIST_ITEM.finditer(content):
                name = m.group(1).strip()
                if not name or len(name) > 60:
                    continue
                # 跳过明显的句子开头（句子不会在专名后紧跟 - 或 :）
                ent_fact = f"助手提到 {name}"
                if ent_fact.lower() in existing:
                    continue
                self.remember_event(
                    ent_fact, event_time=date,
                    topics=(topic_extractor(ent_fact) if topic_extractor else []),
                    speaker="assistant", _source="supplement",
                )
                existing.add(ent_fact.lower())
                added += 1
        return added

    @synced
    def count(self) -> int:
        return len(self._events)
