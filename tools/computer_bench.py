"""真机电脑操控基准：在真实 Windows 桌面上跑一组小型本地任务，记录步数、耗时、token 与自校验结果。

用法（需本机已配置模型网关，建议先关闭无关窗口）：
    python tools/computer_bench.py [--only notepad_save,explorer_rename] [--steps 8] [--limit 90]

注意：会真实移动鼠标键盘、创建/删除临时文件并打开/关闭“记事本、资源管理器、计算器、画图”窗口。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

DATA_DIR = Path(os.environ.setdefault("YOAI_DATA_DIR", str(ROOT / "dist" / "output")))


def _load_env() -> None:
    from yoai.model_config import ModelConfig

    ModelConfig(DATA_DIR).apply_to_env()


def _find_window(*title_parts: str, process: str = "") -> int:
    from yoai import computer_tools as ct

    try:
        data = json.loads(ct.window_list(limit=80))
    except Exception:
        return 0
    proc = process.lower()
    for w in data.get("windows", []):
        wtitle = str(w.get("title", ""))
        wproc = str(w.get("process", "")).lower()
        if wtitle.strip() in ("Program Manager", "NVIDIA GeForce Overlay"):
            continue
        if proc and wproc == proc and wtitle.strip():
            return int(w.get("handle", 0) or 0)
        if title_parts and any(part in wtitle for part in title_parts):
            return int(w.get("handle", 0) or 0)
    return 0


def _wait_window(*title_parts: str, process: str = "", timeout_s: float = 10.0) -> int:
    from yoai import computer_tools as ct

    end = time.time() + timeout_s
    while time.time() < end:
        hwnd = _find_window(*title_parts, process=process)
        if hwnd:
            try:
                ct.window_action("activate_window", handle=hwnd)
            except Exception:
                pass
            time.sleep(0.4)
            return hwnd
        time.sleep(0.25)
    return 0


def _close_window(*title_parts: str, process: str = "") -> None:
    from yoai import computer_tools as ct

    hwnd = _find_window(*title_parts, process=process)
    if hwnd:
        try:
            ct.window_action("close_window", handle=hwnd)
        except Exception:
            pass
        time.sleep(0.3)


def _kill_images(*names: str) -> None:
    for name in names:
        subprocess.run(["taskkill", "/IM", name, "/F"], stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, check=False)


def _kill_pid(pid: int) -> None:
    if pid:
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)


def _launch(exe: str, *args: str) -> int:
    proc = subprocess.Popen([exe, *args], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return int(proc.pid)


class Task:
    def __init__(self, name: str, goal: str, setup: Callable[[], None],
                 verify: Callable[[dict[str, Any]], tuple[bool, str]],
                 cleanup: Callable[[], None], perception: str = "auto") -> None:
        self.name = name
        self.goal = goal
        self.setup = setup
        self.verify = verify
        self.cleanup = cleanup
        self.perception = perception


def _clipboard_text() -> str:
    try:
        import tkinter

        r = tkinter.Tk()
        r.withdraw()
        try:
            return str(r.clipboard_get())
        finally:
            r.destroy()
    except Exception:
        return ""


def build_tasks(work: Path) -> list[Task]:
    state: dict[str, Any] = {}

    # 1) 记事本：输入中文并保存到指定文件
    save_dir = work / "save"
    save_dir.mkdir(parents=True, exist_ok=True)
    target = save_dir / "notepad.txt"
    if target.exists():
        target.unlink()

    def setup_notepad_save() -> None:
        if _find_window(process="notepad.exe"):
            raise RuntimeError("已有记事本窗口打开，跳过以免干扰")
        state["notepad_pid"] = _launch("notepad.exe")
        if not _wait_window("记事本", "Notepad", process="notepad.exe"):
            raise RuntimeError("记事本未启动")

    def verify_notepad_save(_res: dict[str, Any]) -> tuple[bool, str]:
        if not target.is_file():
            return False, "目标文件不存在"
        text = target.read_text(encoding="utf-8", errors="replace").strip()
        ok = "YoAi真实基准 2026" in text or "YoAi 真实基准 2026" in text or "YoAi真实基准2026" in text
        return ok, f"文件内容={text[:60]!r}"

    def cleanup_notepad() -> None:
        _close_window("记事本", "Notepad", process="notepad.exe")
        _kill_images("notepad.exe")
        state.pop("notepad_pid", None)

    # 2) 资源管理器：新建文件夹并重命名
    exp_dir = work / "explorer"
    if exp_dir.exists():
        shutil.rmtree(exp_dir, ignore_errors=True)
    exp_dir.mkdir(parents=True, exist_ok=True)
    folder_a = exp_dir / "yoai_bench_created"
    folder_b = exp_dir / "yoai_bench_renamed"

    def setup_explorer() -> None:
        if _find_window(str(exp_dir), "资源管理器"):
            raise RuntimeError("已有资源管理器窗口打开，跳过以免干扰")
        state["explorer_title"] = exp_dir.name
        _launch("explorer.exe", str(exp_dir))
        if not _wait_window(exp_dir.name, timeout_s=8.0):
            if not _wait_window("资源管理器", "explorer.exe 窗口", "Explorer", timeout_s=4.0):
                raise RuntimeError("资源管理器窗口未出现")

    def verify_explorer(_res: dict[str, Any]) -> tuple[bool, str]:
        if folder_b.is_dir() and not folder_a.is_dir():
            return True, "已重命名为 yoai_bench_renamed"
        if folder_a.is_dir() or folder_b.is_dir():
            return True, f"目录已创建（a={folder_a.is_dir()}, b={folder_b.is_dir()}）"
        return False, "未找到新建文件夹"

    def cleanup_explorer() -> None:
        _close_window(exp_dir.name)
        _close_window("资源管理器", "Explorer")

    # 3) 计算器：123*456
    def setup_calc() -> None:
        if _find_window("计算器", "Calculator", process="CalculatorApp.exe"):
            raise RuntimeError("已有计算器窗口打开，跳过以免干扰")
        state["calc_pid"] = _launch("calc.exe")
        if not _wait_window("计算器", "Calculator", process="CalculatorApp.exe"):
            raise RuntimeError("计算器未启动")

    def verify_calc(_res: dict[str, Any]) -> tuple[bool, str]:
        from yoai import computer_tools as ct

        try:
            tree = json.loads(ct.desktop_tree(max_elements=120))
            names = " ".join(str(e.get("name", "")) for e in tree.get("elements", []))
        except Exception:
            names = ""
        ok = "56088" in names or "56,088" in names
        return ok, "界面含 56088" if ok else "界面未读到 56088"

    def cleanup_calc() -> None:
        _close_window("计算器", "Calculator", process="CalculatorApp.exe")
        _kill_images("CalculatorApp.exe", "Calculator.exe", "calc.exe")
        state.pop("calc_pid", None)

    # 4) 延迟出现窗口 + wait_until + 输入复制
    def setup_delayed() -> None:
        if _find_window(process="notepad.exe"):
            raise RuntimeError("已有记事本窗口打开，跳过以免干扰")
        try:
            import tkinter

            r = tkinter.Tk()
            r.withdraw()
            r.clipboard_clear()
            r.clipboard_append("")
            r.update()
            r.destroy()
        except Exception:
            pass

        def later() -> None:
            time.sleep(2.5)
            state["delay_pid"] = _launch("notepad.exe")

        threading.Thread(target=later, daemon=True).start()

    def verify_delayed(_res: dict[str, Any]) -> tuple[bool, str]:
        text = _clipboard_text().strip()
        return ("arrived" in text), f"剪贴板={text[:60]!r}"

    def cleanup_delayed() -> None:
        _close_window("记事本", "Notepad", process="notepad.exe")
        _kill_images("notepad.exe")
        state.pop("delay_pid", None)

    # 5) 画图：实时拖拽画线
    def setup_paint() -> None:
        if _find_window("画图", "Paint", process="mspaint.exe"):
            raise RuntimeError("已有画图窗口打开，跳过以免干扰")
        state["paint_pid"] = _launch("mspaint.exe")
        if not _wait_window("画图", "Paint", process="mspaint.exe"):
            raise RuntimeError("画图未启动")
        time.sleep(0.6)

    def verify_paint(res: dict[str, Any]) -> tuple[bool, str]:
        dragged = bool(res.get("_drag_ok"))
        mode = (res.get("perception") or {}).get("mode")
        return (dragged and mode == "realtime"), f"drag={dragged}, mode={mode}"

    def cleanup_paint() -> None:
        _close_window("画图", "Paint", process="mspaint.exe")
        _kill_images("mspaint.exe")
        state.pop("paint_pid", None)

    return [
        Task("notepad_save",
             f"在记事本里输入文字：YoAi真实基准 2026 ，然后保存到文件 {target}（另存为对话框可清空文件名框后输入完整路径）",
             setup_notepad_save, verify_notepad_save, cleanup_notepad),
        Task("explorer_rename",
             "在当前文件资源管理器窗口里新建一个文件夹，并把它重命名为 yoai_bench_renamed",
             setup_explorer, verify_explorer, cleanup_explorer),
        Task("calc_math",
             "用计算器计算 123 * 456，让屏幕显示出结果",
             setup_calc, verify_calc, cleanup_calc),
        Task("wait_delayed_notepad",
             "先等标题含“Notepad”或“记事本”的窗口出现（可用 wait_until 条件等待），然后在里面输入 arrived，再按 Ctrl+A 全选并 Ctrl+C 复制",
             setup_delayed, verify_delayed, cleanup_delayed),
        Task("paint_drag_line",
             "在画图程序的白色画布上，用拖拽从左侧空白处拖到右侧空白处画一条线",
             setup_paint, verify_paint, cleanup_paint, perception="auto"),
    ]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="")
    ap.add_argument("--steps", type=int, default=8)
    ap.add_argument("--limit", type=int, default=90)
    ap.add_argument("--out", default=str(ROOT / "benchmarks" / f"computer_bench_{time.strftime('%Y%m%d-%H%M%S')}.json"))
    args = ap.parse_args()

    _load_env()
    from yoai import computer_agent as ca
    from yoai import computer_tools as ct
    from yoai.models.openai_compat_adapter import OpenAICompatAdapter

    if not ct.IS_WINDOWS:
        print("仅支持 Windows", file=sys.stderr)
        return 2

    work = Path(tempfile.gettempdir()) / "yoai_bench"
    work.mkdir(parents=True, exist_ok=True)
    tasks = build_tasks(work)
    only = {x.strip() for x in args.only.split(",") if x.strip()}
    if only:
        tasks = [t for t in tasks if t.name in only]

    # 旁路记录每步动作与批处理返回，便于统计动作序列和失败原因（不改变执行逻辑）
    recorded: list[dict[str, Any]] = []
    batches: list[dict[str, Any]] = []
    _orig_batch = ct.computer_batch

    def _recording_batch(payload: Any) -> str:
        items: list[Any] = []
        try:
            data = json.loads(payload) if isinstance(payload, str) else payload
            if isinstance(data, dict):
                data = data.get("steps") or data.get("actions") or []
            if isinstance(data, list):
                items = data
        except Exception:
            pass
        for s in items:
            if isinstance(s, dict):
                recorded.append(dict(s))
        out = _orig_batch(payload)
        try:
            msg = json.loads(out) if isinstance(out, str) else out
        except Exception:
            msg = {"raw": str(out)[:300]}
        short = {k: msg.get(k) for k in ("ok", "executed", "total", "error", "message", "error_code") if k in msg} if isinstance(msg, dict) else {"raw": msg}
        batches.append({"actions": items, "result": short})
        return out

    ct.computer_batch = _recording_batch
    results: list[dict[str, Any]] = []
    for task in tasks:
        print(f"\n=== {task.name} ===", flush=True)
        row: dict[str, Any] = {"name": task.name, "goal": task.goal}
        setup_ok = True
        try:
            task.setup()
        except Exception as exc:  # noqa: BLE001
            setup_ok = False
            row["setup_error"] = str(exc)
        if not setup_ok:
            row["reason_code"] = "setup_error"
            row["reason"] = row.get("setup_error", "")
        if setup_ok:
            recorded.clear()
            batches.clear()
            OpenAICompatAdapter.reset_usage_stats()
            t0 = time.time()
            raw = ca.computer_task(task.goal, max_steps=args.steps,
                                   time_limit_s=args.limit, perception=task.perception)
            elapsed = round(time.time() - t0, 2)
            usage = dict(OpenAICompatAdapter.usage_stats)
            try:
                res = json.loads(raw)
            except Exception:
                res = {"ok": False, "error": raw[:500]}
            row.update({
                "ok": bool(res.get("ok")),
                "done": bool(res.get("done")),
                "failed": bool(res.get("failed")),
                "reason_code": str(res.get("reason_code") or ("done" if res.get("ok") else "unknown")),
                "reason": str(res.get("reason") or "")[:300],
                "elapsed_s": elapsed,
                "reported_elapsed_s": res.get("elapsed_s"),
                "steps": res.get("steps"),
                "summary": str(res.get("summary", ""))[:300],
                "error": res.get("error", ""),
                "perception": res.get("perception"),
                "usage": usage,
            })
            # 记录动作类型序列，便于判断失败卡在哪类动作
            acts = [str(a.get("tool") or "?") for a in recorded]
            row["actions"] = acts
            row["batches"] = batches
            row["step_details"] = [
                {k: t.get(k) for k in ("step", "thought", "actions", "done", "ok", "executed", "verify", "error") if k in t}
                for t in res.get("trace", []) if isinstance(t, dict) and "thought" in t
            ]
            if any(a == "drag" for a in acts) and row["ok"]:
                res["_drag_ok"] = True
            if any(a == "drag" for a in acts) and int(res.get("steps") or 0) > 0:
                res["_drag_ok"] = True
            try:
                v_ok, v_detail = task.verify(res)
            except Exception as exc:  # noqa: BLE001
                v_ok, v_detail = False, f"verify error: {exc}"
            row["verify_ok"] = bool(v_ok)
            row["verify"] = v_detail
        try:
            task.cleanup()
        except Exception:
            pass
        time.sleep(1.0)
        results.append(row)
        print(json.dumps(row, ensure_ascii=False, indent=2), flush=True)

    # 汇总
    ran = [r for r in results if "verify_ok" in r]
    reason_codes: dict[str, int] = {}
    for r in results:
        code = str(r.get("reason_code") or "unknown")
        reason_codes[code] = reason_codes.get(code, 0) + 1
    summary = {
        "model": os.environ.get("YOAI_MODEL", ""),
        "vision_configured": all(os.environ.get(k) for k in
                                 ("YOAI_VISION_BASE_URL", "YOAI_VISION_API_KEY", "YOAI_VISION_MODEL")),
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        "total": len(results),
        "ran": len(ran),
        "ok_count": sum(1 for r in ran if r.get("ok")),
        "verify_pass": sum(1 for r in ran if r.get("verify_ok")),
        "reason_codes": reason_codes,
        "total_tokens": sum(int((r.get("usage") or {}).get("total_tokens", 0)) for r in ran),
        "total_calls": sum(int((r.get("usage") or {}).get("calls", 0)) for r in ran),
        "total_elapsed_s": round(sum(float(r.get("elapsed_s", 0)) for r in ran), 1),
    }
    out = {"summary": summary, "results": results}
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n=== SUMMARY ===")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"report: {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())