#!/usr/bin/env python3
"""清理存量会话历史里的网关错误行与内部护栏 nudge（默认 dry-run 只读，不改原库）。

用法：
  python tools/cleanup_history_context.py                         # 全部会话 dry-run
  python tools/cleanup_history_context.py --apply                 # 写隐藏记录（先自动备份）
  python tools/cleanup_history_context.py --session <id> --apply
  python tools/cleanup_history_context.py --restore <backup_dir>  # 还原备份
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from yoai.history_cleanup import (  # noqa: E402
    apply_cleanup, default_data_dir, plan_cleanup, restore_cleanup,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", default=str(default_data_dir()), help="YoAi 数据目录")
    parser.add_argument("--session", action="append", dest="sessions", help="只处理指定 session_id（可多次）")
    parser.add_argument("--apply", action="store_true", help="实际写入隐藏记录（默认仅 dry-run）")
    parser.add_argument("--restore", default="", help="从指定备份目录还原 conversation_actions.jsonl")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出完整报告")
    args = parser.parse_args(argv)

    if args.restore:
        out = restore_cleanup(args.data_dir, args.restore)
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    plans = plan_cleanup(args.data_dir, args.sessions)
    total_new = sum(len(p.target_rows) for p in plans)
    report: dict = {
        "data_dir": str(Path(args.data_dir).resolve()),
        "apply": bool(args.apply),
        "sessions_with_new_targets": sum(1 for p in plans if p.target_rows and "reason" in p.target_rows[0]),
        "new_target_rows": total_new,
        "by_reason": {
            "gateway_error": sum(1 for p in plans for r in p.target_rows if r.get("reason") == "gateway_error"),
            "internal_nudge": sum(1 for p in plans for r in p.target_rows if r.get("reason") == "internal_nudge"),
        },
        "plans": [],
    }
    if args.apply and total_new:
        report["apply_result"] = apply_cleanup(plans, args.data_dir)

    for p in plans:
        if not p.target_rows:
            continue
        entry = {
            "session_id": p.session_id,
            "total_rows": p.total_rows,
            "new_ranges": p.ranges,
            "targets": p.target_rows,
        }
        report["plans"].append(entry)

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    print(f"数据目录：{report['data_dir']}  模式：{'APPLY（已备份并写隐藏记录）' if args.apply else 'DRY-RUN（只读）'}")
    print(f"合计新增待隐藏 {total_new} 条：网关错误 {report['by_reason']['gateway_error']} 条，"
          f"护栏 nudge {report['by_reason']['internal_nudge']} 条")
    for entry in report["plans"]:
        print(f"\n会话 {entry['session_id']}（原始共 {entry['total_rows']} 行，新增区间 {entry['new_ranges']}）：")
        for t in entry["targets"]:
            if "reason" not in t:
                print(f"  [读取异常] {t}")
                continue
            print(f"  [{t['index']:4d}] {t['role']:9s} ({t['reason']}) {t['preview']}")
    if "apply_result" in report:
        ar = report["apply_result"]
        print(f"\n已写入隐藏区间，新隐藏 {ar['newly_hidden_rows']} 行，涉及 {ar['changed_sessions']} 个会话。")
        print(f"备份目录：{ar['backup_dir']}")
        print(f"需要还原时执行：python tools/cleanup_history_context.py --restore \"{ar['backup_dir']}\"")
    elif not args.apply and total_new:
        print("\n（当前为 dry-run，未修改任何文件；确认无误后加 --apply 执行，原 SQLite 库不会被改动。）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
