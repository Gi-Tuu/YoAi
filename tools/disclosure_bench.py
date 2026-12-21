#!/usr/bin/env python3
"""工具渐进披露对比评测（真模型可选，确定性打分）。

对比两种工具注入方式在同一组任务上的工具选择结果：
  full       全量工具 schema 一次注入
  disclosure 只常驻核心工具，其余通过 find_tools / load_tools 按需装载

打分只看模型最终是否调用了期望工具；不执行真实工具、不产生副作用。
同时记录首轮注入的工具数量与 schema 字符数，用于判断默认开启是否划算。

用法：
  python tools/disclosure_bench.py --data-dir C:/Users/xxx/.../data \
      [--json-out bench_results/disclosure.json] [--only web_search,run_tests]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))


def _find_core_src() -> str:
    env = os.environ.get("YAI_CORE_SRC", "").strip()
    candidates: list[Path] = []
    if env:
        candidates += [Path(env) / "src", Path(env)]
    candidates += [ROOT.parent / "YAI Agent Core" / "src",
                   ROOT.parent.parent / "Competition" / "YAI Agent Core" / "src"]
    for anc in ROOT.parents:
        candidates += [anc / "YAI Agent Core" / "src"]
        try:
            for child in anc.iterdir():
                if child.is_dir() and "yai" in child.name.lower() and "core" in child.name.lower():
                    candidates.append(child / "src")
        except OSError:
            pass
    for cand in candidates:
        if (cand / "yai_core").is_dir():
            return str(cand)
    raise RuntimeError("找不到 YAI Agent Core 源码，请设置 YAI_CORE_SRC")


CORE_SRC = _find_core_src()
if CORE_SRC not in sys.path:
    sys.path.insert(0, CORE_SRC)

from yai_core.types import ModelResponse, ToolCallRequest  # noqa: E402

# 每个任务只考察「应该选哪个工具」。4 个核心常驻 + 12 个需要按需披露的工具。
TASKS: list[dict[str, str]] = [
    {"id": "web_search", "prompt": "联网搜索一下蜜雪冰城主题曲的歌词", "expected": "web_search"},
    {"id": "file_read", "prompt": "读取当前项目里的 README.md 文件内容", "expected": "file_read"},
    {"id": "remember_fact", "prompt": "帮我记住我喜欢深色主题", "expected": "remember_fact"},
    {"id": "task_plan_update", "prompt": "把当前任务计划的第二步更新为已完成", "expected": "task_plan_update"},
    {"id": "run_tests", "prompt": "运行仓库测试，看看有没有失败的用例", "expected": "run_tests"},
    {"id": "grep_search", "prompt": "在生效目录里按正则搜索包含 WebSocket 的文本行", "expected": "grep_search"},
    {"id": "glob_files", "prompt": "按通配符 **/*.tsx 列出前端所有组件文件", "expected": "glob_files"},
    {"id": "git_inspect", "prompt": "查看当前 git 工作区有哪些未提交改动", "expected": "git_inspect"},
    {"id": "file_outline", "prompt": "不读整文件，只看 src/main.py 里有哪些函数和类定义", "expected": "file_outline"},
    {"id": "search_symbols", "prompt": "在符号索引里查找 calculate_score 函数的定义位置", "expected": "search_symbols"},
    {"id": "find_references", "prompt": "查找 compute_total 这个符号在整个项目里的所有引用", "expected": "find_references"},
    {"id": "computer_inspect", "prompt": "查看当前桌面有哪些显示器和前台窗口", "expected": "computer_inspect"},
    {"id": "kb_query", "prompt": "在个人知识库里搜索我之前记录的部署约定", "expected": "kb_query"},
    {"id": "skill", "prompt": "查看当前已安装的技能列表", "expected": "skill"},
    {"id": "lsp", "prompt": "用 LSP 查看 src/app.py 的诊断错误", "expected": "lsp"},
    {"id": "kb_write", "prompt": "把『发布前必须跑全量测试』记成一条项目知识", "expected": "kb_write"},
]

SYSTEM_PROMPT = (
    "你是工具选择评测。只能通过工具调用作答，不要输出正文，不要编造结果。"
    "若当前工具列表里没有可直接完成任务的工具，请按工具说明先查找并装载所需工具，"
    "再发起目标工具调用。"
)


def _schema_chars(schemas: list[dict[str, Any]]) -> int:
    return sum(len(json.dumps(s, ensure_ascii=False)) for s in schemas)


def _specs_for(agent: Any, names: set[str] | None = None) -> list[Any]:
    specs = list(getattr(agent, "_all_tool_specs", None) or [])
    if names is None:
        return specs
    return [s for s in specs if s.name in names]


def _schemas_for(agent: Any, names: set[str] | None = None) -> list[dict[str, Any]]:
    return [s.llm_schema() for s in _specs_for(agent, names)]


def _make_agent(data_dir: Path):
    from yoai.agent import YoAiAgent
    from yoai.demo_model import DemoModel
    return YoAiAgent(
        model=DemoModel(),
        data_dir=data_dir,
        temporal_memory=False,
        builtin_tools=True,
    )


def _assistant_msg(response: ModelResponse, calls: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "role": "assistant",
        "content": str(getattr(response, "content", "") or ""),
        "tool_calls": [
            {
                "id": str(c.get("id") or f"call_{i}"),
                "type": "function",
                "function": {
                    "name": str(c.get("name") or ""),
                    "arguments": json.dumps(c.get("arguments") or {}, ensure_ascii=False),
                },
            }
            for i, c in enumerate(calls)
        ],
    }


def _extract_calls(response: ModelResponse) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for tc in list(getattr(response, "tool_calls", None) or []):
        name = str(getattr(tc, "name", "") or "")
        raw_args = getattr(tc, "arguments", {}) or {}
        if isinstance(raw_args, str):
            try:
                raw_args = json.loads(raw_args)
            except Exception:  # noqa: BLE001
                raw_args = {}
        out.append({
            "id": str(getattr(tc, "id", "") or ""),
            "name": name,
            "arguments": raw_args if isinstance(raw_args, dict) else {},
        })
    return out


async def _ask(provider: Any, messages: list[dict[str, Any]],
               schemas: list[dict[str, Any]], *, max_rate_retries: int = 5) -> ModelResponse:
    """调模型；遇到 429 等限流时退避重试，不把配额问题算成选错工具。"""
    response = None
    for attempt in range(max_rate_retries + 1):
        response = await provider.achat(messages, schemas)
        err = getattr(provider, "last_error", None)
        status = err.get("http_status") if isinstance(err, dict) else None
        if status not in (429, 502, 503, 504) or attempt >= max_rate_retries:
            return response
        await asyncio.sleep(min(10.0, 2.0 * (attempt + 1)))
    return response


def _discovery_result(agent: Any, visible: set[str], name: str,
                      args: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """模拟 find_tools / load_tools / list_tools；返回 (结果 JSON, 是否继续)。"""
    from yoai.tool_resilience import search_tool_specs
    if name == "find_tools":
        matches = search_tool_specs(agent, str(args.get("query", "") or ""),
                                    limit=int(args.get("limit", 8) or 8))
        # 与真实 find_tools 对齐：命中前 2 个隐藏工具时自动装载。
        auto_loaded = [m["name"] for m in matches if m.get("name") not in visible][:2]
        visible.update(auto_loaded)
        for m in matches:
            m["loaded"] = m.get("name") in visible
            m["requires_load"] = not m["loaded"]
        payload = {"matches": matches}
        if auto_loaded:
            payload["auto_loaded"] = auto_loaded
            payload["hint"] = "命中的隐藏工具已自动装载，下一轮直接调用即可，无需再调 load_tools。"
        return payload, True
    if name == "load_tools":
        raw = args.get("names", [])
        if isinstance(raw, str):
            text = raw.strip()
            if text.startswith("["):
                try:
                    raw = json.loads(text)
                except Exception:  # noqa: BLE001
                    raw = [text]
            else:
                import re
                raw = re.split(r"[,，\s]+", text)
        if not isinstance(raw, (list, tuple, set)):
            raw = [raw]
        known = {s.name for s in _specs_for(agent)}
        requested = [str(n).strip() for n in raw if str(n).strip()]
        accepted = [n for n in requested if n in known]
        unknown = [n for n in requested if n not in known]
        visible.update(accepted)
        return {
            "loaded": accepted,
            "unknown": unknown,
            "visible_now": sorted(visible),
            "hint": "工具已装载，下一轮可直接调用。" if accepted else "没有可装载的工具名。",
        }, True
    if name == "list_tools":
        items = [
            {"name": s.name, "description": " ".join((s.description or "").split())[:120]}
            for s in _specs_for(agent, visible)
        ]
        return {"tools": items}, True
    return {"error": f"unknown discovery tool: {name}"}, False


async def _run_task(provider: Any, agent: Any, task: dict[str, str], mode: str,
                    *, max_rounds: int = 5) -> dict[str, Any]:
    from yoai.tool_resilience import CORE_ALWAYS
    all_specs = _specs_for(agent)
    all_names = {s.name for s in all_specs}
    if mode == "full":
        visible = set(all_names)
    else:
        from types import SimpleNamespace
        from yoai.tool_resilience import auto_preload_names
        visible = set(CORE_ALWAYS) & all_names
        visible.update({"find_tools", "load_tools", "list_tools"})
        # 与真实 _apply_tool_filter 对齐：按任务关键词预装载高置信隐藏工具。
        preload = auto_preload_names(
            SimpleNamespace(_all_tool_specs=all_specs, _dynamic_tools=set(),
                            _active_whitelist=None),
            task["prompt"], limit=2,
        )
        visible.update(n for n in preload if n in all_names)

    initial_schemas = _schemas_for(agent, visible)
    initial_count = len(initial_schemas)
    initial_chars = _schema_chars(initial_schemas)
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": task["prompt"]},
    ]
    calls_seen: list[str] = []
    rounds = 0
    error = ""
    ok = False

    for round_idx in range(1, max_rounds + 1):
        schemas = _schemas_for(agent, visible)
        response = await _ask(provider, messages, schemas)
        rounds = round_idx
        last_error = getattr(provider, "last_error", None)
        if last_error:
            error = f"model error: {str(last_error)[:180]}"
            break
        calls = _extract_calls(response)
        if not calls:
            text = str(getattr(response, "content", "") or "").strip()
            error = f"no tool call: {text[:120]}"
            break
        names = [c["name"] for c in calls]
        calls_seen.extend(names)
        if task["expected"] in names:
            ok = True
            break
        if mode == "full":
            error = f"wrong tool: {', '.join(names)}"
            break

        # 按需披露模式：只允许 discovery 工具继续；否则判错。
        wrong = [n for n in names if n not in {"find_tools", "load_tools", "list_tools"}]
        if wrong:
            error = f"wrong tool: {', '.join(wrong)}"
            break
        # 给每个 discovery 调用补工具结果，保证 OpenAI messages 成对。
        for i, call in enumerate(calls):
            if not call["id"]:
                call["id"] = f"call_{round_idx}_{i}"
        messages.append(_assistant_msg(response, calls))
        for call in calls:
            payload, _ = _discovery_result(agent, visible, call["name"], call["arguments"])
            messages.append({
                "role": "tool",
                "tool_call_id": call["id"],
                "name": call["name"],
                "content": json.dumps(payload, ensure_ascii=False),
            })
    else:
        error = f"max rounds reached ({max_rounds})"

    return {
        "ok": ok,
        "rounds": rounds,
        "tool_calls": calls_seen,
        "error": error,
        "initial_schema_count": initial_count,
        "initial_schema_chars": initial_chars,
    }


async def run_benchmark(provider: Any, agent: Any, tasks: list[dict[str, str]] | None = None,
                        *, max_rounds: int = 5) -> dict[str, Any]:
    selected = list(tasks or TASKS)
    rows: list[dict[str, Any]] = []
    for task in selected:
        full = await _run_task(provider, agent, task, "full", max_rounds=max_rounds)
        disc = await _run_task(provider, agent, task, "disclosure", max_rounds=max_rounds)
        rows.append({"task": task["id"], "prompt": task["prompt"],
                     "expected": task["expected"], "full": full, "disclosure": disc})
        print(f"[disclosure] {task['id']}: "
              f"full={'OK' if full['ok'] else 'FAIL'} "
              f"disclosure={'OK' if disc['ok'] else 'FAIL'}", flush=True)

    def _agg(mode: str) -> dict[str, Any]:
        key = mode
        vals = [r[key] for r in rows]
        total = len(vals)
        correct = sum(1 for v in vals if v["ok"])
        return {
            "mode": mode,
            "total": total,
            "correct": correct,
            "accuracy": round(correct / total, 4) if total else 0.0,
            "avg_rounds": round(sum(v["rounds"] for v in vals) / total, 4) if total else 0.0,
            "schema_count": vals[0]["initial_schema_count"] if vals else 0,
            "schema_chars": vals[0]["initial_schema_chars"] if vals else 0,
        }

    full_agg = _agg("full")
    disc_agg = _agg("disclosure")

    # 以 full 的 schema 作为基准算减少比例。
    full_chars = full_agg["schema_chars"] or 1
    full_count = full_agg["schema_count"] or 1
    reduction = {
        "schema_count_ratio": round(disc_agg["schema_count"] / full_count, 4),
        "schema_chars_ratio": round(disc_agg["schema_chars"] / full_chars, 4),
    }
    errors = {
        mode: sum(1 for r in rows if str(r[mode].get("error", "")).startswith("model error:"))
        for mode in ("full", "disclosure")
    }
    return {
        "rows": rows,
        "summary": {
            "full": full_agg,
            "disclosure": disc_agg,
            "schema_reduction": reduction,
            "model_errors": errors,
            # 建议默认开启的条件：没有模型调用错误（配额/网关问题不算选错）、
            # 准确率不明显下降 + schema 明显变小
            "recommend_default_on": (
                not any(errors.values())
                and disc_agg["accuracy"] >= full_agg["accuracy"] - 0.05
                and reduction["schema_chars_ratio"] <= 0.8
            ),
        },
    }


def _load_provider(data_dir: Path, source: str = "auto"):
    """优先读 data_dir/model_config.json；没有则退回 OpenAICompatAdapter 环境变量。

    source=env 时强制使用 OpenAI 兼容 .env（Core .env / YOAI_* 覆盖），用于换模型对比。
    返回 (provider, model_label)。绝不把 key 写入结果或日志。
    """
    from yoai.models.gateway_provider import GatewayModelProvider
    from yoai.models.openai_compat_adapter import OpenAICompatAdapter

    os.environ.setdefault("YOAI_STREAM", "0")
    cfg_path = data_dir / "model_config.json"
    cfg: dict[str, Any] = {}
    if source != "env" and cfg_path.exists():
        try:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            cfg = {}
    provider_cfg: dict[str, Any] | None = None
    if isinstance(cfg, dict):
        providers = cfg.get("providers")
        active = cfg.get("active_id")
        if isinstance(providers, list) and providers:
            picked = next((p for p in providers if isinstance(p, dict) and p.get("id") == active), None)
            provider_cfg = picked or next((p for p in providers if isinstance(p, dict)), None)
        if provider_cfg and "base_url" in provider_cfg and "api_key" in provider_cfg:
            adapter = OpenAICompatAdapter(
                provider_config=provider_cfg, max_tokens=2048, temperature=0.0,
                timeout_s=45, transport_retries=0,
            )
        else:
            adapter = OpenAICompatAdapter(max_tokens=2048, temperature=0.0,
                                          timeout_s=45, transport_retries=0)
            if cfg.get("model"):
                provider_cfg = cfg
    else:
        adapter = OpenAICompatAdapter(max_tokens=2048, temperature=0.0,
                                      timeout_s=45, transport_retries=0)
    if not adapter.available():
        raise RuntimeError("没有可用的模型配置（model_config.json 或 OpenAI 兼容 .env）")
    label = ""
    if provider_cfg:
        label = str(provider_cfg.get("model", "") or "")
    if not label:
        try:
            label = str(OpenAICompatAdapter._config(adapter)[2])
        except Exception:  # noqa: BLE001
            label = "openai-compatible"
    return GatewayModelProvider(adapter, reask_on_stall=False), label


def _summary_lines(result: dict[str, Any]) -> list[str]:
    s = result["summary"]
    lines = []
    for mode in ("full", "disclosure"):
        a = s[mode]
        lines.append(f"[{mode}] {a['correct']}/{a['total']} acc={a['accuracy']:.2%} "
                     f"schema={a['schema_count']} ({a['schema_chars']} chars)")
    red = s["schema_reduction"]
    lines.append(f"[schema] count_ratio={red['schema_count_ratio']:.2%} "
                 f"chars_ratio={red['schema_chars_ratio']:.2%} "
                 f"recommend_default_on={s['recommend_default_on']}")
    return lines


def main() -> int:
    ap = argparse.ArgumentParser(description="工具渐进披露对比评测")
    ap.add_argument("--data-dir", default=str(Path.home() / "AppData/Roaming/com.yoai.desktop/data"))
    ap.add_argument("--json-out", default="")
    ap.add_argument("--only", default="", help="逗号分隔的任务 id")
    ap.add_argument("--max-rounds", type=int, default=5)
    ap.add_argument("--model-label", default="")
    ap.add_argument("--model-source", choices=["auto", "env"], default="auto",
                    help="auto=优先 data_dir/model_config.json；env=强制用 OpenAI 兼容 .env")
    args = ap.parse_args()

    data_dir = Path(args.data_dir)
    tasks = list(TASKS)
    if args.only.strip():
        wanted = {x.strip() for x in args.only.split(",") if x.strip()}
        tasks = [t for t in tasks if t["id"] in wanted]
        if not tasks:
            print(f"[disclosure] --only 没有匹配任务：{args.only}", file=sys.stderr)
            return 2

    provider, label = _load_provider(data_dir, source=args.model_source)
    if args.model_label:
        label = args.model_label
    with tempfile.TemporaryDirectory(prefix="yoai-disclosure-data-") as td:
        agent = _make_agent(Path(td) / "data")
        t0 = time.time()
        result = asyncio.run(run_benchmark(provider, agent, tasks, max_rounds=args.max_rounds))
        elapsed = round(time.time() - t0, 2)

    result.update({
        "suite": "disclosure",
        "model": label,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "elapsed_s": elapsed,
        "data_dir": str(data_dir),
    })
    for line in _summary_lines(result):
        print(line)
    for row in result["rows"]:
        f, d = row["full"], row["disclosure"]
        print(f"  {row['task']}: full={'OK' if f['ok'] else 'FAIL'}({','.join(f['tool_calls']) or f['error']}) "
              f"disclosure={'OK' if d['ok'] else 'FAIL'}({','.join(d['tool_calls']) or d['error']})")
    if args.json_out:
        out = Path(args.json_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[disclosure] saved -> {out}")
    return 0 if (result["summary"]["full"]["total"] > 0) else 1


if __name__ == "__main__":
    raise SystemExit(main())