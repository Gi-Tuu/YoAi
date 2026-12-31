"""LongMemEval-S（真长历史 S 集，~115k tok/题）基线评测脚本（只放 bench/，不改产品代码）。

口径（开跑即冻结）：
- memory 写入回放：免费 glm-4-flashx（备用 glm-4-flash）以 JSON 模式抽取事实，
  经产品原代码 link_evidence_to_events 挂原文证据后写入真实 TemporalMemory
  （说明：Dots 免费端点 >6 并发排队超时且单块思考过长，不适合大批量回放写入）。
- memory 答题：干净上下文真实 YoAiAgent，只挂只读 memory_query，答题模型 Dots dots3-note-prev。
- raw：同一 Dots 模型直接读全量 haystack（带 session 日期与 question_date 锚点），不经工具检索。
- judge：官方 get_anscheck_prompt 逐字复用（import 自 score_longmemeval），
  judge 用智谱官方免费 glm-4-flash（备用 glm-4-flashx），非官方 gpt-4o，分数不可与官方榜单直接对比。

断点续跑：每个抽取块独立缓存到 chunk_cache_glmfx_t40/，tmem 与每题预测均原子落盘。
用法（后台无窗）：
  python bench/run_longmemeval_s.py --limit 100 --out bench_results/lme_s_baseline100
  python bench/run_longmemeval_s.py --out bench_results/lme_s_baseline100 --score-only
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import shutil
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE_SRC = Path(os.environ.get("YAI_CORE_SRC", r"E:\Competition\YAI Agent Core")) / "src"
for p in (str(CORE_SRC), str(ROOT / "src"), str(ROOT), str(ROOT / "bench")):
    if p not in sys.path:
        sys.path.insert(0, p)

# 复用 run_locomo 的无黑窗子进程补丁、工具白名单过滤与原子写 JSON
from run_locomo import _only_tools, save_json_atomic  # noqa: E402
from yoai.models.http_base import post_json  # noqa: E402
from yoai.agent import YoAiAgent  # noqa: E402
from yoai.temporal_memory import TemporalMemory, link_evidence_to_events  # noqa: E402
from yai_core import EventType  # noqa: E402
from yai_core.types import ModelResponse, TokenUsage, ToolCallRequest  # noqa: E402
from score_longmemeval import get_anscheck_prompt  # noqa: E402

DOTS_MODEL = "dots3-note-prev"
JUDGE_BASE = "https://open.bigmodel.cn/api/paas/v4"
JUDGE_MODEL = "glm-4-flash"
JUDGE_FALLBACK = "glm-4-flashx"


def _dots_creds() -> tuple[str, str]:
    mc_path = Path(os.environ.get("YOAI_DATA_DIR", r"C:\Users\sheng\AppData\Roaming\com.yoai.desktop\data")) / "model_config.json"
    mc = json.loads(mc_path.read_text(encoding="utf-8"))
    for p in mc.get("providers", []):
        if "askdiandian" in str(p.get("base_url", "")):
            return str(p["base_url"]).rstrip("/"), str(p["api_key"])
    return str(mc["base_url"]).rstrip("/"), str(mc["api_key"])


def _judge_key() -> str:
    from yoai.workbench_store import WorkbenchStore
    for k in WorkbenchStore().keys_list(reveal=True):
        if "GLM-4.7-Flash" in str(k.get("name", "")):
            return str(k.get("key", ""))
    raise RuntimeError("未在钥匙库找到 GLM-4.7-Flash 钥匙")


class DotsDirectProvider:
    """评测专用 ModelProvider：直接走 OpenAI 兼容接口 + thinking disabled，支持并行工具调用与退避重试。"""

    def __init__(self, temperature: float = 0.0, max_tokens: int = 6000) -> None:
        self.base, self.key = _dots_creds()
        self.model = os.environ.get("LME_DOTS_MODEL", DOTS_MODEL)
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.total_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        self._lock = threading.Lock()

    async def achat(self, messages: list[dict], tools: list[dict] | None = None, *, tier: str = "standard") -> ModelResponse:
        payload: dict = {
            "model": self.model,
            "messages": messages,
            "max_tokens": self.max_tokens,
            "temperature": self.temperature,
            "thinking": {"type": "disabled"},
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        last_err = ""
        for attempt in range(6):
            try:
                data = await asyncio.to_thread(
                    post_json, self.base + "/chat/completions", payload,
                    {"Authorization": "Bearer " + self.key}, 120.0,
                )
                choices = data.get("choices") or [{}]
                msg = choices[0].get("message") or {}
                content = msg.get("content") or ""
                tcs: list[ToolCallRequest] = []
                for tc in msg.get("tool_calls") or []:
                    fn = (tc.get("function") or {}) if isinstance(tc, dict) else {}
                    raw_args = fn.get("arguments") or "{}"
                    args: dict = {}
                    if isinstance(raw_args, dict):
                        args = raw_args
                    elif isinstance(raw_args, str):
                        try:
                            parsed = json.loads(raw_args)
                            if isinstance(parsed, dict):
                                args = parsed
                        except Exception:
                            args = {}
                    if fn.get("name"):
                        tcs.append(ToolCallRequest(id=str(tc.get("id") or ""), name=str(fn.get("name")), arguments=args))
                raw_u = data.get("usage") or {}
                usage = TokenUsage(
                    prompt_tokens=int(raw_u.get("prompt_tokens") or 0),
                    completion_tokens=int(raw_u.get("completion_tokens") or 0),
                    total_tokens=int(raw_u.get("total_tokens") or 0),
                )
                with self._lock:
                    self.total_usage["prompt_tokens"] += usage.prompt_tokens
                    self.total_usage["completion_tokens"] += usage.completion_tokens
                    self.total_usage["total_tokens"] += usage.total_tokens
                return ModelResponse(content=str(content or ""), tool_calls=tcs, usage=usage)
            except Exception as exc:  # noqa: BLE001
                last_err = f"{type(exc).__name__}: {str(exc)[:120]}"
                await asyncio.sleep(min(25.0, 4.0 * (attempt + 1)))
        return ModelResponse(content=f"[模型网关错误] {last_err}")


# ============================ 抽样 ============================

def build_sample(cases: list[dict], limit: int, seed: int) -> list[dict]:
    if limit >= len(cases):
        return list(cases)
    by_type: dict[str, list[dict]] = {}
    for c in cases:
        by_type.setdefault(c["question_type"], []).append(c)
    total = len(cases)
    quotas: dict[str, int] = {}
    remas: list[tuple[float, str]] = []
    for t, items in sorted(by_type.items()):
        exact = limit * len(items) / total
        q = int(exact)
        quotas[t] = q
        remas.append((exact - q, t))
    left = limit - sum(quotas.values())
    for _, t in sorted(remas, key=lambda x: (-x[0], x[1]))[:left]:
        quotas[t] += 1
    rng = random.Random(seed)
    picked: list[dict] = []
    for t, q in quotas.items():
        pool = list(by_type[t])
        rng.shuffle(pool)
        picked.extend(pool[:q])
    rng.shuffle(picked)
    return picked


def _iso_date(raw: str) -> str:
    import re
    raw = str(raw or "").strip()
    m = re.match(r"(\d{4})/(\d{2})/(\d{2})\s*(?:\(\w+\))?\s*(\d{2}:\d{2})?", raw)
    if not m:
        return raw
    y, mo, d, hm = m.groups()
    return f"{y}-{mo}-{d} {hm}" if hm else f"{y}-{mo}-{d}"


def _iso_day(raw: str) -> str:
    return _iso_date(raw)[:10]


# ============================ memory 模式：回放写入 ============================

LME_JSON_EXTRACT_PROMPT = """Extract 20 to 28 concrete, specific long-term facts from this conversation excerpt (lines are prefixed with [YYYY-MM-DD] speaker).
Return ONLY a JSON object: {{"events": [{{"what": "...", "event_time": "YYYY-MM-DD", "tag": "...", "topics": ["..."], "speaker": "user"}}]}}
Rules:
- Record real personal facts of the person chatting: education, jobs, skills, family/friends, hobbies, likes/dislikes, health, possessions, plans, opinions, goals (speaker="user"), and their real events, activities, purchases, attended places/events with exact titles/names/places (speaker="user").
- Also record exact numbers/prices/counts/distances/durations/ages and specific companies/products/books/places/numbers the assistant recommended or stated (speaker="assistant").
- SKIP fictional riddles, puzzles, stories, hypotheticals, math homework scenarios, and generic chit-chat with no personal facts.
- Each "what" under 26 words, direct fact statement WITHOUT meta wrappers like "user asks" or "assistant recommends" (write e.g. "owns a golden retriever named Biscuit", "was recommended Marufuku Ramen in San Mateo"). Keep original wording of names/brands/numbers and relative time expressions (e.g. "last Tuesday") verbatim inside "what".
- Set "event_time" to the YYYY-MM-DD date from the line prefix where the fact appears. Give 1-3 specific lowercase English "topics".

Conversation excerpt:
{transcript}"""

LME_JSON_EXTRACT_V2_PROMPT = """Extract 12 to 18 concrete, specific long-term facts from this single-topic conversation excerpt (lines are prefixed with [YYYY-MM-DD] speaker).
Return ONLY a JSON object: {{"events": [{{"what": "...", "event_time": "YYYY-MM-DD", "tag": "...", "topics": ["..."], "speaker": "user"}}]}}
Rules:
- Cover BOTH speakers with concrete specifics, not vague topics:
  - USER (speaker="user"): personal facts (education, jobs, family, hobbies, likes/dislikes, health, possessions, plans), events/activities/purchases with exact names/places, and every specific number, price, duration, quantity or measurement the user stated.
  - ASSISTANT (speaker="assistant"): specific facts, numbers, statistics, titles, names, quotes, places, books, products or recommendations that the assistant stated or recommended (write direct facts like "recommended X and Y for Z" or "the minimum wage in X is Y").
- SKIP fictional riddles, stories, pure code snippets with no personal info, and generic pleasantries.
- Each "what" under 26 words, direct statement WITHOUT meta wrappers like "user asks" or "user mentions". Keep exact numbers, units, titles, brands and relative time expressions (e.g. "last Tuesday") verbatim inside "what".
- Set "event_time" to the YYYY-MM-DD date from the line prefix where the fact appears. Give 1-3 specific lowercase English "topics".

Conversation excerpt:
{transcript}"""

CHUNK_TURNS = 40
CHUNK_OVERLAP = 5
V2_TARGET_TURNS = 18
V2_MAX_TURNS = 24
V2_OVERLAP = 3
EXTRACT_PRIMARY = "glm-4-flashx"
EXTRACT_FALLBACK = "glm-4-flash"


def _session_turns_list(case: dict) -> list[dict[str, str]]:
    dates = case.get("haystack_dates") or []
    sessions = case.get("haystack_sessions") or []
    order = sorted(range(len(sessions)), key=lambda i: _iso_date(dates[i] if i < len(dates) else ""))
    out: list[dict[str, str]] = []
    for idx in order:
        day = _iso_day(str(dates[idx]) if idx < len(dates) else "")
        sid = str((case.get("haystack_session_ids") or [""] * len(sessions))[idx] or idx)
        for t in (sessions[idx] or []):
            if isinstance(t, dict) and t.get("role") in ("user", "assistant") and str(t.get("content", "")).strip():
                out.append({"day": day, "role": str(t["role"]), "content": str(t["content"]).strip(), "sid": sid})
    return out


def _pack_chunk_groups(groups: list[list[dict[str, str]]]) -> list[dict]:
    chunks: list[dict] = []
    for gi, g in enumerate(groups):
        if not g:
            continue
        lines = [f"[{t['day']}] {t['role']}: {t['content']}" for t in g]
        raw_turns = [{"speaker": f"[{t['day']}] {t['role']}", "text": t["content"]} for t in g]
        chunks.append({"idx": gi, "transcript": "\n".join(lines), "raw_turns": raw_turns})
    return chunks


def build_session_chunks(case: dict, target_turns: int = V2_TARGET_TURNS, max_turns: int = V2_MAX_TURNS, overlap: int = V2_OVERLAP) -> list[dict]:
    """按会话边界对齐切块（v2）：不拆散不同主题的小会话，超长单会话用滑窗带重叠切分。"""
    dates = case.get("haystack_dates") or []
    sessions = case.get("haystack_sessions") or []
    order = sorted(range(len(sessions)), key=lambda i: _iso_date(dates[i] if i < len(dates) else ""))
    by_sid_turns: list[list[dict[str, str]]] = []
    for idx in order:
        day = _iso_day(str(dates[idx]) if idx < len(dates) else "")
        st = [
            {"day": day, "role": str(t["role"]), "content": str(t["content"]).strip()}
            for t in (sessions[idx] or [])
            if isinstance(t, dict) and t.get("role") in ("user", "assistant") and str(t.get("content", "")).strip()
        ]
        if st:
            by_sid_turns.append(st)

    groups: list[list[dict[str, str]]] = []
    cur: list[dict[str, str]] = []
    for st in by_sid_turns:
        if len(st) > max_turns:
            if cur:
                groups.append(cur)
                cur = []
            step = max(1, max_turns - overlap)
            for start in range(0, len(st), step):
                g = st[start:start + max_turns]
                if groups and len(g) <= overlap + 2:
                    break
                groups.append(g)
                if start + max_turns >= len(st):
                    break
        else:
            if cur and len(cur) + len(st) > target_turns and len(cur) >= target_turns // 2:
                groups.append(cur)
                cur = list(st)
            else:
                cur.extend(st)
    if cur:
        groups.append(cur)
    return _pack_chunk_groups(groups)


def build_lme_chunks(case: dict, chunk_turns: int = CHUNK_TURNS, overlap: int = CHUNK_OVERLAP) -> list[dict]:
    """跨会话全局滑窗切块（不按会话切散再逐会话成块，避免 48 次小会话调用）。

    raw_turns 的 speaker 内嵌该轮自己的会话日期（[YYYY-MM-DD] role），传给
    link_evidence_to_events 时 session_date 留空，保证跨会话块的证据行日期各自准确。
    """
    dates = case.get("haystack_dates") or []
    sessions = case.get("haystack_sessions") or []
    order = sorted(range(len(sessions)), key=lambda i: _iso_date(dates[i] if i < len(dates) else ""))
    turns: list[dict[str, str]] = []
    for idx in order:
        day = _iso_day(str(dates[idx]) if idx < len(dates) else "")
        for t in (sessions[idx] or []):
            if isinstance(t, dict) and t.get("role") in ("user", "assistant") and str(t.get("content", "")).strip():
                turns.append({
                    "day": day, "role": str(t["role"]),
                    "content": str(t["content"]).strip(),
                })
    if not turns:
        return []
    groups: list[list[dict[str, str]]] = []
    step = max(1, chunk_turns - overlap)
    for start in range(0, len(turns), step):
        g = turns[start:start + chunk_turns]
        if groups and len(g) <= overlap + 2:
            break
        groups.append(g)
        if start + chunk_turns >= len(turns):
            break
    chunks: list[dict] = []
    for gi, g in enumerate(groups):
        lines = [f"[{t['day']}] {t['role']}: {t['content']}" for t in g]
        raw_turns = [{"speaker": f"[{t['day']}] {t['role']}", "text": t["content"]} for t in g]
        chunks.append({"idx": gi, "transcript": "\n".join(lines), "raw_turns": raw_turns})
    return chunks


def _extract_chunk_json_sync(chunk: dict, model: str, prompt_template: str = LME_JSON_EXTRACT_PROMPT) -> tuple[list[dict], str]:
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt_template.format(transcript=chunk["transcript"])}],
        "temperature": 0.1, "max_tokens": 3200,
        "response_format": {"type": "json_object"},
    }
    last_err = ""
    for attempt in range(4):
        try:
            data = post_json(
                JUDGE_BASE + "/chat/completions", payload,
                {"Authorization": "Bearer " + _judge_key()}, 90.0,
            )
            txt = str((data.get("choices") or [{}])[0].get("message", {}).get("content") or "")
            obj = json.loads(txt)
            evs = [e for e in (obj.get("events") or []) if isinstance(e, dict) and str(e.get("what") or "").strip()]
            if evs:
                return evs, ""
            last_err = "empty_events"
        except Exception as exc:  # noqa: BLE001
            last_err = f"{type(exc).__name__}: {str(exc)[:120]}"
        time.sleep(2.0 * (attempt + 1))
    return [], last_err


async def _write_one_chunk_lme(chunk: dict, idx: int, prompt_template: str = LME_JSON_EXTRACT_PROMPT) -> dict:
    for model in (EXTRACT_PRIMARY, EXTRACT_PRIMARY, EXTRACT_FALLBACK):
        evs, err = await asyncio.to_thread(_extract_chunk_json_sync, chunk, model, prompt_template)
        if evs:
            clean = []
            for e in evs:
                clean.append({
                    "what": str(e["what"]).strip(),
                    "event_time": str(e.get("event_time") or "")[:10],
                    "tag": str(e.get("tag") or "")[:60],
                    "topics": [str(x) for x in (e.get("topics") or [])][:3],
                    "speaker": e.get("speaker") if e.get("speaker") in ("user", "assistant") else "user",
                })
            return {
                "idx": idx, "events": clean, "count": len(clean),
                "extract_model": model, "error": "",
            }
    return {"idx": idx, "events": [], "count": 0, "extract_model": model, "error": err}


async def replay_case(case: dict, out_dir: Path, shared_sem: asyncio.Semaphore, log_fn, profile: str = "v1") -> TemporalMemory:
    qid = case["question_id"]
    tmem_path = out_dir / "tmem" / f"{qid}.json"
    stat_path = out_dir / "replay_stats" / f"{qid}.json"
    tmem_path.parent.mkdir(parents=True, exist_ok=True)
    stat_path.parent.mkdir(parents=True, exist_ok=True)
    if stat_path.exists() and tmem_path.exists():
        tmem = TemporalMemory(tmem_path)
        if tmem.count() > 0:
            return tmem

    if profile == "v2":
        chunks = build_session_chunks(case)
        prompt_tpl = LME_JSON_EXTRACT_V2_PROMPT
        cache_dir = out_dir / "chunk_cache_glmfx_s18"
        cmeta = f"s18_target{V2_TARGET_TURNS}_max{V2_MAX_TURNS}"
    else:
        chunks = build_lme_chunks(case)
        prompt_tpl = LME_JSON_EXTRACT_PROMPT
        cache_dir = out_dir / "chunk_cache_glmfx_t40"
        cmeta = f"t{CHUNK_TURNS}"
    cache_dir.mkdir(exist_ok=True)
    t0 = time.time()
    done = 0

    async def _wrap(i, ch):
        nonlocal done
        cache_path = cache_dir / f"{qid}_{i}.json"
        cached_r = None
        if cache_path.exists():
            try:
                c = json.loads(cache_path.read_text(encoding="utf-8"))
                if c.get("count", 0) > 0:
                    cached_r = c
            except Exception:
                cached_r = None
        if cached_r is not None:
            done += 1
            return cached_r
        async with shared_sem:
            r = await _write_one_chunk_lme(ch, i, prompt_tpl)
            save_json_atomic(cache_path, r)
            done += 1
            return r

    results = await asyncio.gather(*[_wrap(i, ch) for i, ch in enumerate(chunks)])
    main_tmem = TemporalMemory(tmem_path)
    if main_tmem._events:
        main_tmem._events.clear()
    total_events = 0
    zero_chunks = 0
    err_chunks = 0
    linked_ev = 0
    for r, ch in zip(results, chunks):
        evs = link_evidence_to_events(r["events"], ch["raw_turns"], session_date="", max_chars=1080)
        for ev in evs:
            if ev.get("evidence"):
                linked_ev += 1
            main_tmem._events.append(ev)
        try:
            main_tmem.remember_utterances(ch.get("raw_turns") or [])
        except Exception:
            pass
        total_events += r["count"]
        if r["count"] == 0:
            zero_chunks += 1
        if r["count"] == 0 and r.get("error"):
            err_chunks += 1
    main_tmem._save()
    stats = {
        "profile": profile, "chunks": len(chunks), "chunk_param": cmeta,
        "extract_model": EXTRACT_PRIMARY, "extract_fallback": EXTRACT_FALLBACK,
        "events_written": total_events, "events_with_evidence": linked_ev,
        "zero_write_chunks": zero_chunks, "error_chunks": err_chunks,
        "replay_secs": round(time.time() - t0, 2),
    }
    save_json_atomic(stat_path, stats)
    log_fn(f"[replay {qid}] events={total_events} ev_linked={linked_ev} chunks={len(chunks)-zero_chunks}/{len(chunks)} replay={stats['replay_secs']}s")
    return main_tmem


# ============================ memory 模式：只读 memory_query 检索作答 ============================

LME_QA_PROMPT = """You are answering a question about the user's past conversations using ONLY your long-term memory. The original dialogue history is NOT in your context. Session dates span {first_day} to {last_day}.
Use the memory_query tool to retrieve relevant memories before answering. Useful modes:
- mode="related", topic="key nouns / topic words", limit=10 (returns relevant events with original dialogue lines in "evidence")
- mode="summary", topic="topic keywords" (returns deduplicated matching events and count — useful for "how many / list all")
- mode="events", start="YYYY-MM-DD", end="YYYY-MM-DD" (events within a date range)

In returned items, "evidence" lines start with [conversation date] speaker. Combine that date with relative time words in the quotes ("last Tuesday", "three weeks ago", "yesterday") to work out actual dates.

Retrieval strategy:
- Call memory_query ONE call at a time (do NOT fire parallel tool calls). Read each result, then decide the next query.
- For questions asking about the current state / preference / plan (knowledge updates), look for the MOST RECENT statements or updates and do not confuse them with older superseded facts.
- For counting or listing questions, make sure you aggregate across multiple retrieved events (use summary or a follow-up related query with different keywords).

Answer rules:
1. Answer in English, concise and directly answering the question (a short phrase or 1-2 short sentences). Give the key names, numbers and units exactly as found in memory.
2. For relative-date math questions ("how many days/weeks ago"), compute relative to the current date given below and state the number and unit clearly.
3. If after reasonable retrieval the information is NOT in memory, explicitly state that you do not have that information in your past conversations (do NOT guess or fabricate).

[Current date: {qdate}]
Question: {question}"""


_QA_RUNTIME_MARKERS = (
    "未完成：本轮工具调用格式异常",
    "模型返回了未识别的工具调用文本",
    "已达到工具调用上限",
    "[模型网关错误]",
    "模型连续返回格式异常",
)


def _is_qa_runtime_fail(final: str, err: str) -> bool:
    if err.strip():
        return True
    t = str(final or "").strip()
    if not t:
        return True
    low = t.lower()
    return any(m.lower() in low for m in _QA_RUNTIME_MARKERS)


async def run_memory_qa(case: dict, tmem: TemporalMemory, out_dir: Path) -> dict:
    qid = case["question_id"]
    dates = sorted(_iso_day(d) for d in (case.get("haystack_dates") or []) if d)
    first_day, last_day = (dates[0], dates[-1]) if dates else ("", "")
    qdate = _iso_day(str(case.get("question_date") or ""))
    prompt = LME_QA_PROMPT.format(first_day=first_day, last_day=last_day, qdate=qdate, question=case["question"])
    t0 = time.time()
    attempts = 0
    final, tool_calls, err = "", [], ""
    for attempt in range(1, 4):
        attempts = attempt
        qdir = out_dir / "qa_tmp" / f"{qid}_{attempt}_{threading.get_ident()}_{int(time.time())}"
        qdir.mkdir(parents=True, exist_ok=True)
        final, tool_calls, err = "", [], ""
        try:
            local_tmem = TemporalMemory(tmem.path)
            agent = YoAiAgent(
                model=DotsDirectProvider(temperature=0.0, max_tokens=8192),
                data_dir=qdir, temporal_memory=local_tmem,
                max_iters=10, model_timeout=90.0,
                utterance_index_enabled=False,
            )
            _only_tools(agent, {"memory_query"})

            async def _drive():
                nonlocal final
                async for ev in agent.astream(prompt):
                    if ev.type == EventType.TOOL_CALL:
                        tool_calls.append(str((ev.data or {}).get("tool", "")))
                    elif ev.type == EventType.DONE:
                        final = str((ev.data or {}).get("final_text") or final) or final
            await asyncio.wait_for(_drive(), timeout=260.0)
        except Exception as exc:  # noqa: BLE001
            err = f"{type(exc).__name__}: {str(exc)[:200]}"
        finally:
            shutil.rmtree(qdir, ignore_errors=True)
        if not _is_qa_runtime_fail(final, err):
            break
        await asyncio.sleep(2.0 * attempt)
    return {
        "question_id": qid, "question_type": case["question_type"],
        "hypothesis": final.strip(), "error": err, "attempts": attempts,
        "tool_calls": tool_calls, "n_tool_calls": len(tool_calls),
        "qa_secs": round(time.time() - t0, 2),
    }


# ============================ raw 模式：全量历史直读 ============================

def build_raw_prompt(case: dict) -> str:
    dates = case.get("haystack_dates") or []
    sessions = case.get("haystack_sessions") or []
    order = sorted(range(len(sessions)), key=lambda i: _iso_date(dates[i] if i < len(dates) else ""))
    parts: list[str] = []
    for pos, idx in enumerate(order):
        dstr = _iso_date(str(dates[idx]) if idx < len(dates) else "")
        lines = [f"{t['role']}: {str(t['content']).strip()}" for t in sessions[idx]
                 if isinstance(t, dict) and t.get("role") in ("user", "assistant")]
        parts.append(f"[Session {pos + 1}, {dstr}]\n" + "\n".join(lines))
    qdate = _iso_day(str(case.get("question_date") or ""))
    history = "\n\n".join(parts)
    return (
        "You are answering a question about the user's past conversations with an assistant. "
        "Below is the complete conversation history (with session dates), followed by the question.\n\n"
        f"{history}\n\n"
        f"[Current date: {qdate}]\n"
        f"Question: {case['question']}\n\n"
        "Answer in English, concisely and directly with the key names, numbers and units exactly as found in the history. "
        "For relative-date math questions, compute relative to the current date given above and state the number and unit clearly. "
        "If the answer is NOT in the conversation history, explicitly say you do not have that information in the past conversations (do not guess). "
        "Answer with the final answer only."
    )


def run_raw_one_sync(case: dict) -> dict:
    base, key = _dots_creds()
    model = os.environ.get("LME_DOTS_MODEL", DOTS_MODEL)
    t0 = time.time()
    prompt = build_raw_prompt(case)
    qid = case["question_id"]
    final = ""
    err = ""
    usage: dict = {}
    for attempt in range(1, 6):
        try:
            data = post_json(
                base + "/chat/completions",
                {"model": model, "messages": [{"role": "user", "content": prompt}],
                 "thinking": {"type": "disabled"}, "temperature": 0, "max_tokens": 2048},
                {"Authorization": "Bearer " + key},
                240.0,
            )
            msg = (data.get("choices") or [{}])[0].get("message", {}) or {}
            final = str(msg.get("content") or "").strip()
            usage = data.get("usage") or {}
            if final:
                break
            err = "empty_content"
        except Exception as exc:  # noqa: BLE001
            err = f"{type(exc).__name__}: {str(exc)[:200]}"
        time.sleep(min(30, 5 * attempt))
    return {
        "question_id": qid, "question_type": case["question_type"],
        "hypothesis": final, "error": "" if final else err,
        "raw_usage": usage, "raw_prompt_chars": len(prompt),
        "raw_secs": round(time.time() - t0, 2),
    }


# ============================ 判分（智谱官方免费 GLM Flash，官方 prompt 逐字保留） ============================

def run_judge_sync(prompt: str) -> tuple[bool, str]:
    key = _judge_key()
    last = ""
    for model in (JUDGE_MODEL, JUDGE_FALLBACK):
        for attempt in range(3):
            try:
                data = post_json(
                    JUDGE_BASE + "/chat/completions",
                    {"model": model, "messages": [{"role": "user", "content": prompt}],
                     "n": 1, "temperature": 0, "max_tokens": 32},
                    {"Authorization": "Bearer " + key},
                    30.0,
                )
                msg = (data.get("choices") or [{}])[0].get("message", {}) or {}
                text = str(msg.get("content") or "").strip()
                if text:
                    return ("yes" in text.lower()), f"[{model}] {text}"
                last = f"{model} empty_content"
            except Exception as exc:  # noqa: BLE001
                last = f"JUDGE_ERROR {model} {type(exc).__name__}: {str(exc)[:100]}"
            time.sleep(1.5 * (attempt + 1))
    return False, last


def score_dir(out_dir: Path, cases_by_id: dict[str, dict], log_fn, modes: tuple[str, ...] = ("memory", "raw")) -> dict:
    ref = cases_by_id
    sum_path = out_dir / "score_summary.json"
    summary = json.loads(sum_path.read_text(encoding="utf-8")) if sum_path.exists() else {
        "benchmark": "LongMemEval", "split": "S (cleaned)",
        "judge_model": f"{JUDGE_MODEL} (fallback {JUDGE_FALLBACK})",
        "judge_note": "官方 get_anscheck_prompt 逐字原样；judge 为智谱免费 glm-4-flash（非官方 gpt-4o），分数不与官方榜单直接对比",
        "qa_and_raw_model": os.environ.get("LME_DOTS_MODEL", DOTS_MODEL),
        "write_extract_model": f"{EXTRACT_PRIMARY} JSON (fallback {EXTRACT_FALLBACK}) + TemporalMemory + link_evidence_to_events",
        "thinking": "disabled (QA and raw)",
        "modes": {},
    }
    for mode in modes:
        mdir = out_dir / mode
        if not mdir.is_dir():
            continue
        files = sorted(mdir.glob("*.json"))
        if not files:
            continue
        rows = [json.loads(p.read_text(encoding="utf-8")) for p in files]
        rows = [r for r in rows if r.get("question_id") in ref]
        if not rows:
            continue
        prompts = []
        for r in rows:
            c = ref[r["question_id"]]
            prompts.append(get_anscheck_prompt(
                c["question_type"], c["question"], str(c["answer"]), r.get("hypothesis", ""),
                abstention=r["question_id"].endswith("_abs"),
            ))
        with ThreadPoolExecutor(max_workers=10) as pool:
            verdicts = list(pool.map(run_judge_sync, prompts))
        by_type: dict[str, list[int]] = {}
        abs_n = 0
        abs_correct = 0
        logs = []
        empty_hyps = 0
        for r, (label, raw_text) in zip(rows, verdicts):
            qid = r["question_id"]
            qt = r.get("question_type") or ref[qid]["question_type"]
            by_type.setdefault(qt, []).append(1 if label else 0)
            if qid.endswith("_abs"):
                abs_n += 1
                abs_correct += 1 if label else 0
            if not str(r.get("hypothesis") or "").strip():
                empty_hyps += 1
            logs.append({**r, "autoeval_label": {"label": label, "raw": raw_text[:120]}})
        n = len(rows)
        correct = sum(sum(v) for v in by_type.values())
        non_abs_n = n - abs_n
        non_abs_correct = correct - abs_correct
        result = {
            "n": n, "accuracy": round(correct / n, 4) if n else 0.0,
            "non_abstention_n": non_abs_n,
            "non_abstention_acc": round(non_abs_correct / non_abs_n, 4) if non_abs_n else None,
            "abstention_n": abs_n,
            "abstention_acc": round(abs_correct / abs_n, 4) if abs_n else None,
            "empty_hypotheses": empty_hyps,
            "by_type": {k: {"acc": round(sum(v) / len(v), 4), "n": len(v), "correct": sum(v)}
                        for k, v in sorted(by_type.items())},
        }
        summary["modes"][mode] = result
        save_json_atomic(out_dir / f"{mode}_score.json", result)
        (out_dir / f"{mode}_score_log.jsonl").write_text(
            "\n".join(json.dumps(x, ensure_ascii=False) for x in logs), encoding="utf-8"
        )
        log_fn(f"[score {mode}] acc={result['accuracy']} n={n} by_type={ {k: v['acc'] for k, v in result['by_type'].items()} }")
    save_json_atomic(sum_path, summary)
    return summary


# ============================ 主流程 ============================

def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=str(ROOT / "bench_data" / "longmemeval_s_cleaned.json"))
    ap.add_argument("--limit", type=int, default=100)
    ap.add_argument("--seed", type=int, default=20261231)
    ap.add_argument("--out", required=True)
    ap.add_argument("--modes", default="raw,memory", help="默认先 raw 再 memory")
    ap.add_argument("--case-concurrency", type=int, default=6)
    ap.add_argument("--write-concurrency", type=int, default=20)
    ap.add_argument("--raw-concurrency", type=int, default=4)
    ap.add_argument("--score-only", action="store_true")
    ap.add_argument("--write-profile", default="v1", choices=["v1", "v2"])
    ap.add_argument("--reuse-tmem-from", default="", help="复用另一结果目录已生成的 tmem，仅重跑检索 QA")
    ap.add_argument("--replay-only", action="store_true", help="只做回放写入 tmem，不跑检索 QA")
    args = ap.parse_args()

    cases = json.load(open(args.data, encoding="utf-8"))
    cases_by_id = {c["question_id"]: c for c in cases}

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "memory").mkdir(exist_ok=True)
    (out / "raw").mkdir(exist_ok=True)

    log_lock = threading.Lock()

    def log_fn(msg: str):
        line = f"[{time.strftime('%H:%M:%S')}] {msg}"
        with log_lock:
            with open(out / "run.log", "a", encoding="utf-8") as f:
                f.write(line + "\n")
            print(line, flush=True)

    plan_path = out / "sample_plan.json"
    if plan_path.exists():
        qids = json.loads(plan_path.read_text(encoding="utf-8"))["question_ids"]
        sample = [cases_by_id[q] for q in qids if q in cases_by_id]
    else:
        sample = build_sample(cases, args.limit, args.seed)
        save_json_atomic(plan_path, {
            "n": len(sample), "seed": args.seed, "limit": args.limit,
            "types": dict(Counter(c["question_type"] for c in sample)),
            "question_ids": [c["question_id"] for c in sample],
        })

    if args.score_only:
        score_dir(out, cases_by_id, log_fn)
        return 0

    config = {
        "benchmark": "LongMemEval", "split": "S (longmemeval_s_cleaned.json)",
        "data_sha256": __import__("hashlib").sha256(Path(args.data).read_bytes()).hexdigest(),
        "n_questions": len(sample), "seed": args.seed,
        "model_memory_qa": os.environ.get("LME_DOTS_MODEL", DOTS_MODEL), "thinking": "disabled (QA and raw)",
        "write": f"{EXTRACT_PRIMARY} JSON (fallback {EXTRACT_FALLBACK}) chunk_turns={CHUNK_TURNS} overlap={CHUNK_OVERLAP} -> link_evidence_to_events -> TemporalMemory (YoAi real schema/storage)",
        "qa": "fresh YoAiAgent on dots3-note-prev, only read-only memory_query, max_iters=10, model_timeout=90s",
        "raw": "full haystack with session dates + question_date directly in prompt, thinking disabled, max_tokens=2048",
        "judge": f"official get_anscheck_prompt + {JUDGE_MODEL} (fallback {JUDGE_FALLBACK})",
    }
    save_json_atomic(out / "config.json", config)
    log_fn(f"START n={len(sample)} modes={args.modes} out={out}")

    modes_order = [m.strip() for m in args.modes.split(",") if m.strip()]
    for mode in modes_order:
        if mode == "raw":
            sem = threading.Semaphore(args.raw_concurrency)
            todo = []
            for c in sample:
                p = out / "raw" / f"{c['question_id']}.json"
                if not p.exists():
                    todo.append(c)

            def _raw_wrap(c):
                with sem:
                    res = run_raw_one_sync(c)
                    save_json_atomic(out / "raw" / f"{c['question_id']}.json", res)
                    log_fn(f"[raw] {c['question_id']} secs={res['raw_secs']} ptok={(res.get('raw_usage') or {}).get('prompt_tokens')} hyp={res['hypothesis'][:60]!r} err={res['error'][:40]}")

            with ThreadPoolExecutor(max_workers=args.raw_concurrency) as pool:
                list(pool.map(_raw_wrap, todo))
            score_dir(out, cases_by_id, log_fn, modes=("raw",))
        elif mode == "memory":
            async def run_memory_all():
                case_sem = asyncio.Semaphore(args.case_concurrency)
                shared_chunk_sem = asyncio.Semaphore(args.write_concurrency)
                done_count = 0

                async def _one(c):
                    nonlocal done_count
                    qid = c["question_id"]
                    pred_path = out / "memory" / f"{qid}.json"
                    if not args.replay_only and pred_path.exists():
                        prev = json.loads(pred_path.read_text(encoding="utf-8"))
                        if not _is_qa_runtime_fail(prev.get("hypothesis", ""), prev.get("error", "")):
                            return
                    async with case_sem:
                        t0 = time.time()
                        if args.reuse_tmem_from:
                            tmem = TemporalMemory(Path(args.reuse_tmem_from) / "tmem" / f"{qid}.json")
                        else:
                            tmem = await replay_case(c, out, shared_chunk_sem, log_fn, profile=args.write_profile)
                        if args.replay_only:
                            done_count += 1
                            log_fn(f"[replay-only {done_count}] {qid} events={tmem.count()} secs={time.time()-t0:.1f}")
                            return
                        res = await run_memory_qa(c, tmem, out)
                        res["total_mem_secs"] = round(time.time() - t0, 2)
                        save_json_atomic(pred_path, res)
                        done_count += 1
                        log_fn(f"[memory {done_count}] {qid} ({c['question_type']}) secs={res['total_mem_secs']} tools={res['n_tool_calls']} hyp={res['hypothesis'][:70]!r}")

                await asyncio.gather(*[_one(c) for c in sample])

            asyncio.run(run_memory_all())
            if args.replay_only:
                log_fn("REPLAY ONLY DONE")
                return 0
            score_dir(out, cases_by_id, log_fn, modes=("memory", "raw"))

    score_dir(out, cases_by_id, log_fn)
    log_fn("ALL DONE")
    return 0


if __name__ == "__main__":
    sys.exit(main())
