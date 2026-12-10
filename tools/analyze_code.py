"""用真实源码做批量代码审查（responses 后端，有实质产出，非刷量）。

每个文件让模型做保守审查，只报**可从代码直接指认**的问题：
1. 明确的健壮性缺口（未捕获的异常、空值假设、资源未释放）
2. 实现与注释/文档字符串不符
3. 并发/状态隐患
4. 可维护性问题

要求给出函数名/行号/原文片段，便于人工核对，禁止编造。
产出落 bench_results/code-analysis/（gitignore），逐文件 JSON + 汇总。
断点续跑、可控并发、token/耗时统计。key 只从环境变量读。

用法：
  YOAI_RESPONSES_API_KEY=... python tools/analyze_code.py --limit 10 --concurrency 2
  python tools/analyze_code.py --kind all          # 全量（src+tests+前端）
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

REVIEW_PROMPT = """请对下面这份源码做**保守**的代码审查，只输出 JSON（不要解释）：

{{
  "purpose": "一句话说明这个文件做什么",
  "responsibilities": ["这个文件的3-5项主要职责，每项一句话"],
  "issues": [
    {{"severity": "high|medium|low",
      "where": "函数名或行号",
      "what": "可从代码直接指认的问题（不要猜测、不要编造）",
      "evidence": "相关原文片段（必须逐字来自下面的代码）",
      "impact": "这个问题会导致什么后果（具体分析，不要泛泛而谈）",
      "fix": "具体的修复建议（给出改法或伪代码）"}}
  ],
  "doc_mismatch": [
    {{"claim": "注释/文档字符串的原话", "reality": "实际代码行为", "evidence": "代码原文"}}
  ],
  "notes": ["其他值得记录但不足以算问题的观察"],
  "test_suggestions": ["针对发现的隐患，建议补充的回归测试（2-3条）"]
}}

严格要求：
- 只基于给出的代码判断；**禁止编造不存在的 bug**；
- 每条 issue 必须带 where + evidence，evidence 必须逐字来自代码；
- 没有问题就填空数组 []，不要为了凑数硬找；
- 输出必须是合法 JSON。

--- 文件名：{name} ---
{code}
--- 文件结束 ---"""


def collect(kind: str, min_chars: int) -> list[Path]:
    files: list[Path] = []
    if kind in ("all", "src"):
        files += [p for p in (ROOT / "src" / "yoai").rglob("*.py")
                  if p.stat().st_size >= min_chars]
    if kind in ("all", "tests"):
        files += [p for p in (ROOT / "tests").glob("*.py")
                  if p.stat().st_size >= min_chars]
    if kind in ("all", "frontend"):
        files += [p for p in (ROOT / "apps" / "desktop-tauri" / "src").rglob("*.ts*")
                  if p.stat().st_size >= min_chars]
    return sorted(set(files))


async def review_one(
    path: Path, out: Path, adapter: ResponsesAdapter, sem: asyncio.Semaphore,
) -> dict[str, Any]:
    key = path.relative_to(ROOT).as_posix().replace("/", "__")
    result_path = out / f"{key}.json"
    if result_path.exists():
        try:
            rec = json.loads(result_path.read_text(encoding="utf-8"))
            if rec.get("ok"):
                return {"cached": True, "usage": rec.get("usage", {}), "elapsed_s": 0}
        except (OSError, ValueError):
            pass
    code = path.read_text(encoding="utf-8")
    prompt = REVIEW_PROMPT.format(name=path.name, code=code[:50000])
    async with sem:
        t0 = time.time()
        r = await asyncio.to_thread(
            adapter.send, "", messages=[{"role": "user", "content": prompt}],
        )
        elapsed = round(time.time() - t0, 1)
    usage = (r.meta or {}).get("usage", {})
    rec: dict[str, Any] = {
        "ok": r.ok, "file": key, "chars": len(code),
        "elapsed_s": elapsed, "usage": usage, "detail": r.detail[:80],
        "review": r.text[:10000] if r.ok else "",
        "error": "" if r.ok else r.detail[:300],
    }
    result_path.write_text(
        json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8",
    )
    return {"cached": False, "ok": r.ok, "usage": usage, "elapsed_s": elapsed}


async def main_async(args: argparse.Namespace) -> None:
    adapter = ResponsesAdapter(timeout_s=args.timeout)
    if not adapter.available():
        print("错误：Responses API 未配置", file=sys.stderr)
        return
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    files = collect(args.kind, args.min_chars)
    if args.limit:
        files = files[:args.limit]
    print(f"待审查 {len(files)} 个源码文件；产出 {out}", flush=True)

    sem = asyncio.Semaphore(args.concurrency)
    results = await asyncio.gather(*[
        review_one(p, out, adapter, sem) for p in files
    ])
    pt = sum(int(r.get("usage", {}).get("prompt_tokens", 0)) for r in results)
    ct = sum(int(r.get("usage", {}).get("completion_tokens", 0)) for r in results)
    stats = {
        "files": len(results), "ok": sum(1 for r in results if r.get("ok") or r.get("cached")),
        "prompt_tokens": pt, "completion_tokens": ct, "total_tokens": pt + ct,
        "elapsed_s": round(sum(r.get("elapsed_s", 0) for r in results), 1),
    }
    (out / "stats.json").write_text(
        json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8",
    )
    print("STATS " + json.dumps(stats, ensure_ascii=False), flush=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--min-chars", type=int, default=4000)
    ap.add_argument("--concurrency", type=int, default=2)
    ap.add_argument("--timeout", type=float, default=240)
    ap.add_argument("--kind", choices=["all", "src", "tests", "frontend"], default="all")
    ap.add_argument("--out", default=str(ROOT / "bench_results" / "code-analysis"))
    asyncio.run(main_async(ap.parse_args()))


if __name__ == "__main__":
    main()
