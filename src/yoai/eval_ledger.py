"""评测结果账本与回归门禁。

统一记录：套件名 / 模型 / 时间 / 通过数 / 总分 / 耗时 / token 成本 / 失败轨迹摘要。
基线比较：总分下降或曾通过的任务退化 → 判定回归，CLI 返回非 0 供 CI/本地门禁使用。
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any


def _now_stamp() -> str:
    return time.strftime("%Y%m%d-%H%M%S")


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def summarize(suite: str, model: str, tasks: list[dict[str, Any]], *, meta: dict[str, Any] | None = None) -> dict[str, Any]:
    norm: list[dict[str, Any]] = []
    for raw in tasks:
        item = dict(raw)
        name = str(item.get("name") or item.get("task") or "task")
        ok = bool(item.get("ok"))
        norm.append({
            "name": name,
            "ok": ok,
            "secs": float(item.get("secs", 0) or 0),
            "detail": str(item.get("detail", "") or "")[:400],
            "error": str(item.get("error", "") or "")[:600],
            "final_preview": str(item.get("final_preview", "") or "")[:500],
            "tools": [str(t) for t in (item.get("tools") or [])][:20],
            "tokens": int(item.get("tokens", 0) or 0),
            "cost": float(item.get("cost", 0) or 0),
        })
    total = len(norm)
    passed = sum(1 for t in norm if t["ok"])
    # 若调用方给了显式 score（例如 LongMemEval accuracy），优先采用
    explicit_score = meta.get("score") if isinstance(meta, dict) else None
    score = float(explicit_score) if isinstance(explicit_score, (int, float)) else (passed / total if total else 0.0)
    return {
        "schema": 1,
        "suite": suite,
        "model": model,
        "created_at": _now_iso(),
        "passed": passed,
        "total": total,
        "score": round(score, 4),
        "secs": round(sum(t["secs"] for t in norm), 2),
        "tokens": sum(t["tokens"] for t in norm),
        "cost": round(sum(t["cost"] for t in norm), 6),
        "tasks": norm,
        "failures": [{"name": t["name"], "detail": t["detail"], "error": t["error"]}
                     for t in norm if not t["ok"]],
        "meta": meta or {},
    }


def write_report(report: dict[str, Any], out_dir: str | Path) -> Path:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    suite = str(report.get("suite", "eval")).replace("/", "_")
    model = str(report.get("model", "model")).replace("/", "_")
    path = out / f"{suite}-{model}-{_now_stamp()}.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    latest = out / f"latest-{suite}-{model}.json"
    latest.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def save_baseline(report: dict[str, Any], path: str | Path) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return p


def compare_to_baseline(report: dict[str, Any], baseline: dict[str, Any],
                        *, score_tolerance: float = 0.0) -> dict[str, Any]:
    """比较报告与基线：总分下降，或基线里通过的任务现在失败，都算回归。"""
    regressions: list[str] = []
    cur_score = float(report.get("score", 0) or 0)
    base_score = float(baseline.get("score", 0) or 0)
    if cur_score + score_tolerance < base_score:
        regressions.append(f"总分下降：{base_score:.4f} -> {cur_score:.4f}")
    base_tasks = {str(t.get("name")): t for t in baseline.get("tasks", []) if isinstance(t, dict)}
    cur_tasks = {str(t.get("name")): t for t in report.get("tasks", []) if isinstance(t, dict)}
    for name, bt in base_tasks.items():
        if not bt.get("ok"):
            continue
        ct = cur_tasks.get(name)
        if ct is None:
            regressions.append(f"任务缺失：{name}")
        elif not ct.get("ok"):
            regressions.append(f"任务回归：{name}（基线通过，本次失败）")
    for name, ct in base_tasks.items():
        if ct.get("ok"):
            continue
        nt = cur_tasks.get(name)
        if nt and nt.get("ok"):
            continue
    return {
        "ok": not regressions,
        "baseline_score": base_score,
        "current_score": cur_score,
        "regressions": regressions,
    }