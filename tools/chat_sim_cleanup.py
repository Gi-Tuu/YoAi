"""清理模拟对话在真实数据目录里留下的副作用。

模拟对话跑在**真实的** dist/output 上（证据必须落同一份，看板才看得到），
所以会留下几类东西：定时任务、长期记忆事实、目标、工作区文件。
这些都不是用户自己的真实数据，跑完必须清掉——只留证据。

判定方式一律用**时间**：模拟期间新建的即算模拟产物。
真实数据（用户早先记的事实、预置的 heartbeat 任务）不动。

用法：
    python tools/chat_sim_cleanup.py --dry-run     # 预览
    python tools/chat_sim_cleanup.py               # 清理
    python tools/chat_sim_cleanup.py --since 2026-12-09T10:45
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

DATA = ROOT / "dist" / "output"
JOBS = DATA / "scheduler" / "jobs.json"
FACTS = DATA / "sessions" / "shared" / "context.json"
GOALS = DATA / "sessions" / "shared" / "goals.json"
WORKSPACE = DATA / "workspace"


def _parse(ts: str) -> str:
    """时间戳归一成可比较的字符串（UTC）。"""
    return str(ts or "")


def _newer(ts: str, since: str) -> bool:
    return bool(since) and _parse(ts) >= since


def _clean_jobs(since: str, dry_run: bool) -> int:
    if not JOBS.exists():
        return 0
    raw = json.loads(JOBS.read_text(encoding="utf-8"))
    jobs = raw if isinstance(raw, dict) else {}
    from yoai.scheduler.store import SchedulerStore
    store = SchedulerStore(JOBS.parent)
    n = 0
    for job_id, job in list(jobs.items()):
        if job.get("created_by") == "preset" or job_id == "heartbeat":
            continue                       # 预置任务，不动
        if not _newer(job.get("created_at", ""), since):
            continue
        name = job.get("name", "")
        if dry_run:
            print(f"  [预览] 删除定时任务 {job_id} · {name}")
        else:
            ok = store.delete(job_id)
            print(f"  {'已删除' if ok else '删除失败'} 定时任务 {job_id} · {name}")
        n += 1
    return n


def _clean_json_map(path: Path, label: str, since: str, dry_run: bool) -> int:
    if not path.exists():
        return 0
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        return 0
    hits = [k for k, v in raw.items()
            if isinstance(v, dict) and _newer(v.get("created_at", ""), since)]
    if not hits:
        return 0
    for k in hits:
        title = raw[k].get("title") or raw[k].get("value") or ""
        if dry_run:
            print(f"  [预览] 删除{label} {k} · {str(title)[:40]}")
        else:
            raw.pop(k, None)
    if not dry_run and hits:
        path.write_text(json.dumps(raw, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8")
        print(f"  已删除{label} {len(hits)} 条")
    return len(hits)


def _clean_workspace(since: str, dry_run: bool) -> int:
    if not WORKSPACE.is_dir():
        return 0
    n = 0
    for f in sorted(WORKSPACE.rglob("*")):
        if not f.is_file():
            continue
        mtime = __import__("datetime").datetime.fromtimestamp(
            f.stat().st_mtime, __import__("datetime").timezone.utc).isoformat()
        if not _newer(mtime, since):
            continue
        if dry_run:
            print(f"  [预览] 删除工作区文件 {f.relative_to(WORKSPACE)}")
        else:
            f.unlink()
            print(f"  已删除 工作区文件 {f.relative_to(WORKSPACE)}")
        n += 1
    return n


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--since", default="2026-12-09T10:45",
                    help="早于这个时间创建的算用户真实数据，不动")
    args = ap.parse_args()
    since = args.since

    print(f"清理范围：{since} 之后新建的产物\n")
    jobs = _clean_jobs(since, args.dry_run)
    facts = _clean_json_map(FACTS, "记忆事实", since, args.dry_run)
    goals = _clean_json_map(GOALS, "目标", since, args.dry_run)
    files = _clean_workspace(since, args.dry_run)

    total = jobs + facts + goals + files
    if not total:
        print("没有需要清理的副作用")
    else:
        print(f"\n共处理：定时任务 {jobs} / 记忆事实 {facts} / 目标 {goals} / 工作区文件 {files}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
