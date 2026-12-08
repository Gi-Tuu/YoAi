"""修补 2026-12-09 真实使用中被误判的记忆断言证据（默认预览）。

背景：工单任务 1「记忆核验」的文本含"记住的关于…事实"（回顾）和"验收：…"段落，
旧断言逻辑误抽值为状态断言 → verified_failure。修复（#11）后新逻辑判 not_verifiable。

本工具只改**明确列出的误判证据 id**，用新断言函数重跑，写回 verification，
原判定保留在 verification.rederived 里可追溯。不重跑其它证据、不改任务文本。

用法：
    python tools/fix_assertion_misjudgement.py                 # 预览
    python tools/fix_assertion_misjudgement.py --apply         # 备份后写入
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / "dist" / "output" / "evidence" / "evidence.json"

# 只修补经人工核对确认误判的证据 id（来自 2026-12-09 小任务 1）
TARGET_IDS = {"eb68271a7443"}


class _NoFactsContext:
    """不注入个人事实：新断言对回顾性任务直接判 not_verifiable，不依赖 context。"""

    def list_all(self):
        return {}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--apply", action="store_true", help="写入（会先备份）")
    args = ap.parse_args(argv)

    from yoai.verification.context_assertion import make_context_assertion
    assertion = make_context_assertion(_NoFactsContext())

    data = json.loads(EVIDENCE.read_text(encoding="utf-8"))
    items = data.get("evidence") or {}
    found = [e for e in items.values() if e.get("id") in TARGET_IDS]
    print(f"目标 {len(TARGET_IDS)} 条，找到 {len(found)} 条；证据总数 {len(items)}")
    changes: list[tuple[str, str, str, str]] = []
    for e in found:
        old = e.get("verification") or {}
        goal = e.get("task", "")
        status, reason, confidence = assertion(goal, [], {})
        changes.append((e["id"], old.get("status", ""), status, reason))
        print(f"  {e['id']}: {old.get('status')} → {status}")
        print(f"    理由：{reason[:110]}")

    if not args.apply:
        print("\n只是预览，没有写入。确认后加 --apply（会先备份 evidence.json）。")
        return 0
    if not changes:
        print("没有可修补的证据。")
        return 0

    backup = EVIDENCE.with_name(
        EVIDENCE.name + ".bak-assertion-" + datetime.now().strftime("%Y%m%d%H%M%S")
    )
    shutil.copy2(EVIDENCE, backup)
    print(f"备份：{backup.name}")

    now = datetime.now(timezone.utc).isoformat()
    for e in found:
        old = e.get("verification") or {}
        status, reason, confidence = assertion(e.get("task", ""), [], {})
        e["verification"] = {
            **old,
            "status": status,
            "reason": reason,
            "confidence": confidence,
            "rederived": {
                "at": now,
                "from_status": old.get("status", ""),
                "from_reason": old.get("reason", ""),
                "cause": "2026-12-09 断言抽取误判修复（工单验收条款/回顾表述）",
            },
        }
    EVIDENCE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"已修补 {len(found)} 条。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
