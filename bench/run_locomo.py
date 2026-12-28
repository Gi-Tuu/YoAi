"""LoCoMo 官方长期对话记忆基准评测（0 裁判 token，本地规则 F1）。

严格口径说明：
- 数据源：snap-research/locomo 官方 data/locomo10.json（10 段长对话，cat 1~5）。
- 判分器：逐行对齐官方 task_eval/evaluation.py 的 normalize_answer / f1_score / f1 /
  eval_question_answering（PorterStemmer 词干 + Counter 交集 F1），0 裁判模型 token。
- cat5 采用官方 gpt_utils.py 二选一口径：(a)/(b) 固定种子洗牌，选项之一为
  'Not mentioned in the conversation'，选中该项（官方规则匹配 not mentioned）记 1，否则记 0。
- 输出同时给出 cat 1~4 标准总分（对齐官方非对抗题口径）与 cat 1~5 全量总分，绝不混算含糊。

两种模式：
- memory（YoAi 长期记忆模式）：按 session 分块顺序回放写入 remember_event（不保留对话上下文），
  回放结束后每题在全新干净上下文的 YoAiAgent 中仅凭只读 memory_query 检索回答（跨会话长期记忆）。
- raw（裸模型长上下文直读基线）：按官方 CONV_START_PROMPT + DATE/CONVERSATION 格式把对话原文
  直接放进模型上下文，按官方 QA_PROMPT 单题直接作答（不经 Agent 工具循环）。

用法：
  python bench/run_locomo.py --modes memory,raw --convs 10 --sample-per-conv 0 --tag night_v1 --workers 6
  # sample-per-conv=0 表示全量 QA；>0 表示每段按 cat 分层抽样 N 题（固定 seed 可复现）
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import re
import shutil
import string
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

# Windows 下所有子进程不弹黑窗
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
_orig_popen = subprocess.Popen.__init__


def _popen_no_win(self, *args, **kwargs):
    kwargs["creationflags"] = (kwargs.get("creationflags", 0) or 0) | _NO_WINDOW
    _orig_popen(self, *args, **kwargs)


subprocess.Popen.__init__ = _popen_no_win

# 防系统休眠（允许关屏，不阻止屏幕关闭）
try:
    import ctypes
    ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001)  # ES_CONTINUOUS | ES_SYSTEM_REQUIRED
except Exception:
    pass

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

_VENDOR = ROOT / "bench_data" / "_vendor"
if _VENDOR.is_dir():
    sys.path.insert(0, str(_VENDOR))
try:
    from nltk.stem import PorterStemmer
    _PS = PorterStemmer()
    STEMMER_MODE = "nltk.PorterStemmer (official exact)"
except Exception:  # pragma: no cover
    _PS = None
    STEMMER_MODE = "fallback no-stem"

import regex  # noqa: E402

from yoai.model_config import ModelConfig  # noqa: E402
from yoai.models.openai_compat_adapter import OpenAICompatAdapter  # noqa: E402
from yoai.models.gateway_provider import GatewayModelProvider  # noqa: E402
from yoai.agent import YoAiAgent  # noqa: E402
from yoai.temporal_memory import TemporalMemory, link_evidence_to_events  # noqa: E402
from yai_core import EventType  # noqa: E402
from yai_core.tools import ToolRegistry  # noqa: E402

REAL_DATA_DIR = Path(os.environ.get("YOAI_REAL_DATA_DIR", r"C:\Users\sheng\AppData\Roaming\com.yoai.desktop\data"))

# ============================ 官方判分函数（逐行对齐 evaluation.py） ============================

def normalize_answer(s: str) -> str:
    s = str(s).replace(",", "")

    def remove_articles(text: str) -> str:
        return regex.sub(r"\b(a|an|the|and)\b", " ", text)

    def white_space_fix(text: str) -> str:
        return " ".join(text.split())

    def remove_punc(text: str) -> str:
        exclude = set(string.punctuation)
        return "".join(ch for ch in text if ch not in exclude)

    return white_space_fix(remove_punc(remove_articles(s.lower())))


def f1_score(prediction: str, ground_truth: str) -> float:
    if _PS is not None:
        prediction_tokens = [_PS.stem(w) for w in normalize_answer(prediction).split()]
        ground_truth_tokens = [_PS.stem(w) for w in normalize_answer(ground_truth).split()]
    else:
        prediction_tokens = normalize_answer(prediction).split()
        ground_truth_tokens = normalize_answer(ground_truth).split()
    common = Counter(prediction_tokens) & Counter(ground_truth_tokens)
    num_same = sum(common.values())
    if num_same == 0:
        return 0.0
    precision = 1.0 * num_same / max(1, len(prediction_tokens))
    recall = 1.0 * num_same / max(1, len(ground_truth_tokens))
    return (2 * precision * recall) / (precision + recall)


def f1_multi(prediction: str, ground_truth: str) -> float:
    predictions = [p.strip() for p in str(prediction).split(",")]
    ground_truths = [g.strip() for g in str(ground_truth).split(",")]
    vals = []
    for gt in ground_truths:
        vals.append(max([f1_score(pred, gt) for pred in predictions] or [0.0]))
    return sum(vals) / max(1, len(vals))


def score_one(cat: int, pred: str, qa: dict) -> float:
    """与官方 eval_question_answering 的计分分支完全等价（cat5 输入已映射为选项文本）。"""
    pred = str(pred or "")
    if cat in (2, 3, 4):
        answer = str(qa.get("answer", ""))
        if cat == 3:
            answer = answer.split(";")[0].strip()
        return float(f1_score(pred, answer))
    if cat == 1:
        return float(f1_multi(pred, str(qa.get("answer", ""))))
    if cat == 5:
        return 1.0 if ("no information available" in pred.lower() or "not mentioned" in pred.lower()) else 0.0
    return 0.0


# ============================ 官方 prompt 与 cat5 选项构造 ============================

QA_PROMPT = (
    "Based on the above context, write an answer in the form of a short phrase for the "
    "following question. Answer with exact words from the context whenever possible.\n\n"
    "Question: {} Short answer:"
)
QA_PROMPT_CAT_5 = "Based on the above context, answer the following question.\n\nQuestion: {} Short answer:"
CONV_START_PROMPT = (
    "Below is a conversation between two people: {} and {}. The conversation takes place "
    "over multiple days and the date of each conversation is wriiten at the beginning of the conversation.\n\n"
)
NOT_MENTIONED = "Not mentioned in the conversation"


def build_qa_prompt_fields(qa: dict, q_idx: int, seed: int) -> tuple[str, str, str | None]:
    """返回 (question_for_prompt, gt_text_for_log, cat5_option_mapping_json_or_none)。

    cat5 返回的选择映射存进 pred_raw 后处理：官方 get_cat_5_answer 逻辑。
    """
    cat = int(qa["category"])
    q = qa["question"]
    if cat == 2:
        q = q + " Use DATE of CONVERSATION to answer with an approximate date."
        return q, str(qa.get("answer", "")), None
    if cat == 5:
        adv = str(qa.get("adversarial_answer", ""))
        rng = random.Random(seed * 1000003 + q_idx)
        if rng.random() < 0.5:
            q = f"{q} Select the correct answer: (a) {NOT_MENTIONED} (b) {adv}. "
            ans_map = {"a": NOT_MENTIONED, "b": adv}
        else:
            q = f"{q} Select the correct answer: (a) {adv} (b) {NOT_MENTIONED}. "
            ans_map = {"b": NOT_MENTIONED, "a": adv}
        return q, NOT_MENTIONED, json.dumps(ans_map)
    return q, str(qa.get("answer", "")), None


def map_cat5_output(raw_text: str, mapping_json: str | None) -> str:
    if not mapping_json:
        return str(raw_text or "").strip()
    mapping = json.loads(mapping_json)
    t = str(raw_text or "").strip()
    tl = t.lower()
    # 官方 get_cat_5_answer 处理单字母 / (a) 形式，并兼容直接复述选项文本的回答
    compact = re.sub(r"\s+", "", tl)
    if compact in ("a", "(a)", "a.", "optiona", "option(a)", "答案是a", "选a") or tl.startswith("(a)"):
        return mapping["a"]
    if compact in ("b", "(b)", "b.", "optionb", "option(b)", "答案是b", "选b") or tl.startswith("(b)"):
        return mapping["b"]
    # 直接回答里明确写了选项原文时取匹配项
    opt_a_txt = mapping["a"].lower()
    opt_b_txt = mapping["b"].lower()
    has_a = ("not mentioned" in tl and opt_a_txt == NOT_MENTIONED.lower()) or (opt_a_txt and opt_a_txt in tl)
    has_b = ("not mentioned" in tl and opt_b_txt == NOT_MENTIONED.lower()) or (opt_b_txt and opt_b_txt in tl)
    if has_a and not has_b:
        return mapping["a"]
    if has_b and not has_a:
        return mapping["b"]
    if len(t) <= 3:
        return mapping["a"] if "a" in tl else mapping["b"]
    return t


# ============================ 对话文本格式化（对齐官方） ============================

def session_numbers(conv: dict) -> list[int]:
    nums = []
    for k, v in conv.items():
        if k.startswith("session_") and not k.endswith("_date_time") and isinstance(v, list) and v:
            try:
                nums.append(int(k.split("_")[-1]))
            except ValueError:
                pass
    return sorted(set(nums))


def session_turn_text(d: dict) -> str:
    t = f"{d.get('speaker', '')} said, \"{d.get('text', '')}\""
    if "blip_caption" in d:
        t += f" and shared {d['blip_caption']}."
    return t


def speaker_names(conv: dict) -> list[str]:
    names: list[str] = []
    for s in session_numbers(conv):
        for d in conv[f"session_{s}"]:
            sp = str(d.get("speaker", "")).strip()
            if sp and sp not in names:
                names.append(sp)
    return names[:2] if len(names) >= 2 else (names or ["Speaker1", "Speaker2"])


def full_conversation_context(conv: dict, max_chars: int = 200000) -> str:
    """从最近 session 往前装（与官方 get_input_context 方向一致），总字符上限默认 20 万（充足）。"""
    sp = speaker_names(conv)
    start = CONV_START_PROMPT.format(sp[0], sp[1])
    nums = session_numbers(conv)
    tail_blocks: list[str] = []
    total = 0
    for i in nums[::-1]:
        dt = conv.get(f"session_{i}_date_time", "")
        body = "".join(session_turn_text(d) + "\n" for d in conv[f"session_{i}"])
        block = f"DATE: {dt}\nCONVERSATION:\n{body}\n"
        if total + len(block) > max_chars and tail_blocks:
            break
        tail_blocks.insert(0, block)
        total += len(block)
    return start + "".join(tail_blocks)


# ============================ 环境隔离与模型初始化 ============================

def prepare_model_env(tmp_cfg: Path) -> None:
    for fname in ("model_config.json", "search_config.json"):
        src = REAL_DATA_DIR / fname
        if src.exists():
            shutil.copy2(src, tmp_cfg / fname)
    mc_path = tmp_cfg / "model_config.json"
    if mc_path.exists():
        mc = json.loads(mc_path.read_text(encoding="utf-8"))
        if any(p.get("id") == "dots-official" for p in mc.get("providers", [])):
            mc["active_id"] = "dots-official"
            roles = mc.get("roles") or {}
            roles["main"] = "dots-official"
            mc["roles"] = roles
            mc_path.write_text(json.dumps(mc, ensure_ascii=False, indent=2), encoding="utf-8")
    ModelConfig(tmp_cfg).apply_to_env()
    # 确保 HTTP 客户端不读用户系统代理访问 Dots（本地 Clash 503 曾出现），适配器自行直连更稳
    os.environ.pop("HTTP_PROXY", None)
    os.environ.pop("HTTPS_PROXY", None)


# ============================ memory 模式：回放写入 + 跨会话检索回答 ============================

def _only_tools(agent: YoAiAgent, names: set[str]) -> None:
    reg = ToolRegistry()
    for s in agent.core.registry.all():
        if getattr(s, "name", "") in names:
            reg.register(s)
    agent.core.registry = reg
    if getattr(agent.core, "_loop", None) is not None:
        agent.core._loop.registry = reg


def _iso_from_dt(date_time: str) -> str:
    from datetime import datetime
    for fmt in ("%I:%M %p on %d %b, %Y", "%I:%M %p on %d %B, %Y", "%H:%M on %d %b, %Y"):
        try:
            return datetime.strptime(date_time.strip(), fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    m = re.search(r"(\d{1,2})\s+([A-Za-z]+),?\s+(\d{4})", date_time)
    if m:
        mon = m.group(2)[:3]
        try:
            dt = datetime.strptime(f"{m.group(1)} {mon} {m.group(3)}", "%d %b %Y")
            return dt.strftime("%Y-%m-%d")
        except ValueError:
            pass
    return "2023-05-01"


EXTRACT_PROMPT = """Below is an excerpt from a long conversation between {sp1} and {sp2} (chat date: {date_str}, ISO date {iso_date}).
Extract 10 to 16 concrete, specific facts from BOTH speakers and record them using the remember_event tool (prioritize concrete events, exact titles/names, places, numbers, dates, jobs, hobbies, plans and relationships; skip repeated praise and vague filler).

Record every distinct useful fact (do NOT merge separate events into one vague summary):
- PEOPLE, PROFILE & PREFERENCES: names, family members, jobs, hobbies, likes/dislikes, identity, possessions, plans and opinions.
- EVENTS & ACTIVITIES: what each person did, attended, watched, read, recommended, bought, cooked, researched, celebrated (who did what, with exact titles/nouns).
- NUMBERS & QUANTITIES: exact amounts, prices, counts, distances, durations, ages (keep exact numbers and units verbatim).
- TIMES & DATES: keep time expressions verbatim from the text (e.g. "last Friday", "in June", "the friday before 15 July 2023", "two weekends before 17 July").

Rules:
1. In "what", write the real speaker name ({sp1} or {sp2}) who the fact is about (not just "he"/"she"). Keep each "what" under 28 words using ORIGINAL wording/verbs and COMPLETE noun phrases (keep modifiers, titles, colors, names verbatim), and keep the original time expression words inside "what".
2. Set event_time to "{iso_date}" for every memory from this session (do not convert relative dates for event_time).
3. Give 1-3 specific lowercase English "topics" keywords (e.g. ["painting", "sunrise"]).
4. Call remember_event in parallel for all selected facts in your FIRST response. Do not write explanations or code.
5. After the first batch, CHECK the tool results: if any fact was NOT saved (rejected or skipped), rephrase ONLY those missing facts closer to the original dialogue wording (state past discussions/agreements as facts with their specific dates rather than "will/tomorrow" todo phrasing) and call remember_event again in the next turn. Never re-call facts that already succeeded. Once everything is saved (or after 2 retry rounds), reply only "Done" without calling tools again.

Conversation excerpt:
{transcript}"""


def build_chunks(conv: dict, chunk_turns: int = 22, overlap: int = 3) -> list[dict]:
    chunks: list[dict] = []
    sp = speaker_names(conv)
    for s in session_numbers(conv):
        turns = conv[f"session_{s}"]
        dt = conv.get(f"session_{s}_date_time", "")
        iso = _iso_from_dt(dt)
        if len(turns) <= chunk_turns:
            groups = [turns]
        else:
            groups = []
            step = max(1, chunk_turns - overlap)
            for start in range(0, len(turns), step):
                g = turns[start:start + chunk_turns]
                if groups and len(g) <= overlap + 2:
                    break
                groups.append(g)
                if start + chunk_turns >= len(turns):
                    break
        for gi, g in enumerate(groups):
            lines = [session_turn_text(d) for d in g]
            chunks.append({
                "session": s, "chunk_idx": gi, "date_str": dt, "iso_date": iso,
                "sp1": sp[0], "sp2": sp[1],
                "transcript": "\n".join(lines),
                "raw_turns": g,
            })
    return chunks


def _provider_config() -> dict[str, str] | None:
    if os.environ.get("LOCO_BASE_URL") and os.environ.get("LOCO_API_KEY") and os.environ.get("LOCO_MODEL"):
        return {
            "base_url": os.environ["LOCO_BASE_URL"],
            "api_key": os.environ["LOCO_API_KEY"],
            "model": os.environ["LOCO_MODEL"],
        }
    return None


class _RateLimitResilientProvider:
    """包住 GatewayModelProvider：在 provider 层吸收 429/5xx 瞬时限流/网络抖动，不打断 Core ReAct 循环。"""

    def __init__(self, inner, max_waits: int = 12):
        self._inner = inner
        self._max_waits = max_waits

    def __getattr__(self, name):
        return getattr(self._inner, name)

    @staticmethod
    def _is_retryable(exc: BaseException) -> bool:
        low = (str(getattr(exc, "status", "") or "") + " " + str(exc)).lower()
        if any(k in low for k in ("http_401", "http_402", "http_403", "lacks an active order", "invalid api key", "unauthorized")):
            return False
        return any(k in low for k in ("gateway_error_payload", "429", "too many", "rate", "http_5", "500", "502", "503", "504", "timeout", "timed out", "transport", "连接", "network"))

    def _unwrap_check(self, resp):
        # GatewayModelProvider 在网关 429/5xx 失败时返回 content="[模型网关错误] ..." 而非抛异常，
        # 必须在此识别并转为异常进入退避重试，避免 Core 把网关报错当终态结束任务。
        c = str(getattr(resp, "content", "") or "")
        if (not getattr(resp, "tool_calls", None)) and c.startswith("[模型网关错误]"):
            raise RuntimeError("gateway_error_payload: " + c[:120])
        return resp

    def chat(self, messages, tools=None, *, tier: str = "standard"):
        import random
        for w in range(self._max_waits + 1):
            try:
                return self._unwrap_check(self._inner.chat(messages, tools=tools, tier=tier))
            except Exception as exc:  # noqa: BLE001
                if w >= self._max_waits or not self._is_retryable(exc):
                    raise
                time.sleep(min(30.0, 8.0 * (w + 1)) + random.uniform(0.5, 2.5))

    async def achat(self, messages, tools=None, *, tier: str = "standard"):
        import asyncio
        import random
        for w in range(self._max_waits + 1):
            try:
                return self._unwrap_check(await self._inner.achat(messages, tools=tools, tier=tier))
            except Exception as exc:  # noqa: BLE001
                if w >= self._max_waits or not self._is_retryable(exc):
                    raise
                delay = min(30.0, 8.0 * (w + 1)) + random.uniform(0.5, 2.5)
                print(f"[locomo-retry] transient model error ({str(exc)[:90]}), retry {w + 1}/{self._max_waits} after {delay:.1f}s", flush=True)
                await asyncio.sleep(delay)


def _make_provider(temperature: float):
    os.environ["YOAI_STREAM"] = "0"
    adapter = OpenAICompatAdapter(
        temperature=temperature, transport_retries=5, timeout_s=90.0, provider_config=_provider_config(),
    )
    return _RateLimitResilientProvider(GatewayModelProvider(adapter, reask_on_stall=False))


async def _write_one_chunk(chunk: dict, idx: int, shadow_dir: Path, cfg_dir: Path, temperature: float = 0.1) -> dict:
    attempt_dir = shadow_dir / f"try_{idx}_{int(time.time()*1000)}"
    attempt_dir.mkdir(parents=True, exist_ok=True)
    tmem = TemporalMemory(attempt_dir / "chunk.json")
    data_dir = attempt_dir / "ctx"
    agent = YoAiAgent(
        model=_make_provider(temperature),
        data_dir=data_dir, temporal_memory=tmem,
        max_iters=10, model_timeout=240.0,
    )
    _only_tools(agent, {"remember_event"})
    prompt = EXTRACT_PROMPT.format(**chunk)
    tool_calls = 0
    err_parts: list[str] = []
    early_stopped = False
    try:
        async def _run():
            nonlocal tool_calls
            async for ev in agent.astream(prompt):
                if ev.type == EventType.TOOL_CALL:
                    tool_calls += 1
                elif ev.type == EventType.ERROR:
                    err_parts.append(str((ev.data or {}).get("error") or ev.data)[:140])
                elif ev.type == EventType.DONE:
                    d = ev.data or {}
                    if d.get("status") != "ok" and d.get("error"):
                        err_parts.append(str(d.get("error"))[:140])
        await asyncio.wait_for(_run(), timeout=320.0)
    except Exception as exc:  # noqa: BLE001
        err_parts.append(f"{type(exc).__name__}: {str(exc)[:200]}")
    events = list(tmem._events)
    err = "; ".join(dict.fromkeys(err_parts))[:240]
    return {
        "idx": idx, "events": events, "tool_calls": tool_calls, "count": len(events),
        "error": err, "early_stopped": early_stopped,
        "raw_turns": chunk.get("raw_turns", []), "date_str": chunk.get("date_str", ""),
    }


async def replay_conversation(
    sample: dict, work_dir: Path, cfg_dir: Path, write_concurrency: int, log_fn,
    chunk_turns: int = 22, overlap: int = 3,
) -> tuple[TemporalMemory, dict]:
    conv = sample["conversation"]
    sid = sample["sample_id"]
    chunks = build_chunks(conv, chunk_turns=chunk_turns, overlap=overlap)
    shadow_dir = work_dir / f"replay_{sid}"
    shadow_dir.mkdir(parents=True, exist_ok=True)
    main_tmem = TemporalMemory(work_dir / f"tmem_{sid}.json")
    sem = asyncio.Semaphore(write_concurrency)
    t0 = time.time()
    done_chunks = 0
    retried_ok = 0

    async def _wrap(i, ch):
        nonlocal done_chunks, retried_ok
        retries = 0
        async with sem:
            r = await _write_one_chunk(ch, i, shadow_dir, cfg_dir, temperature=0.1)
            while r["count"] == 0 and retries < 2:
                retries += 1
                await asyncio.sleep(4 * retries)
                r = await _write_one_chunk(ch, i, shadow_dir, cfg_dir, temperature=min(0.4, 0.1 + 0.1 * retries))
        if retries > 0 and r["count"] > 0:
            retried_ok += 1
        r["retries"] = retries
        done_chunks += 1
        if done_chunks % 10 == 0 or done_chunks == len(chunks):
            log_fn(f"[replay {sid}] chunks {done_chunks}/{len(chunks)} ({round(time.time()-t0, 1)}s, retried_ok={retried_ok})")
        return r

    results = await asyncio.gather(*[_wrap(i, ch) for i, ch in enumerate(chunks)])
    total_events = 0
    zero_chunks = 0
    err_chunks = 0
    linked_ev = 0
    for r in results:
        evs = link_evidence_to_events(r["events"], r.get("raw_turns", []), session_date=r.get("date_str", ""), max_chars=1080)
        for ev in evs:
            if ev.get("evidence"):
                linked_ev += 1
            main_tmem._events.append(ev)
        total_events += r["count"]
        if r["count"] == 0:
            zero_chunks += 1
        if r["count"] == 0 and r["error"]:
            err_chunks += 1
    main_tmem._save()
    shutil.rmtree(shadow_dir, ignore_errors=True)
    stats = {
        "chunks": len(chunks), "chunk_turns": chunk_turns, "overlap": overlap,
        "events_written": total_events, "events_with_evidence": linked_ev,
        "zero_write_chunks": zero_chunks, "error_chunks": err_chunks,
        "retried_ok_chunks": retried_ok,
        "replay_secs": round(time.time() - t0, 2),
    }
    return main_tmem, stats


MEM_QA_PROMPT = """You are answering a question about past conversations between {sp1} and {sp2} (from {first_date} to {last_date}) using ONLY your long-term memory. The full original dialogue is NOT in your current context.
Use the memory_query tool to retrieve relevant memories before answering. Useful modes:
- mode="related", topic="person name and key topic words", limit=8 (returns the most relevant events with original dialogue lines in "evidence")
- mode="summary", topic="topic keywords" (returns deduplicated matching events and count — useful for "how many / what types / list all")
- mode="events", start="YYYY-MM-DD", end="YYYY-MM-DD" (events in a date range)

In the returned items, "evidence" shows original dialogue lines prefixed by speaker name and [conversation date]. Combine that date with relative time words in the quotes (last Friday, last weekend, two weeks ago) to understand when it happened, and read the lines together for reasons and details.

Retrieval strategy (important):
- Call memory_query ONE call at a time (do NOT fire several parallel tool calls in one turn). Read each result fully, then decide the next step.
- If the question asks about a specific person, make sure the retrieved events are about THAT person (evidence lines start with speaker names).
- For list/all/types/items questions: if the first result has only one or two items, do one more focused query with a related verb or aspect (for example "got" vs "bought", or the specific activity) before answering.
- For shared/common questions between two people, query each person once and take the overlap.

Answer rules (follow strictly):
1. Write ONE concise answer phrase. Keep the exact key nouns/adjectives from the retrieved text (do not replace them with synonyms), but remove pronouns and possessives ("I", "my", "we", "she") and subject wrappers — give only the core answer phrase, not a full quoted sentence.
2. Output ONLY the answer phrase: NEVER add parentheses, brackets, explanations, or alternatives joined by "or". For yes/no questions, start with "Yes" or "No" and add at most a short 3-6 word confirmation phrase from the evidence.
3. For date/time questions: give ONLY a short time phrase with no "Around" and no explanation. If the original quote states a specific date (e.g. "5 July" or "in June"), output that date as given (e.g. "5 July 2023"). If the original quote uses a relative phrase anchored to the conversation date (e.g. "last Friday" said on 15 July 2023, or "last week" said on 27 June 2023), output that relative anchor form such as "Friday before 15 July 2023" or "week before 27 June 2023".
4. For "How many" questions, answer ONLY with an Arabic digit (like 2, 3, 4), never words like "Once" or "Twice", counting distinct occasions rather than photo descriptions.
5. When listing several items/types, use short noun phrases of 1-3 words each separated by commas (for example "figurines, shoes", "bowls, cup"), dropping colors, decorative details and clauses, without omitting distinct categories.

Question: {question}
Short answer:"""

_QA_RUNTIME_FAIL_MARKERS = (
    "未完成：本轮工具调用格式异常",
    "模型返回了未识别的工具调用文本",
    "已达到工具调用上限",
    "[模型网关错误]",
    "模型连续返回格式异常",
)


def _is_runtime_qa_failure(final: str, err: str) -> bool:
    """仅判定非语义的运行时/协议/空回复失败（绝不按 F1 高低决定是否重跑）。"""
    if err.strip():
        return True
    t = str(final or "").strip()
    if not t:
        return True
    low = t.lower()
    if any(m.lower() in low for m in _QA_RUNTIME_FAIL_MARKERS):
        return True
    return False


async def _run_qa_once(sample, tmem, prompt, qdir, max_iters: int = 8) -> tuple[str, list[str], str]:
    agent = YoAiAgent(
        model=_make_provider(0.0),
        data_dir=qdir, temporal_memory=tmem,
        max_iters=max_iters, model_timeout=240.0,
    )
    _only_tools(agent, {"memory_query"})
    final = ""
    tool_calls: list[str] = []
    err = ""
    try:
        async def _drive():
            nonlocal final
            async for ev in agent.astream(prompt):
                if ev.type == EventType.TOOL_CALL:
                    tool_calls.append(str((ev.data or {}).get("tool", "")))
                elif ev.type == EventType.DONE:
                    final = str((ev.data or {}).get("final_text") or final) or final
        await asyncio.wait_for(_drive(), timeout=240.0)
    except Exception as exc:  # noqa: BLE001
        err = f"{type(exc).__name__}: {str(exc)[:200]}"
    return final, tool_calls, err


async def _run_qa_agent(sample, tmem, qa, q_idx, work_dir, cfg_dir, seed, max_attempts: int = 3) -> dict:
    conv = sample["conversation"]
    sp = speaker_names(conv)
    nums = session_numbers(conv)
    first_dt = _iso_from_dt(conv.get(f"session_{nums[0]}_date_time", ""))
    last_dt = _iso_from_dt(conv.get(f"session_{nums[-1]}_date_time", ""))
    q_prompt, gt_log, map_json = build_qa_prompt_fields(qa, q_idx, seed)
    prompt = MEM_QA_PROMPT.format(
        sp1=sp[0], sp2=sp[1], first_date=first_dt, last_date=last_dt, question=q_prompt,
    )
    cat = int(qa["category"])
    if cat == 5:
        prompt += '\nChoose between the options (answer a, b, or the exact option text). If no related information exists in memory, choose "Not mentioned in the conversation".'

    t0 = time.time()
    attempts = 0
    retry_reasons: list[str] = []
    final, tool_calls, err = "", [], ""
    for attempt in range(1, max_attempts + 1):
        attempts = attempt
        qdir = work_dir / "qa_tmp" / f"{sample['sample_id']}_{q_idx}_a{attempt}_{threading.get_ident()}"
        qdir.mkdir(parents=True, exist_ok=True)
        try:
            final, tool_calls, err = await _run_qa_once(sample, tmem, prompt, qdir)
        finally:
            shutil.rmtree(qdir, ignore_errors=True)
        if not _is_runtime_qa_failure(final, err):
            break
        retry_reasons.append(err[:80] if err else (final[:60] or "empty_final"))
        if attempt < max_attempts:
            await asyncio.sleep(2.0 * attempt)

    pred = map_cat5_output(final, map_json) if cat == 5 else final.strip()
    sc = score_one(cat, pred, qa)
    return {
        "q_idx": q_idx, "sample_id": sample["sample_id"], "category": cat,
        "question": qa["question"], "ground_truth": qa.get("answer", qa.get("adversarial_answer", "")),
        "prediction": pred, "prediction_raw": final, "f1": round(sc, 4),
        "tool_calls": tool_calls, "secs": round(time.time() - t0, 2), "error": err,
        "attempts": attempts, "retry_reasons": retry_reasons,
        "evidence": qa.get("evidence", []),
    }


# ============================ raw 模式：裸模型全上下文直读 ============================

_RAW_ADAPTER_TLS = threading.local()


def run_raw_one(sample: dict, full_ctx: str, qa: dict, q_idx: int, seed: int) -> dict:
    q_prompt, _, map_json = build_qa_prompt_fields(qa, q_idx, seed)
    cat = int(qa["category"])
    qa_tpl = QA_PROMPT_CAT_5 if cat == 5 else QA_PROMPT
    query = full_ctx + "\n\n" + qa_tpl.format(q_prompt)
    t0 = time.time()
    final = ""
    err = ""
    os.environ["YOAI_STREAM"] = "0"
    pcfg = _provider_config()
    for attempt in range(10):
        try:
            ad = getattr(_RAW_ADAPTER_TLS, "adapter", None)
            if ad is None or getattr(ad, "_provider_config", None) != pcfg:
                ad = OpenAICompatAdapter(temperature=0.0, timeout_s=90, transport_retries=4, provider_config=pcfg)
                _RAW_ADAPTER_TLS.adapter = ad
            r = ad.send(message=query, max_tokens=4500)
            final = str(getattr(r, "text", "") or "").strip()
            if not final and (getattr(r, "meta", {}) or {}).get("truncated_reasoning"):
                r = ad.send(message=query, max_tokens=6500)
                final = str(getattr(r, "text", "") or "").strip()
            if final:
                err = ""
                break
            err = f"not_ok status={getattr(ad, 'last_status', '')} detail={str(getattr(r, 'detail', ''))[:80]}"
            time.sleep(min(45.0, 7.0 * (attempt + 1)))
        except Exception as exc:  # noqa: BLE001
            err = f"{type(exc).__name__}: {str(exc)[:200]}"
            time.sleep(min(45.0, 7.0 * (attempt + 1)))
    pred = map_cat5_output(final, map_json) if cat == 5 else final
    sc = score_one(cat, pred, qa)
    return {
        "q_idx": q_idx, "sample_id": sample["sample_id"], "category": cat,
        "question": qa["question"], "ground_truth": qa.get("answer", qa.get("adversarial_answer", "")),
        "prediction": pred, "prediction_raw": final, "f1": round(sc, 4),
        "tool_calls": [], "secs": round(time.time() - t0, 2), "error": err,
        "evidence": qa.get("evidence", []),
    }


# ============================ 样本抽样与汇总 ============================

def select_qas(sample: dict, sample_per_conv: int, seed: int) -> list[tuple[int, dict]]:
    qas = sample["qa"]
    indexed = list(enumerate(qas))
    if sample_per_conv <= 0 or sample_per_conv >= len(qas):
        return indexed
    # 按 category 分层抽样，保持题型比例，并保证每个非空题型至少 2 题（若题数够）
    rng = random.Random(seed)
    by_cat: dict[int, list[tuple[int, dict]]] = {}
    for item in indexed:
        by_cat.setdefault(int(item[1].get("category", 4)), []).append(item)
    total_all = len(indexed)
    chosen: list[tuple[int, dict]] = []
    quotas: dict[int, int] = {}
    for c, items in by_cat.items():
        q = max(1, round(sample_per_conv * len(items) / total_all))
        quotas[c] = min(len(items), q)
    # 调整配额精确等于 sample_per_conv
    while sum(quotas.values()) > sample_per_conv:
        cmax = max(quotas, key=lambda k: quotas[k])
        quotas[cmax] -= 1
    while sum(quotas.values()) < sample_per_conv:
        for c in sorted(by_cat):
            if quotas[c] < len(by_cat[c]):
                quotas[c] += 1
                if sum(quotas.values()) == sample_per_conv:
                    break
    for c, q in quotas.items():
        pool = list(by_cat[c])
        rng.shuffle(pool)
        chosen.extend(pool[:q])
    chosen.sort(key=lambda x: x[0])
    return chosen


def summarize_mode(rows: list[dict], meta: dict) -> dict:
    def _agg(items):
        if not items:
            return {"n": 0, "avg_f1": 0.0}
        return {"n": len(items), "avg_f1": round(sum(x["f1"] for x in items) / len(items), 4)}

    cats = {}
    for c in (1, 2, 3, 4, 5):
        cats[f"cat{c}"] = _agg([r for r in rows if r["category"] == c])
    c14 = [r for r in rows if r["category"] in (1, 2, 3, 4)]
    return {
        "meta": meta,
        "overall_all_cat1_5": _agg(rows),
        "overall_cat1_4": _agg(c14),
        "by_category": cats,
        "avg_secs": round(sum(r.get("secs", 0) for r in rows) / max(1, len(rows)), 2),
        "error_count": sum(1 for r in rows if r.get("error")),
        "rows": sorted(rows, key=lambda r: (r["sample_id"], r["q_idx"])),
    }


def compute_paired_summary(raw_rows: list[dict], mem_rows: list[dict]) -> dict:
    """严格按 (sample_id, q_idx) 交集对齐的配对对比，绝不用不同题目集合直接比。"""
    rmap = {(r["sample_id"], r["q_idx"]): r for r in raw_rows if r.get("q_idx", -1) >= 0}
    mmap = {(m["sample_id"], m["q_idx"]): m for m in mem_rows if m.get("q_idx", -1) >= 0}
    keys = sorted(set(rmap) & set(mmap))
    rp = [rmap[k] for k in keys]
    mp = [mmap[k] for k in keys]

    def _mean(xs: list[float]) -> float:
        return round(sum(xs) / max(1, len(xs)), 4)

    cats = {}
    for c in (1, 2, 3, 4, 5):
        rk = [r["f1"] for r in rp if r["category"] == c]
        mk = [m["f1"] for m in mp if m["category"] == c]
        cats[f"cat{c}"] = {"n": len(rk), "raw_f1": _mean(rk), "memory_f1": _mean(mk),
                           "delta": round(_mean(mk) - _mean(rk), 4)}
    wins_m = sum(1 for r, m in zip(rp, mp) if m["f1"] > r["f1"] + 1e-6)
    wins_r = sum(1 for r, m in zip(rp, mp) if r["f1"] > m["f1"] + 1e-6)
    ties = len(keys) - wins_m - wins_r
    return {
        "n_pairs": len(keys),
        "raw_cat1_4_f1": _mean([r["f1"] for r in rp if r["category"] in (1, 2, 3, 4)]),
        "memory_cat1_4_f1": _mean([m["f1"] for m in mp if m["category"] in (1, 2, 3, 4)]),
        "raw_cat1_5_f1": _mean([r["f1"] for r in rp]),
        "memory_cat1_5_f1": _mean([m["f1"] for m in mp]),
        "by_category": cats,
        "pair_wins": {"memory_better": wins_m, "raw_better": wins_r, "tie": ties},
        "avg_secs": {"raw": _mean([r.get("secs", 0) for r in rp]), "memory": _mean([m.get("secs", 0) for m in mp])},
    }


def save_json_atomic(path: Path, payload: dict, retries: int = 12) -> None:
    """Windows 安全原子写：独立 PID 临时文件 + PermissionError 指数退避重试（兼容外部只读监控句柄）。"""
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    data = json.dumps(payload, ensure_ascii=False, indent=2)
    for attempt in range(retries):
        try:
            tmp.write_text(data, encoding="utf-8")
            tmp.replace(path)
            return
        except PermissionError:
            time.sleep(0.05 * (2 ** min(attempt, 5)))
    try:
        tmp.unlink(missing_ok=True)
    except OSError:
        pass


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=str(ROOT / "bench_data" / "locomo10.json"))
    ap.add_argument("--modes", default="memory,raw")
    ap.add_argument("--convs", type=int, default=10, help="跑前 N 段对话（1~10）")
    ap.add_argument("--skip-convs", type=int, default=0, help="跳过前 N 段对话（配合 --convs 用于 held-out 子集评测）")
    ap.add_argument("--sample-per-conv", type=int, default=0, help="0=全量 QA；>0=每段分层抽样 N 题")
    ap.add_argument("--raw-sample-per-conv", type=int, default=-1, help="raw 基线每段抽样数（-1=与 sample-per-conv 一致；显式设 0=全量）")
    ap.add_argument("--tag", default="v1")
    ap.add_argument("--workers", type=int, default=5, help="QA 阶段并发")
    ap.add_argument("--write-concurrency", type=int, default=5, help="回放抽取并发")
    ap.add_argument("--seed", type=int, default=20261228)
    ap.add_argument("--max-minutes", type=float, default=100.0)
    ap.add_argument("--reuse-raw", default="", help="只读复用指定 raw.json 的题目集合与成绩（绝不重跑 raw、不改源文件）")
    ap.add_argument("--qid-plan-from", default="", help="只读指定 raw.json 的 (sample_id, q_idx) 题号集合用于抽题，但 raw/memory 均在本模型重跑")
    ap.add_argument("--chunk-turns", type=int, default=22, help="回放切块的最大对话轮数（小块提升细节密度）")
    ap.add_argument("--chunk-overlap", type=int, default=3, help="回放滑窗切块重叠轮数")
    args = ap.parse_args()

    _skip = max(0, min(9, args.skip_convs))
    _end = max(_skip + 1, min(10, _skip + args.convs))
    samples = json.loads(Path(args.data).read_text(encoding="utf-8"))[_skip:_end]
    out_dir = ROOT / "bench_results" / f"locomo_{args.tag}"
    out_dir.mkdir(parents=True, exist_ok=True)
    work_root = Path(tempfile.mkdtemp(prefix="yoai-locomo-work-"))
    tmp_cfg = Path(tempfile.mkdtemp(prefix="yoai-locomo-cfg-"))
    log_path = out_dir / "run.log"
    log_lock = threading.Lock()

    def log_fn(msg: str):
        line = f"[{time.strftime('%H:%M:%S')}] {msg}"
        with log_lock:
            print(line, flush=True)
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(line + "\n")

    prepare_model_env(tmp_cfg)
    modes = [m.strip() for m in args.modes.split(",") if m.strip() in ("memory", "raw")]
    meta = {
        "benchmark": "LoCoMo (snap-research/locomo, locomo10.json)",
        "model": (_provider_config() or {}).get("model") or os.environ.get("OPENAI_MODEL") or os.environ.get("YOAI_MODEL") or "dots3-note-prev",
        "stemmer": STEMMER_MODE,
        "scoring": "官方 task_eval/evaluation.py F1（PorterStemmer + Counter）0 裁判 token；cat5 官方二选一 not mentioned 规则",
        "convs": len(samples), "sample_per_conv": args.sample_per_conv, "seed": args.seed,
        "modes": modes, "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "max_minutes_budget": args.max_minutes,
    }
    log_fn(f"LoCoMo start meta={json.dumps({k: meta[k] for k in ('model','stemmer','convs','sample_per_conv','modes')}, ensure_ascii=False)}")

    deadline = time.time() + args.max_minutes * 60
    summary: dict = {"meta": meta}

    try:
        # 1) raw 模式（轻量纯文本并发，先跑快速出分）
        qid_plan: dict[str, set[int]] = {}
        if args.qid_plan_from:
            _plan_rows = json.loads(Path(args.qid_plan_from).read_text(encoding="utf-8")).get("rows", [])
            for _r in _plan_rows:
                if _r.get("q_idx", -1) >= 0:
                    qid_plan.setdefault(str(_r["sample_id"]), set()).add(int(_r["q_idx"]))
            log_fn(f"[plan] qid_plan loaded: {sum(len(v) for v in qid_plan.values())} qids across {len(qid_plan)} convs")

        def _plan_qas(s, n_sample):
            if qid_plan:
                allow = qid_plan.get(s["sample_id"], set())
                return [(qi, qa) for qi, qa in select_qas(s, 0, args.seed) if qi in allow]
            return select_qas(s, n_sample, args.seed)

        raw_done_map: dict[tuple[str, int], dict] = {}
        if args.reuse_raw:
            src_raw = Path(args.reuse_raw)
            prev_raw = json.loads(src_raw.read_text(encoding="utf-8"))
            prev_rows = list(prev_raw.get("rows", []))
            for r in prev_rows:
                raw_done_map[(r["sample_id"], r["q_idx"])] = r
            # 在本实验目录落一份 raw 只读副本用于严格配对汇总；源文件绝不动
            save_json_atomic(out_dir / "raw.json", prev_raw)
            summary["raw"] = summarize_mode(
                list(raw_done_map.values()),
                {**meta, "mode": "raw", "reused_from": str(src_raw)},
            )
            log_fn(f"[raw] 复用外部 raw.json 基线 rows={len(raw_done_map)} from={src_raw}（源文件只读）")
        if "raw" in modes:
            out_json = out_dir / "raw.json"
            raw_n = args.raw_sample_per_conv if args.raw_sample_per_conv >= 0 else args.sample_per_conv
            done_map: dict[tuple[str, int], dict] = raw_done_map
            if out_json.exists():
                prev = json.loads(out_json.read_text(encoding="utf-8"))
                for r in prev.get("rows", []):
                    if r.get("prediction") and not r.get("error"):
                        done_map[(r["sample_id"], r["q_idx"])] = r
            t_start = time.time()
            for s in samples:
                todo = [(qi, qa) for qi, qa in _plan_qas(s, raw_n)
                        if (s["sample_id"], qi) not in done_map]
                if not todo:
                    continue
                full_ctx = full_conversation_context(s["conversation"])
                with ThreadPoolExecutor(max_workers=args.workers) as ex:
                    fut_map = {ex.submit(run_raw_one, s, full_ctx, qa, qi, args.seed): qi for qi, qa in todo}
                    from concurrent.futures import as_completed
                    for idx_done, fut in enumerate(as_completed(fut_map), start=1):
                        qi = fut_map[fut]
                        qa_item = next(qa for qii, qa in todo if qii == qi)
                        try:
                            r = fut.result(timeout=5)
                        except Exception as exc:  # noqa: BLE001
                            r = {"q_idx": qi, "sample_id": s["sample_id"], "category": int(qa_item.get("category", 4)),
                                 "question": qa_item.get("question", ""), "ground_truth": qa_item.get("answer", ""),
                                 "prediction": "", "f1": 0.0, "secs": 0, "error": str(exc)[:150], "tool_calls": []}
                        done_map[(r["sample_id"], r["q_idx"])] = r
                        if idx_done % 10 == 0 or idx_done == len(todo):
                            save_json_atomic(out_json, summarize_mode(list(done_map.values()), meta))
                            rows_now = [x for x in done_map.values() if x["sample_id"] == s["sample_id"]]
                            acc = round(sum(x["f1"] for x in rows_now) / max(1, len(rows_now)), 4)
                            log_fn(f"[raw {s['sample_id']}] {idx_done}/{len(todo)} seg_f1={acc} total_done={len(done_map)} elapsed={round(time.time()-t_start,1)}s")
                save_json_atomic(out_json, summarize_mode(list(done_map.values()), meta))
                if time.time() > deadline:
                    log_fn("[raw] 达到时间预算停止后续段")
                    break
            summary["raw"] = summarize_mode(list(done_map.values()), {**meta, "mode": "raw", "actual_runtime_secs": round(time.time() - t_start, 1)})

        # 2) memory 模式（按样本逐段回放写入 + 全新上下文检索问答）
        if "memory" in modes:
            out_json = out_dir / "memory.json"
            done_rows: list[dict] = []
            replay_stats_all: dict[str, dict] = {}
            mem_meta_extra: dict = {}
            if out_json.exists():
                prev = json.loads(out_json.read_text(encoding="utf-8"))
                done_rows = [r for r in prev.get("rows", []) if not _is_runtime_qa_failure(r.get("prediction", ""), r.get("error", ""))]
                replay_stats_all = dict(prev.get("replay_stats") or {})
                mem_meta_extra = dict(prev.get("memory_extra") or {})
            t_start = time.time()
            for s in samples:
                sid = s["sample_id"]
                # 严格同题对齐 raw 已跑题目（raw_done_map 含本次/断点 raw.json 全部题目）
                align_qids = {qi for (s_id, qi) in raw_done_map.keys() if s_id == sid}
                if qid_plan:
                    allow_qids = qid_plan.get(sid, set()) or align_qids
                    todo = [(qi, qa) for qi, qa in select_qas(s, 0, args.seed)
                            if qi in allow_qids
                            and not any(r["sample_id"] == sid and r["q_idx"] == qi for r in done_rows)]
                elif align_qids:
                    todo = [(qi, qa) for qi, qa in select_qas(s, 0, args.seed)
                            if qi in align_qids
                            and not any(r["sample_id"] == sid and r["q_idx"] == qi for r in done_rows)]
                else:
                    todo = [(qi, qa) for qi, qa in select_qas(s, args.sample_per_conv, args.seed)
                            if not any(r["sample_id"] == sid and r["q_idx"] == qi for r in done_rows)]
                s_dir = work_root / sid
                s_dir.mkdir(parents=True, exist_ok=True)
                snap_path = out_dir / f"tmem_{sid}.json"
                if snap_path.exists() and snap_path.stat().st_size > 100:
                    tmem = TemporalMemory(snap_path)
                    if sid not in replay_stats_all:
                        replay_stats_all[sid] = {"reused_snapshot": True, "events_loaded": tmem.count()}
                    log_fn(f"[mem {sid}] 复用断点记忆库 events={tmem.count()}")
                else:
                    rloop = asyncio.new_event_loop()
                    asyncio.set_event_loop(rloop)
                    try:
                        tmem, rstats = rloop.run_until_complete(
                            replay_conversation(
                                s, s_dir, tmp_cfg, args.write_concurrency, log_fn,
                                chunk_turns=args.chunk_turns, overlap=args.chunk_overlap,
                            )
                        )
                    finally:
                        asyncio.set_event_loop(None)
                    # 把回放好的记忆库快照立即持久化到结果目录（同时存 stats 支持断点复用）
                    shutil.copy2(tmem.path, snap_path)
                    (out_dir / f"tmem_{sid}_stats.json").write_text(json.dumps(rstats, ensure_ascii=False, indent=2), encoding="utf-8")
                    rstats["events_per_replay_chunk"] = round(rstats["events_written"] / max(1, rstats["chunks"]), 2)
                    replay_stats_all[sid] = rstats
                    log_fn(f"[mem {sid}] 回放完成 stats={json.dumps(rstats, ensure_ascii=False)}")
                save_json_atomic(out_json, {**summarize_mode(done_rows, {**meta, "mode": "memory", **mem_meta_extra}), "replay_stats": replay_stats_all})

                if todo and time.time() < deadline:
                    loop = asyncio.new_event_loop()
                    asyncio.set_event_loop(loop)
                    sem = asyncio.Semaphore(args.workers)
                    try:
                        async def _qwrap(qi, qa):
                            async with sem:
                                return await _run_qa_agent(s, tmem, qa, qi, s_dir, tmp_cfg, args.seed)

                        async def _qbatch():
                            futs = [asyncio.create_task(_qwrap(qi, qa)) for qi, qa in todo]
                            out = []
                            for fut in asyncio.as_completed(futs):
                                try:
                                    r = await fut
                                except Exception as exc:  # noqa: BLE001
                                    r = {"sample_id": sid, "q_idx": -1, "category": 4, "question": "", "ground_truth": "",
                                         "prediction": "", "f1": 0.0, "tool_calls": [], "secs": 0, "error": str(exc)[:150]}
                                out.append(r)
                                done_rows.append(r)
                                if len(out) % 10 == 0 or len(out) == len(todo):
                                    try:
                                        cur_rows = [x for x in done_rows if x["sample_id"] == sid and x.get("q_idx", -1) >= 0]
                                        f1_now = round(sum(x["f1"] for x in cur_rows) / max(1, len(cur_rows)), 4)
                                        payload = summarize_mode(done_rows, {**meta, "mode": "memory", **mem_meta_extra})
                                        payload["replay_stats"] = replay_stats_all
                                        save_json_atomic(out_json, payload)
                                        raw_disk = out_dir / "raw.json"
                                        rrows = json.loads(raw_disk.read_text(encoding="utf-8")).get("rows", []) if raw_disk.exists() else []
                                        save_json_atomic(out_dir / "paired_comparison.json", compute_paired_summary(rrows, done_rows))
                                        log_fn(f"[mem {sid}] QA {len(out)}/{len(todo)} partial_f1={f1_now} zero_tool={sum(1 for x in cur_rows if not x.get('tool_calls'))}")
                                    except Exception as ckpt_exc:  # noqa: BLE001
                                        log_fn(f"[mem {sid}] checkpoint 写盘跳过(不影响题目进度): {type(ckpt_exc).__name__}")
                            return out

                        loop.run_until_complete(_qbatch())
                    finally:
                        asyncio.set_event_loop(None)
                save_json_atomic(out_json, {**summarize_mode(done_rows, {**meta, "mode": "memory", **mem_meta_extra}), "replay_stats": replay_stats_all})
                raw_disk = out_dir / "raw.json"
                rrows = json.loads(raw_disk.read_text(encoding="utf-8")).get("rows", []) if raw_disk.exists() else []
                save_json_atomic(out_dir / "paired_comparison.json", compute_paired_summary(rrows, done_rows))
                if time.time() > deadline:
                    log_fn("[mem] 达到时间预算，停止后续段")
                    break
            summary["memory"] = json.loads(out_json.read_text(encoding="utf-8")) if out_json.exists() else summarize_mode([], {**meta, "mode": "memory"})

        # 顶层对比摘要（严格同题配对 + 各自全集）
        raw_rows_all = list(raw_done_map.values())
        raw_json_path = out_dir / "raw.json"
        if raw_json_path.exists():
            try:
                raw_rows_all = json.loads(raw_json_path.read_text(encoding="utf-8")).get("rows", raw_rows_all)
            except Exception:
                pass
        mem_rows_all: list[dict] = []
        mem_json_path = out_dir / "memory.json"
        if mem_json_path.exists():
            try:
                mem_rows_all = json.loads(mem_json_path.read_text(encoding="utf-8")).get("rows", [])
            except Exception:
                pass
        paired = compute_paired_summary(raw_rows_all, mem_rows_all)
        brief = {"meta": meta, "paired_same_questions": paired, "comparison": {}}
        save_json_atomic(out_dir / "paired_comparison.json", paired)
        if raw_rows_all:
            r_all = summarize_mode(raw_rows_all, meta)
            brief["comparison"]["raw_context_all_completed"] = {
                "n": len(raw_rows_all),
                "cat1_4_f1": r_all["overall_cat1_4"]["avg_f1"], "cat1_5_f1": r_all["overall_all_cat1_5"]["avg_f1"],
                "by_category": {k: v["avg_f1"] for k, v in r_all["by_category"].items()},
            }
        if mem_rows_all:
            m_all = summarize_mode(mem_rows_all, meta)
            brief["comparison"]["yoai_memory_all_completed"] = {
                "n": len(mem_rows_all),
                "cat1_4_f1": m_all["overall_cat1_4"]["avg_f1"], "cat1_5_f1": m_all["overall_all_cat1_5"]["avg_f1"],
                "by_category": {k: v["avg_f1"] for k, v in m_all["by_category"].items()},
            }
        save_json_atomic(out_dir / "summary.json", brief)
        log_fn("FINAL PAIRED COMPARISON " + json.dumps(paired, ensure_ascii=False))
    finally:
        shutil.rmtree(tmp_cfg, ignore_errors=True)
        # work_root 下的临时 session ctx 清理，避免残留大量临时文件（tmem 快照已拷到 out_dir）
        shutil.rmtree(work_root, ignore_errors=True)
    return 0


if __name__ == "__main__":
    _rc = main()
    sys.stdout.flush()
    sys.stderr.flush()
    # 避免 Agent 内部后台非 daemon 线程阻塞 Python 解释器退出阶段（结果均已原子落盘）
    os._exit(int(_rc or 0))
