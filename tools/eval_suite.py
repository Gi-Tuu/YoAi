#!/usr/bin/env python3
"""统一评测入口 + 回归门禁。

套件：
  offline  快速确定性回归（不联网、不调模型，CI 默认跑这个）
  harness  智能体能力放大器门禁（工具韧性/验收返工/任务工作台/子代理隔离/上下文治理）
  coding   代码工具真模型小基准（固定种子仓库，落盘状态客观判分）
  memory   LongMemEval 增量跑 + 评分（需要模型配置；结果按 accuracy 记分）
  disclosure 渐进披露对比（全量 schema vs 按需披露，工具选择准确率 + schema 开销）

每条结果写入 bench_results/registry/<suite>-<model>-<time>.json（含失败轨迹摘要、
耗时、token 成本），可指定基线做回归比较；退化时退出码为 1。
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from yoai.eval_ledger import compare_to_baseline, save_baseline, summarize, write_report  # noqa: E402

OFFLINE_TARGETS = [
    "tests/test_permission_levels.py",
    "tests/test_context_compaction.py",
    "tests/test_model_adapters.py",
    "tests/test_responses_adapter.py",
    "tests/test_run_checkpoints.py",
    "tests/test_security_guards.py",
    "tests/test_eval_ledger.py",
    "tests/test_tauri_runtime.py",
]

# 智能体能力放大器（harness）能力门禁：固定、确定性、不调模型。每次改 harness
# （任务工作台/验收返工/工具韧性/子代理隔离/上下文治理等）都对照基线跑一遍，
# 退化直接非 0 退出，避免“凭感觉说变强”。
HARNESS_TARGETS = [
    "tests/test_tool_resilience.py",
    "tests/test_disclosure_bench.py",
    "tests/test_verify_repair.py",
    "tests/test_self_check.py",
    "tests/test_core_lock.py",
    "tests/test_task_board.py",
    "tests/test_tool_filter.py",
    "tests/test_subagent.py",
    "tests/test_context_compaction.py",
    "tests/test_security_guards.py",
    "tests/test_permission_levels.py",
]


def _run(cmd: list[str], *, timeout: float = 1800, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True,
                          timeout=timeout, env=env)


def _run_pytest_targets(suite: str, model: str, targets: list[str]) -> dict:
    tasks = []
    for rel in targets:
        path = ROOT / rel
        if not path.exists():
            tasks.append({"name": rel, "ok": False, "error": "测试文件不存在"})
            continue
        t0 = time.time()
        proc = _run([sys.executable, "-m", "pytest", "-q", rel, "--tb=short"], timeout=300)
        out = (proc.stdout or "") + "\n" + (proc.stderr or "")
        m = re.search(r"(\d+) passed", out)
        passed = int(m.group(1)) if m else 0
        ok = proc.returncode == 0 and passed > 0
        tasks.append({
            "name": path.stem, "ok": ok, "secs": round(time.time() - t0, 2),
            "detail": f"{passed} passed" if ok else out[-500:],
            "error": "" if ok else out[-600:],
        })
    return summarize(suite, model, tasks)


def run_offline(_args) -> dict:
    return _run_pytest_targets("offline", "offline-tests", OFFLINE_TARGETS)


def run_harness(_args) -> dict:
    return _run_pytest_targets("harness", "harness-offline", HARNESS_TARGETS)


def run_coding(args) -> dict:
    model = args.model or "openai"
    with tempfile.TemporaryDirectory(prefix="yoai-eval-coding-") as td:
        out_file = Path(td) / "coding.json"
        cmd = [sys.executable, str(ROOT / "tools" / "coding_bench.py"),
               "--data-dir", str(args.data_dir), "--model-id", model,
               "--json-out", str(out_file)]
        if args.only:
            cmd += ["--only", args.only]
        proc = _run(cmd, timeout=1800)
        if not out_file.exists():
            return summarize("coding", model, [{
                "name": "coding_bench", "ok": False,
                "detail": ((proc.stdout or "") + (proc.stderr or ""))[-500:],
                "error": "coding_bench 未生成结构化结果",
            }])
        raw = json.loads(out_file.read_text(encoding="utf-8"))
    tasks = []
    for item in raw.get("tasks", []):
        tasks.append({
            "name": str(item.get("task", "")), "ok": bool(item.get("ok")),
            "secs": float(item.get("secs", 0) or 0),
            "detail": str(item.get("detail", "")),
            "error": str(item.get("error", "")),
            "final_preview": str(item.get("final_preview", "")),
            "tools": item.get("tools", []),
            "tokens": int(item.get("tokens", 0) or 0),
        })
    return summarize("coding", model, tasks, meta={"data_dir": str(args.data_dir)})


def run_memory(args) -> dict:
    model = args.model or "openai"
    data = Path(args.longmem_data)
    if not data.exists():
        return summarize("memory", model, [{
            "name": "longmemeval", "ok": False,
            "error": f"找不到数据集：{data}（可用 --longmem-data 指定）",
        }])
    with tempfile.TemporaryDirectory(prefix="yoai-eval-lme-") as td:
        out = Path(td)
        inc = [sys.executable, str(ROOT / "bench" / "run_longmemeval_incremental.py"),
               "--data", str(data), "--limit", str(args.limit), "--out", str(out)]
        p1 = _run(inc, timeout=3600)
        hyp = out / "hypotheses.jsonl"
        if not hyp.exists():
            return summarize("memory", model, [{
                "name": "longmemeval", "ok": False,
                "error": "增量运行未产出 hypotheses.jsonl：" + ((p1.stdout or "") + (p1.stderr or ""))[-500:],
            }])
        sc = [sys.executable, str(ROOT / "bench" / "score_longmemeval.py"),
              "--hyp", str(hyp), "--ref", str(data), "--out", str(out)]
        p2 = _run(sc, timeout=1200)
        score_path = out / "score.json"
        if not score_path.exists():
            return summarize("memory", model, [{
                "name": "longmemeval", "ok": False,
                "error": "评分未产出 score.json：" + ((p2.stdout or "") + (p2.stderr or ""))[-500:],
            }])
        score = json.loads(score_path.read_text(encoding="utf-8"))
    by_type = score.get("by_type") or {}
    tasks = [{"name": f"longmemeval:{k}", "ok": True, "detail": f"acc={v.get('acc', 0):.4f} n={v.get('n', 0)}",
              "secs": 0} for k, v in by_type.items()]
    if not tasks:
        tasks = [{"name": "longmemeval", "ok": True, "detail": f"acc={score.get('accuracy', 0):.4f}"}]
    return summarize("memory", model, tasks, meta={
        "score": float(score.get("accuracy", 0) or 0),
        "judge_model": score.get("judge_model", ""),
        "judge_note": score.get("judge_note", ""),
        "n": score.get("n", 0),
    })


def run_disclosure(args) -> dict:
    model = args.model or "configured"
    with tempfile.TemporaryDirectory(prefix="yoai-eval-disclosure-") as td:
        out_file = Path(td) / "disclosure.json"
        cmd = [sys.executable, str(ROOT / "tools" / "disclosure_bench.py"),
               "--data-dir", str(args.data_dir), "--json-out", str(out_file),
               "--model-label", model]
        if args.only:
            cmd += ["--only", args.only]
        proc = _run(cmd, timeout=1800)
        if not out_file.exists():
            return summarize("disclosure", model, [{
                "name": "disclosure_bench", "ok": False,
                "detail": ((proc.stdout or "") + (proc.stderr or ""))[-500:],
                "error": "disclosure_bench 未生成结构化结果",
            }])
        raw = json.loads(out_file.read_text(encoding="utf-8"))
    summary = raw.get("summary") or {}
    tasks = []
    for row in raw.get("rows", []):
        f, d = row.get("full") or {}, row.get("disclosure") or {}
        tasks.append({
            "name": str(row.get("task", "")),
            "ok": bool(f.get("ok")) and bool(d.get("ok")),
            "secs": 0,
            "detail": f"full={'OK' if f.get('ok') else 'FAIL'} disclosure={'OK' if d.get('ok') else 'FAIL'}",
            "error": (f.get("error") or "") + ((" | " + d.get("error")) if d.get("error") else ""),
        })
    return summarize("disclosure", model, tasks, meta={
        "full": summary.get("full"),
        "disclosure": summary.get("disclosure"),
        "schema_reduction": summary.get("schema_reduction"),
        "recommend_default_on": summary.get("recommend_default_on"),
        "elapsed_s": raw.get("elapsed_s"),
    })


def main() -> int:
    ap = argparse.ArgumentParser(description="YoAi 统一评测与回归门禁")
    ap.add_argument("--suite", choices=["offline", "harness", "coding", "memory", "disclosure"],
                    default="offline")
    ap.add_argument("--model", default="", help="模型标签（coding 默认 openai）")
    ap.add_argument("--data-dir", default=str(ROOT / "dist" / "output"))
    ap.add_argument("--model-id", default="", help="memory 的模型 id（传给 run_longmemeval_incremental）")
    ap.add_argument("--only", default="")
    ap.add_argument("--limit", type=int, default=30)
    ap.add_argument("--longmem-data", default=str(ROOT / "bench_data" / "longmemeval_oracle.json"))
    ap.add_argument("--out", default=str(ROOT / "bench_results" / "registry"))
    ap.add_argument("--baseline-file", default="", help="基线 JSON 路径")
    ap.add_argument("--update-baseline", action="store_true", help="把本次结果写成基线")
    ap.add_argument("--check", action="store_true", help="与基线比较，退化则退出码 1")
    ap.add_argument("--score-tolerance", type=float, default=0.0)
    args = ap.parse_args()

    if args.suite == "offline":
        report = run_offline(args)
    elif args.suite == "harness":
        report = run_harness(args)
    elif args.suite == "coding":
        report = run_coding(args)
    elif args.suite == "disclosure":
        report = run_disclosure(args)
    else:
        report = run_memory(args)

    path = write_report(report, args.out)
    print(f"[eval] {report['suite']} score={report['score']} passed={report['passed']}/{report['total']} "
          f"tokens={report['tokens']} -> {path}")
    for fail in report.get("failures", []):
        print(f"  [FAIL] {fail['name']}: {fail.get('detail', '')[:200]}")

    baseline_path = Path(args.baseline_file) if args.baseline_file else (
        ROOT / "evals" / f"baseline-{args.suite}.json")
    if args.update_baseline:
        save_baseline(report, baseline_path)
        print(f"[eval] 基线已更新 -> {baseline_path}")
        return 0
    if args.check:
        if not baseline_path.exists():
            print(f"[eval] 找不到基线：{baseline_path}（先 --update-baseline）", file=sys.stderr)
            return 2
        baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
        diff = compare_to_baseline(report, baseline, score_tolerance=args.score_tolerance)
        if diff["ok"]:
            print(f"[eval] 无回归：{diff['baseline_score']:.4f} -> {diff['current_score']:.4f}")
            return 0
        print(f"[eval] 检测到回归：{diff['baseline_score']:.4f} -> {diff['current_score']:.4f}", file=sys.stderr)
        for line in diff["regressions"]:
            print(f"  - {line}", file=sys.stderr)
        return 1
    return 0 if report["passed"] == report["total"] else 1


if __name__ == "__main__":
    raise SystemExit(main())