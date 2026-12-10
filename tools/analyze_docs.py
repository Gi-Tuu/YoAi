"""用真实设计文档做批量深度分析（responses 后端，有实质产出，非刷量）。

每篇文档让模型做三件有实际价值的事：
1. 提炼核心设计决策（解决什么问题、为什么这么选）
2. 排查过时结论（文档里说的"当前"是否已被后续工作推翻）
3. 发现内部矛盾 / 遗留待办

产出落 bench_results/doc-analysis/（gitignore），逐篇 JSON + 汇总。
支持断点续跑（已有结果跳过）、可控并发、token/耗时统计。

用法：
  YOAI_RESPONSES_API_KEY=... python tools/analyze_docs.py --limit 5 --concurrency 2
  python tools/analyze_docs.py            # 全量（默认 concurrency=2，保守）
安全：key 只从环境变量读，不写盘、不进产出、不进日志。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
_core = os.environ.get("YAI_CORE_SRC")
if _core and (Path(_core) / "src" / "yai_core").is_dir():
    sys.path.insert(0, str(Path(_core) / "src"))

from yoai.models.responses_adapter import ResponsesAdapter  # noqa: E402

ANALYSIS_PROMPT = """请对下面这份项目设计文档做一次严格的技术审阅，输出 JSON（只输出 JSON，不要解释）：

{{
  "summary": "一句话概括这份文档要解决什么问题",
  "decisions": ["核心设计决策1（含理由）", "决策2"],
  "stale_claims": ["文档里声称的'当前状态/最新'中，可能已被后续工作推翻的表述（附原文片段）"],
  "contradictions": ["文档内部自相矛盾或与现实产物不符的地方"],
  "followups": ["仍待办或语焉不详的事项"]
}}

要求：
- 只基于文档原文判断，不要编造文档里没有的事实；
- stale_claims 要引用原文片段，便于人工核对；
- 若某类没有问题，填空数组 []；
- 输出必须是合法 JSON。

--- 文档开始 ---
{doc}
--- 文档结束 ---"""


def _stats_path(out: Path) -> Path:
    return out / "stats.json"


async def analyze_one(
    path: Path, out: Path, adapter: ResponsesAdapter, sem: asyncio.Semaphore,
) -> dict[str, Any]:
    result_path = out / f"{path.stem}.json"
    if result_path.exists():
        try:
            rec = json.loads(result_path.read_text(encoding="utf-8"))
            if rec.get("ok"):
                return {"path": path.name, "cached": True,
                        "usage": rec.get("usage", {})}
        except (OSError, ValueError):
            pass
    doc = path.read_text(encoding="utf-8")
    prompt = ANALYSIS_PROMPT.format(doc=doc[:60000])   # 超大文档截断防超限
    async with sem:
        t0 = time.time()
        r = await asyncio.to_thread(
            adapter.send, "", messages=[{"role": "user", "content": prompt}],
        )
        elapsed = round(time.time() - t0, 1)
    usage = (r.meta or {}).get("usage", {})
    rec: dict[str, Any] = {
        "ok": r.ok, "doc": path.name, "chars": len(doc),
        "elapsed_s": elapsed, "usage": usage,
        "detail": r.detail[:80],
        "analysis": r.text[:8000] if r.ok else "",
        "error": "" if r.ok else r.detail[:300],
    }
    result_path.write_text(
        json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8",
    )
    return {"path": path.name, "cached": False, "ok": r.ok,
            "usage": usage, "elapsed_s": elapsed}


async def main_async(args: argparse.Namespace) -> None:
    adapter = ResponsesAdapter(timeout_s=args.timeout)
    if not adapter.available():
        print("错误：Responses API 未配置（YOAI_RESPONSES_* 环境变量）", file=sys.stderr)
        return
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    docs = sorted(
        p for p in (ROOT / "docs").glob("*.md")
        if p.stat().st_size > args.min_chars
    )
    if args.limit:
        docs = docs[:args.limit]
    print(f"待分析 {len(docs)} 篇文档；产出目录 {out}", flush=True)

    sem = asyncio.Semaphore(args.concurrency)
    results = await asyncio.gather(*[
        analyze_one(p, out, adapter, sem) for p in docs
    ])
    pt = sum(int(r.get("usage", {}).get("prompt_tokens", 0)) for r in results)
    ct = sum(int(r.get("usage", {}).get("completion_tokens", 0)) for r in results)
    ok = sum(1 for r in results if r.get("ok") or r.get("cached"))
    stats = {
        "docs": len(results), "ok": ok,
        "prompt_tokens": pt, "completion_tokens": ct, "total_tokens": pt + ct,
        "elapsed_s": round(sum(r.get("elapsed_s", 0) for r in results), 1),
        "note": "dollar 用量需在 openminds.one 每日领取页核对，API 无额度查询端点",
    }
    _stats_path(out).write_text(
        json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8",
    )
    print("STATS " + json.dumps(stats, ensure_ascii=False), flush=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--min-chars", type=int, default=4000)
    ap.add_argument("--concurrency", type=int, default=2)
    ap.add_argument("--timeout", type=float, default=240)
    ap.add_argument("--out", default=str(ROOT / "bench_results" / "doc-analysis"))
    asyncio.run(main_async(ap.parse_args()))


if __name__ == "__main__":
    main()
