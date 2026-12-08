"""查看 / 设置 / 撤销证据基线（默认只预览，加 --apply 才写入）。

基线的含义见 ``src/yoai/evidence/baseline.py``：某个能力标签的问题修好后，看板和 RSI 触发
只统计修复之后的样本；证据本身不删不改，撤掉基线就恢复原样。

用法（在 YoAi 根目录）：
    python tools/evidence_baseline.py                                   # 查看现有基线与各标签样本
    python tools/evidence_baseline.py set files --commit 9cb7f82 \\
        --reason "盘符路径 / 模型超时 / 参数截断 / 网关 400 已修"            # 预览
    python tools/evidence_baseline.py set files --commit 9cb7f82 --reason "..." --apply
    python tools/evidence_baseline.py set files --since 2026-11-25T17:11:00Z --reason "..."
    python tools/evidence_baseline.py clear files --apply

``--commit`` 从 ``.git/logs/HEAD`` 里查这个提交进入本地仓库的时间（不起子进程）；
查不到就请改用 ``--since``。运行中的 YoAi 下次刷新看板即生效，不需要重启。
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load(rel: str, name: str):
    """直接按文件加载纯函数模块，避开 yoai 包对 Core 的依赖。"""
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def load_rules():
    return (_load("src/yoai/evidence/baseline.py", "yoai_baseline_standalone"),
            _load("src/yoai/evidence/outcome.py", "yoai_outcome_standalone"))


def commit_time(sha: str, root: Path = ROOT) -> tuple[str, str] | None:
    """在 reflog 里找第一次出现这个提交的时间，返回 (完整 sha, ISO 时间)。"""
    log = root / ".git" / "logs" / "HEAD"
    if not sha or not log.is_file():
        return None
    for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
        meta = line.split("\t", 1)[0].split(" ")
        if len(meta) < 4 or not meta[1].startswith(sha.lower()):
            continue
        try:
            ts = int(meta[-2])
        except ValueError:
            continue
        return meta[1], datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()
    return None


def tag_table(items: list[dict], baselines: dict, baseline_mod, outcome_mod, only: str = "") -> list[str]:
    tags = sorted({t for e in items for t in (e.get("fingerprint_tags") or [])})
    if only:
        tags = [t for t in tags if t == only] or [only]
    lines = [f"  {'标签':10} {'全部':>4} {'排除':>4} {'计入':>4} {'可判定':>6} {'成功率':>7}  基线"]
    for tag in tags:
        rows = [e for e in items if tag in (e.get("fingerprint_tags") or [])]
        kept, excluded = baseline_mod.split(rows, tag, baselines)
        ok, decided, _ = outcome_mod.tally(kept)
        rate = f"{ok / decided:.1%}" if decided else "—"
        since = baseline_mod.since_for(baselines, tag)
        lines.append(f"  {tag:10} {len(rows):>4} {excluded:>4} {len(kept):>4} {decided:>6} {rate:>7}  "
                     f"{since.isoformat(timespec='minutes') if since else '—'}")
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="查看 / 设置 / 撤销证据基线")
    parser.add_argument("--data-dir", type=Path, default=ROOT / "dist" / "output")
    sub = parser.add_subparsers(dest="cmd")
    p_set = sub.add_parser("set", help="设置基线")
    p_set.add_argument("tag", help="能力标签；* 表示全部标签")
    group = p_set.add_mutually_exclusive_group(required=True)
    group.add_argument("--commit", help="以这个提交进入本地仓库的时间为基线")
    group.add_argument("--since", help="ISO 时间，例如 2026-11-25T17:11:00Z")
    p_set.add_argument("--reason", required=True, help="为什么设这个基线（写进审计）")
    p_set.add_argument("--apply", action="store_true")
    p_clear = sub.add_parser("clear", help="撤销基线")
    p_clear.add_argument("tag")
    p_clear.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)

    baseline_mod, outcome_mod = load_rules()
    evidence_path = args.data_dir / "evidence" / "evidence.json"
    path = args.data_dir / "evidence" / baseline_mod.FILE_NAME
    try:
        data = json.loads(evidence_path.read_text(encoding="utf-8"))
        items = [e for e in (data.get("evidence") or {}).values()
                 if e.get("sample_class", "evolution") == "evolution"]
    except (OSError, ValueError):
        items = []
    current = baseline_mod.load(path)

    if args.cmd is None:
        print(f"基线文件：{path}（{'存在' if path.exists() else '没有，所有样本都计入'}）")
        for tag, item in sorted(current.items()):
            print(f"  {tag}: since {item.get('since')}  commit {item.get('commit', '') or '—'}  "
                  f"理由：{item.get('reason', '')}")
        print("\n".join(tag_table(items, current, baseline_mod, outcome_mod)))
        return 0

    updated = dict(current)
    if args.cmd == "set":
        commit = ""
        if args.commit:
            found = commit_time(args.commit)
            if found is None:
                print(f"在 .git/logs/HEAD 里找不到提交 {args.commit}，请改用 --since")
                return 1
            commit, since = found[0][:12], found[1]
        else:
            moment = baseline_mod.parse_time(args.since)
            if moment is None:
                print(f"时间格式不对：{args.since}")
                return 1
            since = moment.isoformat()
        updated[args.tag] = {"since": since, "commit": commit, "reason": args.reason,
                             "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        print(f"基线 {args.tag}：since {since}" + (f"（提交 {commit}）" if commit else ""))
    else:
        if args.tag not in updated:
            print(f"没有 {args.tag} 的基线")
            return 0
        updated.pop(args.tag)
        print(f"撤销基线 {args.tag}")

    only = "" if args.tag == baseline_mod.ALL_TAGS else args.tag
    print("改动前：")
    print("\n".join(tag_table(items, current, baseline_mod, outcome_mod, only)))
    print("改动后：")
    print("\n".join(tag_table(items, updated, baseline_mod, outcome_mod, only)))
    if not args.apply:
        print("\n只是预览，没有写入。确认后加 --apply。")
        return 0
    baseline_mod.save(path, updated)
    print(f"\n已写入 {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
