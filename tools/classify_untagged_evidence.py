"""给历史存量空标签证据补模型分类（默认只预览，加 --apply 才写入）。

新证据走 runtime 旁路异步分类（evidence/classify.py）；存量里词典判不出的
长句永远进不了能力桶。脚本复用同一套标签表与解析，对空标签证据逐条问一次
主模型补标签，来源记 ``model``；写入走 EvidenceStore.update_tags（只增不删）。

注意：会真实调用主模型网关（每条一次），先看预览条数，``--limit`` 可分批。
无网关可用（DemoModel 降级）时拒绝写入。运行前请关掉 YoAi（内存里有旧数据
会覆盖本次改动——与 rederive_evidence.py 同约定）。

用法：
    python tools/classify_untagged_evidence.py               # 预览 dist/output
    python tools/classify_untagged_evidence.py --limit 5     # 只看前 5 条
    python tools/classify_untagged_evidence.py --apply       # 写入（先备份）
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]


def _bootstrap_paths() -> None:
    src = ROOT / "src"
    if str(src) not in sys.path:
        sys.path.insert(0, str(src))
    try:
        import yai_core  # noqa: F401
        return
    except ImportError:
        pass
    env = os.environ.get("YAI_CORE_SRC")
    candidates = []
    if env:
        candidates += [Path(env) / "src", Path(env)]
    candidates += [
        ROOT.parent / "YAI Agent Core" / "src",
        ROOT.parent.parent / "YAI Agent Core" / "src",
        Path("E:/Competition/YAI Agent Core/src"),
    ]
    for cand in candidates:
        if (cand / "yai_core").is_dir():
            sys.path.insert(0, str(cand))
            return
    raise SystemExit("找不到 YAI Agent Core 源码：设 YAI_CORE_SRC 或把 Core 放到仓库同级目录")


_bootstrap_paths()

from yoai.evidence.classify import classify_tags, should_classify  # noqa: E402
from yoai.evidence.store import EvidenceStore  # noqa: E402


def find_candidates(data: dict, min_chars: int = 4) -> list[tuple[str, dict]]:
    """空标签进化样本（与 classify.should_classify 同口径，作用于原始记录）。

    回填额外要求原话至少 min_chars 字：纯标点/单字（「？」「！」）没有语义
    可判，问模型也是白花一次调用。"""
    out = []
    for ev_id, ev in (data.get("evidence") or {}).items():
        view = SimpleNamespace(
            sample_class=ev.get("sample_class", "evolution"),
            fingerprint_tags=tuple(ev.get("fingerprint_tags") or ()),
            tag_sources=ev.get("tag_sources") or {},
            task=ev.get("task", ""),
        )
        if should_classify(view) and len(str(view.task).strip()) >= min_chars:
            out.append((ev_id, ev))
    out.sort(key=lambda kv: str(kv[1].get("created_at", "")))
    return out


def _is_demo(provider) -> bool:
    return type(provider).__name__ == "DemoModel"


async def _classify_all(provider, rows):
    results = []
    for ev_id, ev in rows:
        tags = await classify_tags(provider, str(ev.get("task", "")))
        results.append((ev_id, tags))
        print(f"  {ev_id}: {tags or '(无匹配)'}")
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="给空标签历史证据补模型分类")
    parser.add_argument("--data-dir", type=Path, default=ROOT / "dist" / "output")
    parser.add_argument("--apply", action="store_true", help="写入（会先备份）")
    parser.add_argument("--limit", type=int, default=0, help="最多处理条数（0=全部）")
    parser.add_argument("--min-chars", type=int, default=4, help="原话最短字数（默认 4）")
    args = parser.parse_args(argv)

    path = args.data_dir / "evidence" / "evidence.json"
    if not path.exists():
        print(f"没有找到 {path}")
        return 1
    data = json.loads(path.read_text(encoding="utf-8"))
    rows = find_candidates(data, min_chars=args.min_chars)
    if args.limit > 0:
        rows = rows[:args.limit]
    print(f"证据 {len(data.get('evidence') or {})} 条，空标签候选 {len(rows)} 条"
          + (f"（--limit {args.limit}）" if args.limit else "") + "：")
    for ev_id, ev in rows:
        preview = str(ev.get("task", ""))[:60].replace("\n", " ")
        print(f"  {ev_id} {ev.get('created_at', '')} {preview}")
    if not rows:
        print("没有需要补标签的记录。")
        return 0
    if not args.apply:
        print("\n只是预览，没有调用模型、没有写入。确认后先关掉 YoAi，再加 --apply 运行。")
        return 0

    from yoai.bootstrap import build_main_model
    provider, _archive = build_main_model(args.data_dir)
    if _is_demo(provider):
        print("主模型不可用（无网关配置，降级 DemoModel）：拒绝写入，请先配置模型再运行。")
        return 1
    backup = path.with_name(f"{path.name}.bak-classify-{datetime.now():%Y%m%d%H%M%S}")
    shutil.copyfile(path, backup)
    print(f"已备份到 {backup}，开始逐条分类（会调用主模型）…")
    results = asyncio.run(_classify_all(provider, rows))
    store = EvidenceStore(path)
    done = 0
    for ev_id, tags in results:
        if tags and store.update_tags(ev_id, tags):
            done += 1
    print(f"完成：{done}/{len(results)} 条补上标签（其余保持空标签，不误标）。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
