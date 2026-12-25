"""夜跑记忆专项接力守护：等主夜跑 Stage B 彻底结束后，自动跑 44 题记忆评测并出独立报告。"""
from __future__ import annotations

import ctypes
import datetime
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BR = ROOT / "bench_results"
REPORT_DIR = BR / "night_run_report"
LOG = REPORT_DIR / "memory_followup.log"
PY_EXE = r"C:\Users\sheng\AppData\Local\Programs\Python\Python314\python.exe"
ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001


def log(msg: str) -> None:
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(f"[{datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n")


def prevent_sleep(on: bool) -> None:
    try:
        ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if on else 0))
    except Exception:
        pass


def stage_b_running_or_unfinished() -> bool:
    # 1) 查进程（仅限 python 进程）
    ps = ("Get-CimInstance Win32_Process | Where-Object { $_.Name -like 'python*.exe' -and "
          "$_.CommandLine -and $_.CommandLine.Contains('run_agentic_extended.py') } | "
          "ForEach-Object { $_.ProcessId }")
    out = subprocess.run(["powershell.exe", "-NoProfile", "-Command", ps],
                         capture_output=True, text=True, timeout=30,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    if [x for x in out.splitlines() if x.strip()]:
        return True
    # 2) 看主守护进程是否已写出全部完成标记，或者 Stage B 结果已达 80 题
    log_txt = ""
    main_log = REPORT_DIR / "overnight.log"
    if main_log.exists():
        log_txt = main_log.read_text(encoding="utf-8", errors="ignore")
    if "ALL_NIGHT_TASKS_COMPLETED" in log_txt:
        return False
    p = BR / "agentic_extended_night_v1.json"
    if p.exists():
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            if len(d.get("details", [])) >= 80:
                return False
        except Exception:
            pass
    return True


def write_mem_report() -> Path:
    p = BR / "memory_extended_night_v1.json"
    tnow = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    lines = ["# Dots `dots3-note-prev` 记忆与上下文保持专项评测报告（44 题，0 裁判 token）\n", f"- 生成时间：{tnow}"]
    if p.exists():
        d = json.loads(p.read_text(encoding="utf-8"))
        s = d.get("summary", {})
        ov = s.get("overall", {})
        lines.append(f"- 总分：**{ov.get('passed')}/{ov.get('total')}（{round(ov.get('acc', 0)*100, 2)}%）**\n")
        lines.append("| 维度 | 通过/总数 | 准确率 |")
        lines.append("|---|---:|---:|")
        for cat, row in sorted(s.get("by_category", {}).items()):
            lines.append(f"| {cat} | {row['passed']}/{row['total']} | {round(row['acc']*100, 2)}% |")
        fails = [x for x in d.get("details", []) if not x.get("pass")]
        lines.append(f"\n## 未通过明细（{len(fails)} 题）\n")
        for f in fails:
            lines.append(f"- `{f['name']}`（{f['category']}）：{str(f.get('reason', ''))[:200]}")
    else:
        lines.append("- 未找到结果文件。")
    out = REPORT_DIR / "Dots_记忆专项评测报告.md"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    (REPORT_DIR / "MEMORY_DONE.json").write_text(json.dumps({"done_at": tnow, "report": str(out)}, ensure_ascii=False), encoding="utf-8")
    return out


def main() -> None:
    log("记忆专项接力守护启动，等待 80 题多轮评测结束...")
    t0 = time.time()
    while time.time() - t0 < 5 * 3600:
        try:
            if not stage_b_running_or_unfinished():
                log("确认 Stage B 已结束，开始记忆专项评测（44 题）")
                break
        except Exception as exc:  # noqa: BLE001
            log(f"轮询异常（继续等）：{exc}")
        time.sleep(30)
    else:
        log("等待超时，退出接力守护")
        return

    prevent_sleep(True)
    try:
        cmd = [PY_EXE, "bench/run_memory_extended.py", "--tag", "night_v1", "--max-minutes", "45", "--workers", "2"]
        with open(LOG, "a", encoding="utf-8") as lf:
            p = subprocess.Popen(cmd, cwd=str(ROOT), stdout=lf, stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW)
            rc = p.wait()
        log(f"记忆评测进程退出码={rc}，开始生成报告")
        out = write_mem_report()
        log(f"记忆专项报告已生成：{out}")
    finally:
        prevent_sleep(False)


if __name__ == "__main__":
    main()
