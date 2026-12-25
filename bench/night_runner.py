"""无人值守夜跑主控（1 + 3 套餐：BFCL 大样本 A/B + 80 题多轮 Agent 扩展评测）。

- 等待白天小评测进程全部退出后再启动（绝不并发抢同一 key 限速）
- SetThreadExecutionState 临时防止系统休眠（允许屏幕熄灭），结束恢复原策略
- BFCL 用官方脚本内建断点续跑与 infra_failed 补跑；扩展多轮脚本自带断点落盘
- 全部完成后自动计算 Wilson 95% CI 与 McNemar 精确配对检验，输出晨间报告与反馈数据附件
"""
from __future__ import annotations

import argparse
import ctypes
import datetime
import json
import math
import os
import statistics
import subprocess
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BENCH_RESULTS = ROOT / "bench_results"
REPORT_DIR = BENCH_RESULTS / "night_run_report"
REPORT_DIR.mkdir(parents=True, exist_ok=True)
LOG_PATH = REPORT_DIR / "overnight.log"

PY_EXE = r"C:\Users\sheng\AppData\Local\Programs\Python\Python314\python.exe"

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001


def log(msg: str) -> None:
    line = f"[{datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    with open(LOG_PATH, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def prevent_sleep(enable: bool) -> None:
    try:
        flags = ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if enable else 0)
        ctypes.windll.kernel32.SetThreadExecutionState(flags)
    except Exception:  # noqa: BLE001
        pass


def list_matching_procs(patterns: list[str]) -> list[str]:
    """查询正在运行评测脚本的 python 进程（限定 python 进程避免 shell 自匹配）。"""
    ps_code = (
        "Get-CimInstance Win32_Process | Where-Object { $_.Name -like 'python*.exe' -and $_.CommandLine -and ("
        + " -or ".join(f"$_.CommandLine.Contains('{p}')" for p in patterns)
        + ") } | ForEach-Object { \"$($_.ProcessId)|$($_.CommandLine)\" }"
    )
    try:
        out = subprocess.run(["powershell.exe", "-NoProfile", "-Command", ps_code],
                             capture_output=True, text=True, timeout=30).stdout
    except Exception:
        return []
    found = []
    my_pid = str(os.getpid())
    for line in out.splitlines():
        if "|" not in line:
            continue
        pid, cmd = line.split("|", 1)
        if pid.strip() == my_pid:
            continue
        if "night_runner.py" in cmd:
            continue
        found.append(line.strip())
    return found


def wait_for_daytime_bench(timeout_s: float = 3600.0) -> None:
    pats = ["dots_v3_s30_ab", "dots_full_v1"]
    t0 = time.time()
    while time.time() - t0 < timeout_s:
        procs = list_matching_procs(pats)
        if not procs:
            log("白天小评测进程已全部退出，可以启动夜跑。")
            return
        log(f"等待白天小评测结束（剩余 {len(procs)} 个相关进程）...")
        time.sleep(15)
    log("WARNING: 等待超时，仍未确认小评测退出，夜跑按超时保护退出以免撞限速。")
    raise RuntimeError("daytime bench still running after timeout")


def run_cmd_with_resume(cmd: list[str], done_check, max_restarts: int, label: str) -> int:
    restarts = 0
    while True:
        log(f"启动 {label}（第 {restarts + 1} 次尝试）：{' '.join(cmd)}")
        with open(LOG_PATH, "a", encoding="utf-8") as lf:
            p = subprocess.Popen(cmd, cwd=str(ROOT), stdout=lf, stderr=subprocess.STDOUT,
                                 creationflags=subprocess.CREATE_NO_WINDOW)
            rc = p.wait()
        n_done = done_check()
        log(f"{label} 退出码={rc}，当前已完成题次/题数={n_done}，重启次数={restarts}")
        if done_check.ok and n_done >= done_check.target:
            return 0
        if restarts >= max_restarts:
            return rc if rc != 0 else 0
        restarts += 1
        time.sleep(30)


def run_stage_a_bfcl() -> None:
    cats = "simple_python,multiple,parallel,parallel_multiple,live_simple,live_multiple,live_irrelevance,live_relevance"
    tag = "dots_night_bfcl_8c60"
    out_file = BENCH_RESULTS / f"bfcl_public_{tag}.json"
    expected_total = 7 * 60 + 18  # 438 题 × 2 模式 = 876 题次
    target = expected_total * 2 - 18 * 2  # = 876

    def count_done() -> int:
        if not out_file.exists():
            return 0
        try:
            d = json.loads(out_file.read_text(encoding="utf-8"))
            return sum(1 for x in d.get("details", []) if not x.get("infra_failed"))
        except Exception:
            return 0

    count_done.target = target  # type: ignore[attr-defined]
    count_done.ok = True  # type: ignore[attr-defined]

    cmd = [
        PY_EXE, "bench/run_bfcl_public.py",
        "--categories", cats, "--limit", "60", "--seed", "20261227",
        "--modes", "raw,yoai", "--tag", tag, "--max-minutes", "240",
    ]
    # 若达到 max-minutes 正常退出（rc=0）但未满 876，也最多再自动续跑 3 次把剩余补完
    run_cmd_with_resume(cmd, count_done, max_restarts=3, label="夜跑StageA BFCL 876题次")


def run_stage_b_agentic() -> None:
    tag = "night_v1"
    out_file = BENCH_RESULTS / f"agentic_extended_{tag}.json"

    def count_done() -> int:
        if not out_file.exists():
            return 0
        try:
            d = json.loads(out_file.read_text(encoding="utf-8"))
            return len(d.get("details", []))
        except Exception:
            return 0

    count_done.target = 80  # type: ignore[attr-defined]
    count_done.ok = True  # type: ignore[attr-defined]

    cmd = [PY_EXE, "bench/run_agentic_extended.py", "--tag", tag, "--max-minutes", "90", "--workers", "2"]
    run_cmd_with_resume(cmd, count_done, max_restarts=2, label="夜跑StageB 多轮Agent扩展80题")


# =====================================================================
# 统计与晨间报告生成（纯标准库）
# =====================================================================

def wilson_ci(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n <= 0:
        return (0.0, 0.0)
    p = k / n
    denom = 1 + z * z / n
    center = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (max(0.0, center - half), min(1.0, center + half))


def mcnemar_exact_p(b: int, c: int) -> float:
    """双侧精确 McNemar：b=raw错yoai对(救回), c=raw对yoai错(退化)。"""
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)
    tail = sum(math.comb(n, i) for i in range(0, k + 1)) / (2 ** n)
    return min(1.0, 2.0 * tail)


def fmt_pct(p: float) -> str:
    return f"{p * 100:.2f}%"


def summarize_bfcl_file(path: Path, label: str) -> dict | None:
    if not path.exists():
        return None
    d = json.loads(path.read_text(encoding="utf-8"))
    det = d.get("details", [])
    det_map = {(x["mode"], x["id"]): x for x in det}
    ids = sorted({x["id"] for x in det})
    out: dict = {"label": label, "path": str(path), "summary": d.get("summary", {}), "modes": {}}
    for m in ("raw", "yoai"):
        scored = [x for x in det if x["mode"] == m and not x.get("infra_failed")]
        if not scored:
            continue
        p = sum(1 for x in scored if x["pass"])
        lo, hi = wilson_ci(p, len(scored))
        secs = [x["secs"] for x in scored]
        toks = [x["total_tokens"] for x in scored]
        cats = {}
        for x in scored:
            c = x["category"]
            cats.setdefault(c, [0, 0])
            cats[c][1] += 1
            if x["pass"]:
                cats[c][0] += 1
        out["modes"][m] = {
            "passed": p, "scored": len(scored), "acc": p / len(scored), "ci": (lo, hi),
            "infra": sum(1 for x in det if x["mode"] == m and x.get("infra_failed")),
            "avg_tok": sum(toks) / len(toks), "median_s": statistics.median(secs), "avg_s": sum(secs) / len(secs),
            "by_cat": cats,
        }
    if "raw" in out["modes"] and "yoai" in out["modes"]:
        b = c = 0  # b: raw错yoai对（救回）; c: raw对yoai错（退化）
        rescued, regressed = [], []
        for cid in ids:
            r, y = det_map.get(("raw", cid)), det_map.get(("yoai", cid))
            if not r or not y or r.get("infra_failed") or y.get("infra_failed"):
                continue
            if (not r["pass"]) and y["pass"]:
                b += 1
                rescued.append((cid, r, y))
            elif r["pass"] and (not y["pass"]):
                c += 1
                regressed.append((cid, r, y))
        out["paired"] = {
            "b_rescued": b, "c_regressed": c, "net": b - c,
            "p_value": mcnemar_exact_p(b, c),
            "rescued_details": [
                {"id": cid, "category": r["category"], "raw_secs": r["secs"], "raw_preview": r["content_preview"][:200],
                 "raw_calls": r["calls"], "yoai_calls": y["calls"]}
                for cid, r, y in rescued
            ],
            "regressed_ids": [cid for cid, _, _ in regressed],
        }
    return out


def write_reports() -> Path:
    tnow = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    night_bfcl = summarize_bfcl_file(BENCH_RESULTS / "bfcl_public_dots_night_bfcl_8c60.json", "夜跑大样本（新种子 seed=20261227，8 类各 60 题，live_relevance 全集 18 题）")
    mid_bfcl = summarize_bfcl_file(BENCH_RESULTS / "bfcl_public_dots_v3_s30_ab.json", "晚间中样本（seed=20261225，5 类各 30 题）")
    s10_bfcl = summarize_bfcl_file(BENCH_RESULTS / "bfcl_public_dots_v3_s10_ab.json", "晚间首测小样本（seed=20261225，5 类各 10 题）")

    ext_path = BENCH_RESULTS / "agentic_extended_night_v1.json"
    ext_data = json.loads(ext_path.read_text(encoding="utf-8")) if ext_path.exists() else {}
    ready_path = BENCH_RESULTS / "readiness_dots_full_v1.json"
    ready_data = json.loads(ready_path.read_text(encoding="utf-8")) if ready_path.exists() else {}
    ds_base_path = BENCH_RESULTS / "bfcl_public_v3_s10_ab.json"
    ds_s10 = summarize_bfcl_file(ds_base_path, "历史对照：DeepSeek-v4.1-flash 同种子 50 题")

    lines: list[str] = []
    lines.append(f"# Dots `dots3-note-prev` 夜跑大样本 & 多轮 Agent 评测晨间报告\n")
    lines.append(f"- 报告生成时间：{tnow}")
    lines.append("- 判分口径：**全程 0 裁判模型 token**，BFCL 使用官方 AST/relevance checker；多轮 Agent 使用沙盒终态/文件/调用日志本地规则核验。")
    lines.append("- 样本边界声明：以下为公开数据集本地抽样/自建沙盒场景实测，用于衡量模型能力与 YoAi harness 增益，**不等同于官方 BFCL 总榜 v4 或 τ-bench 官方提交分数**。\n")

    lines.append("## 一、核心结论速览\n")
    if night_bfcl and "raw" in night_bfcl["modes"]:
        m = night_bfcl["modes"]
        pr = night_bfcl["paired"]
        r_lo, r_hi = m["raw"]["ci"]
        y_lo, y_hi = m["yoai"]["ci"]
        sig = "统计显著（不是随机波动能解释的）" if pr["p_value"] < 0.05 else "样本内差异未达 0.05 显著水平（属正常波动范围）"
        lines.append(f"- **夜跑大样本 BFCL（{m['yoai']['scored'] + m['raw']['scored']} 题次配对）**：裸模型 **{fmt_pct(m['raw']['acc'])}**（{m['raw']['passed']}/{m['raw']['scored']}），YoAi harness **{fmt_pct(m['yoai']['acc'])}**（{m['yoai']['passed']}/{m['yoai']['scored']}）。")
        lines.append(f"- **harness 增益归因**：共救回裸模型错题 **{pr['b_rescued']}** 题、反向退化 **{pr['c_regressed']}** 题（净增 **{pr['net']:+d}** 题），McNemar 精确配对检验 **p = {pr['p_value']:.4g}** —— {sig}。")
        lines.append(f"- 95% 置信区间（Wilson）：裸模型 [{fmt_pct(r_lo)}, {fmt_pct(r_hi)}]，YoAi [{fmt_pct(y_lo)}, {fmt_pct(y_hi)}]；基础设施失败：raw {m['raw']['infra']} 次 / yoai {m['yoai']['infra']} 次。")
    if ext_data:
        ov = ext_data.get("summary", {}).get("overall", {})
        lines.append(f"- **多轮 Agent 扩展评测（80 题沙盒终态判分）**：总分 **{ov.get('passed', 0)}/{ov.get('total', 0)} = {fmt_pct(ov.get('acc', 0))}**（0 裁判 token）。")
    lines.append("")

    # BFCL 各批次对比
    lines.append("## 二、BFCL 工具调用各批次横向与配对对比\n")
    lines.append("| 批次 | 裸模型 raw | YoAi harness | harness 净增(救回-退化) | McNemar p 值 |")
    lines.append("|---|---:|---:|---:|---:|")
    for info in (night_bfcl, mid_bfcl, s10_bfcl):
        if info and "paired" in info and "raw" in info["modes"]:
            m, pr = info["modes"], info["paired"]
            lines.append(f"| {info['label'].split('（')[0]}（{m['raw']['scored']} 题） | {m['raw']['passed']}/{m['raw']['scored']} ({fmt_pct(m['raw']['acc'])}) | {m['yoai']['passed']}/{m['yoai']['scored']} ({fmt_pct(m['yoai']['acc'])}) | +{pr['net']}（+{pr['b_rescued']}/-{pr['c_regressed']}） | {pr['p_value']:.4g} |")
    if ds_s10 and "raw" in ds_s10["modes"]:
        m = ds_s10["modes"]
        lines.append(f"| 参考：DeepSeek-flash 历史同题基线（50 题） | {m['raw']['passed']}/{m['raw']['scored']} ({fmt_pct(m['raw']['acc'])}) | {m['yoai']['passed']}/{m['yoai']['scored']} ({fmt_pct(m['yoai']['acc'])}) | - | - |")
    lines.append("")

    if night_bfcl and "raw" in night_bfcl["modes"]:
        m = night_bfcl["modes"]
        lines.append("### 夜跑大样本分类明细\n")
        lines.append("| 类别 | raw 通过/题数 | yoai 通过/题数 | raw 平均耗时 | yoai 平均耗时 |")
        lines.append("|---|---:|---:|---:|---:|")
        for cat in sorted(set(m["raw"]["by_cat"]) | set(m["yoai"]["by_cat"])):
            r = m["raw"]["by_cat"].get(cat, [0, 0])
            y = m["yoai"]["by_cat"].get(cat, [0, 0])
            lines.append(f"| {cat} | {r[0]}/{r[1]} | {y[0]}/{y[1]} | - | - |")
        lines.append(f"\n中位耗时：raw **{m['raw']['median_s']:.2f}s** / yoai **{m['yoai']['median_s']:.2f}s**；平均总 token：raw {m['raw']['avg_tok']:.0f} / yoai {m['yoai']['avg_tok']:.0f}。\n")

        pr = night_bfcl["paired"]
        lines.append("### harness 救回题抽样（供反馈模型改进点）\n")
        for item in pr["rescued_details"][:12]:
            lines.append(f"- `{item['id']}`（{item['category']}）：裸模型耗时 {item['raw_secs']}s 未通过（输出预览：{item['raw_preview'][:90]!r}），YoAi 引导后调用 `{[c['name'] for c in item['yoai_calls']]}` 通过。")
        if pr["regressed_ids"]:
            lines.append(f"\n反向退化题号（供 harness 侧后续排查）：{', '.join(pr['regressed_ids'][:30])}")
        lines.append("")

    # 多轮部分
    if ready_data:
        lines.append("## 三、今晚多轮 Agent 标准对标结果（23 题）\n")
        for k in ("tool_choice_summary", "policy_summary", "office_summary"):
            if k in ready_data:
                lines.append(f"- `{k}`：{json.dumps(ready_data[k], ensure_ascii=False)}")
        lines.append("- 历史 DeepSeek-flash 同套最好成绩参考：tool_choice 15/16 (93.75%)、policy 4/4 (100%)、office avg_score 1.0。\n")

    if ext_data:
        lines.append("## 四、夜跑多轮 Agent 扩展评测明细（80 题，0 裁判 token）\n")
        s = ext_data.get("summary", {})
        lines.append("| 维度 | 通过/总数 | 准确率 |")
        lines.append("|---|---:|---:|")
        for cat, row in sorted(s.get("by_category", {}).items()):
            lines.append(f"| {cat} | {row['passed']}/{row['total']} | {fmt_pct(row['acc'])} |")
        ov = s.get("overall", {})
        lines.append(f"| **合计** | **{ov.get('passed')}/{ov.get('total')}** | **{fmt_pct(ov.get('acc', 0))}** |\n")
        fails = [d for d in ext_data.get("details", []) if not d.get("pass")]
        lines.append(f"### 未通过用例清单（共 {len(fails)} 题）\n")
        for f in sorted(fails, key=lambda x: x["category"]):
            lines.append(f"- `{f['name']}`（{f['category']}，{f.get('secs', 0)}s）：{str(f.get('reason', ''))[:180]}")

    report_md = REPORT_DIR / "Dots_夜跑成绩单报告.md"
    report_md.write_text("\n".join(lines) + "\n", encoding="utf-8")

    # 导出不含任何 API Key 的反馈 JSON（夜跑 BFCL + 多轮扩展）
    export = {
        "model": "dots3-note-prev",
        "generated_at": tnow,
        "note": "本地公开数据集/自建沙盒实测，0 裁判模型 token，非官方总榜提交分数",
        "night_bfcl_summary": (night_bfcl or {}).get("summary"),
        "night_bfcl_paired": {k: v for k, v in ((night_bfcl or {}).get("paired") or {}).items() if k != "rescued_details"},
        "agentic_extended_summary": ext_data.get("summary"),
    }
    (REPORT_DIR / "Dots_夜跑汇总数据.json").write_text(json.dumps(export, ensure_ascii=False, indent=2), encoding="utf-8")
    (REPORT_DIR / "DONE.json").write_text(json.dumps({
        "done_at": tnow, "report_md": str(report_md),
        "bfcl_night_overall": (night_bfcl or {}).get("summary", {}).get("overall", {}),
        "agentic_overall": ext_data.get("summary", {}).get("overall", {}),
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    log(f"晨间报告已生成：{report_md}")
    return report_md


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--report-only", action="store_true")
    args = ap.parse_args()
    if args.report_only:
        print(write_reports())
        return

    log("=== 夜跑守护进程启动 ===")
    prevent_sleep(True)
    try:
        wait_for_daytime_bench(timeout_s=3600)
        run_stage_a_bfcl()
        run_stage_b_agentic()
        write_reports()
        log("=== ALL_NIGHT_TASKS_COMPLETED ===")
    except Exception as exc:  # noqa: BLE001
        log(f"夜跑主流程异常：{traceback.format_exc()}")
        try:
            write_reports()
        except Exception:  # noqa: BLE001
            pass
    finally:
        prevent_sleep(False)
        log("已恢复系统电源休眠策略，守护进程退出。")


if __name__ == "__main__":
    main()
