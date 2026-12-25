#!/usr/bin/env python3
"""BFCL v3 公开子集正式对标评测（官方数据 + 官方 AST / relevance 判分，0 LLM judge token）。

口径说明（诚实边界）：
1. 数据来自 HuggingFace `gorilla-llm/Berkeley-Function-Calling-Leaderboard`（Apache-2.0）的
   公开 BFCL_v3 JSON 文件；官方总榜 v4 不对非提交平台开放完整数据，因此本结果属于
   「BFCL v3 公开子集本地实测」，可与相同子集抽样口径的结果对比，不直接等同于官方总榜分数。
2. AST 判分逐字调用 Gorilla 官方 `bfcl_eval/eval_checker/ast_eval/ast_checker.py` 的
   `ast_checker`；relevance / irrelevance 判分逐字对应官方 `eval_runner.py` 的
   `_evaluate_single_relevance_entry`（irrelevance: 无函数调用为通过；relevance: 有非空
   函数调用为通过，不校验具体参数）。全程无需 LLM judge。
3. 函数名含 `.`（如 `math.hypot`）时，与官方 OpenAI handler 一致替换为 `_` 发送给模型
   （OpenAI tool name 正则限制），判分时设置 `underscore_to_dot=True` 由官方 checker 对齐。
   为免导入官方 `model_config.py` 连带 40+ 厂商模型 SDK 依赖，仅在 `sys.modules` 注入一个
   只含 `MODEL_CONFIG_MAPPING[model].underscore_to_dot=True` 的轻量模块，官方判分文件不改一字。
4. 对比两种模式（同一批题目、同一 system prompt、同一工具 schema）：
   - `raw`：直接 HTTP POST `/chat/completions` 裸模型调用，仅取原生 `tool_calls`。
   - `yoai`：走 YoAi `GatewayModelProvider.achat`（开启出厂默认的 schema 清洗、上下文治理、
     空响应重试、stall 过渡语自动追问），衡量 YoAi harness 单轮工具决策增益。
5. 网关限流（HTTP 429）/ 5xx / 超时 / 连接错误属于基础设施故障，统一指数退避重试；仍失败
   的题标记 `infra_failed=True` 并**从准确率分母中剔除**单独报告，避免把网关抖动算成模型答错。

用法：
  python bench/run_bfcl_public.py --categories simple_python,multiple,parallel,live_irrelevance,live_relevance \
      --limit 12 --modes raw,yoai --tag sample12
  python bench/run_bfcl_public.py --self-test
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import sys
import time
import types
import urllib.error
import urllib.request
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

BFCL_HOME = ROOT / "bench_results" / "bfcl_official"
DATA_DIR = BFCL_HOME / "data"
RESULTS_DIR = ROOT / "bench_results"

GH_RAW = "https://raw.githubusercontent.com/ShishirPatil/gorilla/main/berkeley-function-call-leaderboard"
HF_RESOLVE = "https://huggingface.co/datasets/gorilla-llm/Berkeley-Function-Calling-Leaderboard/resolve/main"

# 官方类别名 -> HF v3 数据文件名后缀（None 表示该类别无需 possible_answer）
CATEGORIES: dict[str, tuple[str, str | None]] = {
    "simple_python": ("BFCL_v3_simple.json", "BFCL_v3_simple.json"),
    "multiple": ("BFCL_v3_multiple.json", "BFCL_v3_multiple.json"),
    "parallel": ("BFCL_v3_parallel.json", "BFCL_v3_parallel.json"),
    "parallel_multiple": ("BFCL_v3_parallel_multiple.json", "BFCL_v3_parallel_multiple.json"),
    "live_simple": ("BFCL_v3_live_simple.json", "BFCL_v3_live_simple.json"),
    "live_multiple": ("BFCL_v3_live_multiple.json", "BFCL_v3_live_multiple.json"),
    "live_irrelevance": ("BFCL_v3_live_irrelevance.json", None),
    "live_relevance": ("BFCL_v3_live_relevance.json", None),
}

OFFICIAL_PY_FILES = [
    "bfcl_eval/__init__.py",
    "bfcl_eval/eval_checker/__init__.py",
    "bfcl_eval/eval_checker/ast_eval/__init__.py",
    "bfcl_eval/eval_checker/ast_eval/ast_checker.py",
    "bfcl_eval/eval_checker/ast_eval/type_convertor/__init__.py",
    "bfcl_eval/eval_checker/ast_eval/type_convertor/java_type_converter.py",
    "bfcl_eval/eval_checker/ast_eval/type_convertor/js_type_converter.py",
    "bfcl_eval/constants/__init__.py",
    "bfcl_eval/constants/enums.py",
    "bfcl_eval/constants/type_mappings.py",
]

# 与官方 FC 模式一致的中性单轮系统提示（raw 与 yoai 两模式完全相同，不做偏向性修饰）
SYSTEM_PROMPT = (
    "You are an expert in composing functions. Given the user's request and the available tools, "
    "make one or more function/tool calls to fulfill the request if applicable. "
    "If none of the available tools can be used, or required parameters are missing, "
    "respond directly in plain text without calling a tool. "
    "Only invoke tools that are relevant to the user's request."
)


class InfraError(RuntimeError):
    """网关 429 / 5xx / 超时 / 连接失败等基础设施错误（区别于模型答错）。"""


def _download_retry(url: str, dest: Path, retries: int = 5) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    allow_empty = url.endswith("__init__.py")
    if dest.exists() and (allow_empty or dest.stat().st_size > 0):
        return
    last_err: Exception | None = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "YoAi-BFCL-Bench"})
            with urllib.request.urlopen(req, timeout=60) as resp:
                content = resp.read()
            if content or allow_empty:
                dest.write_bytes(content)
                return
            last_err = RuntimeError("downloaded 0 bytes")
        except Exception as exc:  # noqa: BLE001
            last_err = exc
        time.sleep(2 * (i + 1))
    raise RuntimeError(f"下载失败 {url}: {last_err}")


def ensure_assets(categories: list[str]) -> None:
    for rel in OFFICIAL_PY_FILES:
        _download_retry(f"{GH_RAW}/{rel}", BFCL_HOME / rel)
    for cat in categories:
        data_file, pa_file = CATEGORIES[cat]
        _download_retry(f"{HF_RESOLVE}/{data_file}", DATA_DIR / data_file)
        if pa_file:
            _download_retry(f"{HF_RESOLVE}/possible_answer/{pa_file}", DATA_DIR / "possible_answer" / pa_file)


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


_ast_checker = None
_Language = None


def get_checker():
    global _ast_checker, _Language
    if _ast_checker is None:
        sys.path.insert(0, str(BFCL_HOME))
        # 仅 stub model_config 映射，避免官方 model_config.py 导入 40+ 厂商 handler 依赖
        mc = types.ModuleType("bfcl_eval.constants.model_config")
        mc.MODEL_CONFIG_MAPPING = defaultdict(lambda: SimpleNamespace(underscore_to_dot=True))
        sys.modules["bfcl_eval.constants.model_config"] = mc
        from bfcl_eval.eval_checker.ast_eval.ast_checker import ast_checker
        from bfcl_eval.constants.enums import Language
        _ast_checker = ast_checker
        _Language = Language
    return _ast_checker, _Language


def convert_param_schema(node: Any) -> Any:
    """把 BFCL schema 的 `type: dict` 等转成 OpenAI 标准 JSON Schema（`object`）。"""
    if isinstance(node, dict):
        out = {}
        for k, v in node.items():
            if k == "type" and isinstance(v, str):
                tmap = {"dict": "object", "float": "number"}
                out[k] = tmap.get(v, v)
            else:
                out[k] = convert_param_schema(v)
        return out
    if isinstance(node, list):
        return [convert_param_schema(x) for x in node]
    return node


def row_to_tools(row: dict[str, Any]) -> list[dict[str, Any]]:
    tools = []
    for f in row.get("function", []):
        params = dict(f.get("parameters") or {})
        params.setdefault("type", "dict")
        params.setdefault("properties", {})
        params.setdefault("required", [])
        tools.append({
            "type": "function",
            "function": {
                "name": str(f["name"]).replace(".", "_"),
                "description": str(f.get("description", "")),
                "parameters": convert_param_schema(params),
            },
        })
    return tools


def row_to_messages(row: dict[str, Any]) -> list[dict[str, Any]]:
    q = row["question"]
    turns = q[0] if q and isinstance(q[0], list) else q
    msgs: list[dict[str, Any]] = [{"role": "system", "content": SYSTEM_PROMPT}]
    for m in turns:
        if isinstance(m, dict) and m.get("role") in ("user", "system", "assistant"):
            if m["role"] == "system":
                continue  # 统一走我们的 SYSTEM_PROMPT，避免题目自带 system 差异
            msgs.append({"role": m["role"], "content": str(m.get("content", ""))})
    if len(msgs) == 1:
        msgs.append({"role": "user", "content": str(q)})
    return msgs


def load_possible_answers(categories: list[str]) -> dict[str, Any]:
    pa: dict[str, Any] = {}
    for cat in categories:
        _, pa_file = CATEGORIES[cat]
        if not pa_file:
            continue
        for entry in load_jsonl(DATA_DIR / "possible_answer" / pa_file):
            pa[entry["id"]] = entry["ground_truth"]
    return pa


def score_calls(cat: str, row: dict[str, Any], ground: Any, calls: list[tuple[str, dict]]) -> tuple[bool, list[str]]:
    """calls: [(model_tool_name, args_dict), ...]，严格按官方规则判分。"""
    mo: list[dict[str, Any]] = []
    for name, args in calls:
        # arguments 非 dict（模型给了非对象参数）视为不可解码调用，该元素置 None 触发类型判错
        mo.append({name: args if isinstance(args, dict) else {"__invalid_args__": args}})

    if "irrelevance" in cat:
        # 官方 _evaluate_single_relevance_entry: contain_func_call 非空才算函数调用
        ok = len(calls) == 0
        return ok, ([] if ok else ["调用了无关工具: " + ", ".join(n for n, _ in calls)])
    if "relevance" in cat:
        ok = len(calls) > 0
        return ok, ([] if ok else ["应调用相关工具但输出纯文本未调用"])
    if not ground:
        # 防御性处理：ground_truth 为空列表表示允许不调用
        return (len(calls) == 0), ([] if not calls else ["本题期望不调用但调用了工具"])

    ast_checker, Language = get_checker()
    ground_dicts = [g for g in ground if isinstance(g, dict)]
    if not ground_dicts:
        return False, [f"非标准 ground_truth 结构: {str(ground)[:80]}"]
    try:
        res = ast_checker(row["function"], mo, ground, Language.PYTHON, cat, "yoai/bench")
        if isinstance(res, dict):
            return bool(res.get("valid")), [str(e)[:200] for e in (res.get("error") or [])][:3]
        return bool(res), []
    except Exception as exc:  # noqa: BLE001 - 例如模型幻觉了 tools 里不存在的函数名
        return False, [f"官方判分器拒绝（含未知函数名或参数异常）: {type(exc).__name__}: {exc}"]


# ---------------- 模型调用 ----------------

def load_model_cfg() -> dict[str, Any]:
    cfg_path = Path(os.environ["APPDATA"]) / "com.yoai.desktop" / "data" / "model_config.json"
    return json.loads(cfg_path.read_text(encoding="utf-8"))


class RawRunner:
    """裸模型直调：原生 OpenAI 兼容 tool_calls，不走 YoAi 清洗/重问。"""

    def __init__(self) -> None:
        self.cfg = load_model_cfg()
        self.base = str(self.cfg["base_url"]).rstrip("/")
        self.key = self.cfg["api_key"]
        self.model = self.cfg["model"]

    def run_once(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "tool_choice": "auto",
            "stream": False,
            "max_tokens": 2048,
        }
        if tools:
            body["tools"] = tools
        req = urllib.request.Request(
            self.base + "/chat/completions",
            data=json.dumps(body).encode("utf-8"),
            headers={"Authorization": "Bearer " + self.key, "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:200]
            raise InfraError(f"HTTP {exc.code}: {detail}") from exc
        except Exception as exc:  # noqa: BLE001
            raise InfraError(f"{type(exc).__name__}: {exc}") from exc

        choices = data.get("choices") or []
        msg = (choices[0].get("message") or {}) if choices else {}
        calls: list[tuple[str, Any]] = []
        for tc in msg.get("tool_calls") or []:
            fn = tc.get("function") or {}
            raw_args = fn.get("arguments") or "{}"
            if isinstance(raw_args, str):
                try:
                    parsed = json.loads(raw_args)
                except json.JSONDecodeError:
                    parsed = {"__raw_unparsed__": raw_args[:200]}
            else:
                parsed = raw_args
            calls.append((str(fn.get("name") or ""), parsed))
        usage = data.get("usage") or {}
        return {
            "calls": calls,
            "content": msg.get("content") or "",
            "prompt_tokens": int(usage.get("prompt_tokens") or 0),
            "completion_tokens": int(usage.get("completion_tokens") or 0),
            "total_tokens": int(usage.get("total_tokens") or 0),
            "model_requests": 1,
        }


class YoAiRunner:
    """YoAi harness：走 GatewayModelProvider 单轮工具决策（含出厂默认治理/stall追问/空响应重试）。"""

    def __init__(self) -> None:
        self._provider = None

    def _get_provider(self):
        if self._provider is None:
            from yoai.models.gateway_provider import GatewayModelProvider
            from yoai.models.openai_compat_adapter import OpenAICompatAdapter
            # 显式绑定桌面端 model_config.json，避免默认去读 Core/.env（星火等其他渠道）导致两模式模型不一致
            cfg = load_model_cfg()
            provider_config = {
                "base_url": cfg["base_url"],
                "api_key": cfg["api_key"],
                "model": cfg["model"],
            }
            adapter = OpenAICompatAdapter(
                timeout_s=120, max_tokens=2048, provider_config=provider_config,
            )
            self._provider = GatewayModelProvider(adapter, reask_on_stall=True)
        return self._provider

    def run_once(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> dict[str, Any]:
        provider = self._get_provider()
        t0_prompt = provider.total_usage["prompt_tokens"]
        t0_completion = provider.total_usage["completion_tokens"]
        t0_total = provider.total_usage["total_tokens"]
        calls_before = provider.calls

        async def _go():
            return await provider.achat(messages, tools)

        resp = asyncio.run(_go())
        if provider.last_error:
            raise InfraError(str(provider.last_error))
        # 若返回文本本身带有 [模型网关错误] 前缀且没有工具调用，也判基础设施故障
        if not resp.tool_calls and str(resp.content or "").startswith("[模型网关错误]"):
            raise InfraError(str(resp.content)[:200])

        calls = [(tc.name, tc.arguments) for tc in (resp.tool_calls or [])]
        return {
            "calls": calls,
            "content": str(resp.content or ""),
            "prompt_tokens": provider.total_usage["prompt_tokens"] - t0_prompt,
            "completion_tokens": provider.total_usage["completion_tokens"] - t0_completion,
            "total_tokens": provider.total_usage["total_tokens"] - t0_total,
            "model_requests": max(1, provider.calls - calls_before),
        }


def run_with_retry(runner, messages, tools, max_attempts: int = 5) -> tuple[dict[str, Any] | None, str]:
    backoffs = [15, 30, 60, 120, 180]
    last_err = ""
    for attempt in range(max_attempts):
        try:
            return runner.run_once(messages, tools), ""
        except InfraError as exc:
            last_err = str(exc)[:250]
            wait = backoffs[min(attempt, len(backoffs) - 1)]
            print(f"    [infra retry {attempt + 1}/{max_attempts}] {last_err} -> sleep {wait}s", flush=True)
            time.sleep(wait)
        except Exception as exc:  # noqa: BLE001
            last_err = f"{type(exc).__name__}: {exc}"[:250]
            time.sleep(backoffs[min(attempt, len(backoffs) - 1)])
    return None, last_err


# ---------------- 自校准 ----------------

def _unwrap_param(v: Any) -> Any:
    if not isinstance(v, list):
        return v
    non_empty = [x for x in v if x != ""]
    if not non_empty:
        return None
    return _unwrap_val(non_empty[0])


def _unwrap_val(val: Any) -> Any:
    if isinstance(val, dict):
        out = {}
        for k, vv in val.items():
            u = _unwrap_param(vv)
            if u is not None:
                out[k] = u
        return out
    if isinstance(val, list):
        return [(_unwrap_val(x)) for x in val]
    return val


def self_test(categories: list[str]) -> dict[str, Any]:
    ensure_assets(categories)
    pa = load_possible_answers(categories)
    report: dict[str, Any] = {}
    for cat in categories:
        if cat in ("live_irrelevance", "live_relevance"):
            # 判分规则自检：空调用过 irrelevance、非空过 relevance
            row = load_jsonl(DATA_DIR / CATEGORIES[cat][0])[0]
            ok1, _ = score_calls(cat, row, None, [])
            ok2, _ = score_calls(cat, row, None, [("dummy", {})])
            report[cat] = {"relevance_rule_check": bool(ok1 and ok2)}
            continue
        rows = load_jsonl(DATA_DIR / CATEGORIES[cat][0])
        ok, total = 0, 0
        for r in rows:
            ground = pa.get(r["id"]) or []
            mo_calls: list[tuple[str, dict]] = []
            for item in ground:
                if not isinstance(item, dict):
                    continue
                for fn, params in item.items():
                    if isinstance(params, dict):
                        mo_calls.append((fn.replace(".", "_"), _unwrap_val(params)))
            passed, _ = score_calls(cat, r, ground, mo_calls)
            total += 1
            if passed:
                ok += 1
        report[cat] = {"ground_truth_self_check": f"{ok}/{total}", "rate": round(ok / total, 4) if total else None}
        print(f"[self-test] {cat}: {ok}/{total} = {report[cat]['rate']:.2%}", flush=True)
    return report


def sample_rows(categories: list[str], limit: int, seed: int) -> dict[str, list[dict[str, Any]]]:
    out = {}
    for idx, cat in enumerate(categories):
        rows = load_jsonl(DATA_DIR / CATEGORIES[cat][0])
        rng = random.Random(seed + idx * 7919)
        n = min(limit, len(rows))
        out[cat] = rng.sample(rows, n)
    return out


def summarize(details: list[dict[str, Any]], categories: list[str], modes: list[str]) -> dict[str, Any]:
    summary: dict[str, Any] = {}
    for mode in modes:
        summary[mode] = {"by_category": {}}
        all_pass, all_scored, all_infra, all_tokens, all_reqs = 0, 0, 0, 0, 0
        for cat in categories:
            items = [d for d in details if d["mode"] == mode and d["category"] == cat]
            scored = [d for d in items if not d["infra_failed"]]
            p = sum(1 for d in scored if d["pass"])
            summary[mode]["by_category"][cat] = {
                "passed": p, "scored": len(scored), "infra_failed": len(items) - len(scored),
                "accuracy": round(p / len(scored), 4) if scored else None,
                "avg_tokens": round(sum(d["total_tokens"] for d in scored) / len(scored), 1) if scored else 0,
            }
            all_pass += p
            all_scored += len(scored)
            all_infra += len(items) - len(scored)
            all_tokens += sum(d["total_tokens"] for d in scored)
            all_reqs += sum(d["model_requests"] for d in scored)
        summary[mode]["overall"] = {
            "passed": all_pass, "scored": all_scored, "infra_failed": all_infra,
            "accuracy": round(all_pass / all_scored, 4) if all_scored else None,
            "avg_tokens_per_scored": round(all_tokens / all_scored, 1) if all_scored else 0,
            "total_model_requests": all_reqs,
        }
    return summary


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--categories", default="simple_python,multiple,parallel,live_irrelevance,live_relevance")
    ap.add_argument("--limit", type=int, default=12, help="每个子集无放回抽样题数")
    ap.add_argument("--modes", default="raw,yoai")
    ap.add_argument("--seed", type=int, default=20261225)
    ap.add_argument("--tag", default="sample12")
    ap.add_argument("--max-minutes", type=float, default=60.0)
    ap.add_argument("--self-test", action="store_true", help="只跑判分器 ground truth 离线自校准，不发模型请求")
    args = ap.parse_args()

    categories = [c.strip() for c in args.categories.split(",") if c.strip()]
    modes = [m.strip() for m in args.modes.split(",") if m.strip()]
    unknown = [c for c in categories if c not in CATEGORIES]
    if unknown:
        raise SystemExit(f"未知类别 {unknown}，支持: {list(CATEGORIES)}")

    if args.self_test:
        self_test(categories)
        return

    t_start = time.time()
    deadline = t_start + args.max_minutes * 60
    ensure_assets(categories)
    pa = load_possible_answers(categories)
    sampled = sample_rows(categories, args.limit, args.seed)

    out_json = RESULTS_DIR / f"bfcl_public_{args.tag}.json"
    details: list[dict[str, Any]] = []
    if out_json.exists():
        prev = json.loads(out_json.read_text(encoding="utf-8"))
        details = list(prev.get("details") or [])

    runners = {"raw": RawRunner(), "yoai": YoAiRunner()}

    def save():
        summary = summarize(details, categories, modes)
        payload = {
            "tag": args.tag,
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "口径": "BFCL v3 公开子集抽样（官方 AST/relevance 判分，0 judge token；非官方总榜 v4 提交分数）",
            "config": {
                "model": runners["raw"].model,
                "categories": categories, "limit_per_cat": args.limit, "seed": args.seed,
                "modes": modes, "system_prompt": SYSTEM_PROMPT,
            },
            "summary": summary,
            "details": details,
        }
        tmp = out_json.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(out_json)

    # 两模式交替跑同一题，尽量消除时间段网关负载偏差（控制组思想）
    tasks: list[tuple[str, str, dict[str, Any]]] = []
    for cat in categories:
        for row in sampled[cat]:
            for mode in modes:
                tasks.append((cat, mode, row))

    done_keys = {(d["mode"], d["id"]) for d in details if not d["infra_failed"]}

    # 多轮补跑：主轮跑未完成的，遇到 infra_failed 的题目后面补跑一轮
    for sweep in range(2):
        pending = [t for t in tasks if (t[1], t[2]["id"]) not in done_keys]
        if not pending:
            break
        if sweep == 1:
            print(f"=== Sweep 2: 补跑 {len(pending)} 道 infra_failed 题 ===", flush=True)
            # 移除旧的 infra_failed 记录以便覆盖更新
            infra_ids = {(t[1], t[2]["id"]) for t in pending}
            details = [d for d in details if (d["mode"], d["id"]) not in infra_ids]
        for idx, (cat, mode, row) in enumerate(pending, 1):
            if time.time() > deadline:
                print(f"达到全局时间预算 {args.max_minutes} 分钟，提前结束（已完成结果已保存）", flush=True)
                save()
                return
            messages = row_to_messages(row)
            tools = row_to_tools(row)
            runner = runners[mode]
            tr0 = time.time()
            res, infra_err = run_with_retry(runner, messages, tools, max_attempts=5 if sweep == 0 else 3)
            secs = round(time.time() - tr0, 2)
            infra_failed = res is None
            calls = res["calls"] if res else []
            if infra_failed:
                passed, checker_errs = False, []
            else:
                passed, checker_errs = score_calls(cat, row, pa.get(row["id"]), calls)
            rec = {
                "mode": mode, "category": cat, "id": row["id"],
                "pass": bool(passed), "infra_failed": infra_failed,
                "secs": secs, "infra_error": infra_err,
                "calls": [{"name": n, "arguments": a} for n, a in calls],
                "content_preview": (res["content"][:300] if res else ""),
                "total_tokens": res["total_tokens"] if res else 0,
                "prompt_tokens": res["prompt_tokens"] if res else 0,
                "completion_tokens": res["completion_tokens"] if res else 0,
                "model_requests": res["model_requests"] if res else 0,
                "checker_errors": checker_errs,
            }
            # 替换同 (mode, id) 旧记录（如果有）
            details = [d for d in details if not (d["mode"] == mode and d["id"] == row["id"])]
            details.append(rec)
            if not infra_failed:
                done_keys.add((mode, row["id"]))
            save()
            mark = "PASS" if passed else ("INFRA" if infra_failed else "FAIL")
            print(f"[{mode}/{cat}] ({idx}/{len(pending)}) {row['id']}: {mark} ({secs}s, tok={rec['total_tokens']}, calls={[n for n, _ in calls]})", flush=True)

    summary = summarize(details, categories, modes)
    print("=== SUMMARY ===", flush=True)
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
