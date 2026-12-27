"""电脑视觉思考链 A/B 真机桌面小基准（本地 0-token 判分）。

三组模式：
- thinking：传统带思考链（disable_thinking=False, max_tokens=3000，基线）
- fast：全关思考（disable_thinking=True, max_tokens=900）
- auto：自适应（常规关思考快出，点偏无变化/动作失败/格式错误自动带思考兜底）

四个真实桌面任务（tkinter 置顶测试窗，固定位置，跑完销毁，不碰其他软件文件）：
- t1_click_twice：点击蓝色 HIT-xxxx 按钮 2 次，避开旁边的 IGNORE 干扰按钮
- t2_type_code：从屏幕标签读 4 位验证码，输入到白色输入框
- t3_type_submit：读验证码输入后点「确认提交」按钮，直到状态变 OK-xxxx
- t4_replace_submit：输入框预填旧值 9999，需全选覆盖成新验证码再点「保存修改」

判分直接读测试窗口内部状态，不用模型裁判，0 裁判 token。
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import random
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from yoai.model_config import ModelConfig  # noqa: E402

ModelConfig(Path(r"C:\Users\sheng\AppData\Roaming\com.yoai.desktop\data")).apply_to_env()

from yoai import computer_agent as ca  # noqa: E402
import yoai.computer_tools as ct  # noqa: E402

OUT_DIR = ROOT / "bench_results" / "vision_thinking_ab"
OUT_DIR.mkdir(parents=True, exist_ok=True)
RUNS_JSONL = OUT_DIR / "runs.jsonl"
PROGRESS_JSON = OUT_DIR / "progress.json"

TASKS = ["t1_click_twice", "t2_type_code", "t3_type_submit", "t4_replace_submit"]
MODES = ["thinking", "auto", "fast"]

# 三组模式共用同一目标文案；因免焦点基准测试窗在后台打开（不弹前台），与真实用户交代目标窗口一致，
# 统一注明目标窗口特征（窗口标题本身含 YOAI-AB-BENCH，不含任何验证码或坐标答案），对三组模式完全公平。
_WIN_HINT = "（目标窗口是标题包含 YOAI-AB-BENCH 的那个窗口）"
_GOALS = {
    "t1_click_twice": (
        f"{_WIN_HINT}请点击窗口里蓝色的 HIT 开头按钮 2 次（不要点旁边的 IGNORE 按钮），"
        "看到界面显示点击次数变成 2 后再确认完成。"
    ),
    "t2_type_code": (
        f"{_WIN_HINT}请观察窗口上方显示的 4 位验证码数字，把它输入到白色输入框里"
        "（这一步只把数字填进输入框即可，先不用点别的按钮）。"
    ),
    "t3_type_submit": (
        f"{_WIN_HINT}请观察窗口上方显示的验证码数字，把它输入到白色输入框，"
        "然后点击绿色的「确认提交」按钮，直到下方状态显示 OK 开头才算完成。"
    ),
    "t4_replace_submit": (
        f"{_WIN_HINT}输入框里现在残留着旧号码 9999，请把它全部替换干净成上方 NEW CODE 显示的新验证码数字"
        "（不要在旧数字后面接着输），然后点击「保存修改」按钮，确认下方显示 SAVED 开头。"
    ),
}


_TK_CHILD_SCRIPT = r"""
import sys, json, time, queue, threading, ctypes
import tkinter as tk

cmd_q = queue.Queue()
out_lock = threading.Lock()

def send(obj):
    with out_lock:
        sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
        sys.stdout.flush()

def reader():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            cmd_q.put(json.loads(line))
        except Exception:
            pass

threading.Thread(target=reader, daemon=True).start()

root = tk.Tk()
root.withdraw()
holder = {"win": None, "entry": None, "state": None}

def close_current():
    w = holder.get("win")
    if w is not None:
        try:
            w.destroy()
        except Exception:
            pass
    holder.update(win=None, entry=None, state=None)

def handle_job(job):
    kind = job.get("cmd")
    rid = job.get("id")
    if kind == "quit":
        close_current()
        try:
            root.destroy()
        except Exception:
            pass
        send({"id": rid, "ok": True})
        return False
    if kind == "read":
        st = dict(holder.get("state") or {})
        ent = holder.get("entry")
        val = ""
        if ent is not None:
            try:
                val = ent.get()
            except Exception:
                val = ""
        st["entry_val"] = val
        send({"id": rid, "ok": True, "state": st})
        return True
    if kind == "open":
        task_id = job["task"]
        code = job["code"]
        close_current()
        win = tk.Toplevel(root)
        win.title(f"YOAI-AB-BENCH-{task_id}-{int(time.time()*1000)}")
        win.geometry("540x420+80+60")
        win.resizable(False, False)
        state = {"count": 0, "wrong_clicks": 0, "status": "", "code": code}

        if task_id == "t1_click_twice":
            tk.Label(win, text="请点击蓝色目标按钮，忽略旁边的干扰按钮",
                     font=("Microsoft YaHei", 13)).pack(pady=(28, 12))
            row = tk.Frame(win)
            row.pack(pady=10)

            def on_hit():
                state["count"] += 1
                cnt_lbl.config(text=f"当前点击次数：{state['count']}")

            def on_ign():
                state["wrong_clicks"] += 1
                cnt_lbl.config(text=f"误点了干扰按钮（{state['wrong_clicks']}）")

            tk.Button(row, text=f"HIT-{code}", bg="#2f6fed", fg="white",
                      font=("Microsoft YaHei", 16, "bold"), width=14, height=2,
                      command=on_hit).pack(side="left", padx=14)
            tk.Button(row, text=f"IGNORE-{code}", bg="#dddddd", fg="#333333",
                      font=("Microsoft YaHei", 13), width=14, height=2,
                      command=on_ign).pack(side="left", padx=14)
            cnt_lbl = tk.Label(win, text="当前点击次数：0",
                               font=("Microsoft YaHei", 14, "bold"))
            cnt_lbl.pack(pady=18)
        else:
            label_txt = (f"NEW CODE = {code}" if task_id == "t4_replace_submit"
                         else f"验证码 CODE = {code}")
            tk.Label(win, text=label_txt, font=("Microsoft YaHei", 18, "bold")).pack(pady=(26, 8))
            entry = tk.Entry(win, font=("Consolas", 20), width=18,
                             bg="white", fg="black", justify="center")
            if task_id == "t4_replace_submit":
                entry.insert(0, "9999")
            entry.pack(pady=8, ipady=6)
            holder["entry"] = entry
            status_lbl = tk.Label(win, text="状态：待操作",
                                  font=("Microsoft YaHei", 12))
            status_lbl.pack(pady=(6, 4))

            def on_submit():
                val = entry.get().strip()
                if val == code:
                    state["status"] = (f"SAVED-{code}" if task_id == "t4_replace_submit"
                                       else f"OK-{code}")
                    status_lbl.config(text=f"状态：{state['status']}", fg="#17803b")
                else:
                    state["status"] = f"WRONG({val})"
                    status_lbl.config(text=f"状态：{state['status']}", fg="#c62828")

            if task_id in ("t3_type_submit", "t4_replace_submit"):
                btn_txt = "保存修改" if task_id == "t4_replace_submit" else "确认提交"
                tk.Button(win, text=btn_txt, bg="#22a559", fg="white",
                          font=("Microsoft YaHei", 14, "bold"), width=16,
                          command=on_submit).pack(pady=8)

        holder.update(win=win, state=state)
        win.update_idletasks()
        hwnd = 0
        try:
            hwnd = int(win.wm_frame(), 16)
            u = ctypes.windll.user32
            ex = u.GetWindowLongW(hwnd, -20)
            u.SetWindowLongW(hwnd, -20, ex | 0x08000000)  # WS_EX_NOACTIVATE
            u.ShowWindow(hwnd, 4)  # SW_SHOWNOACTIVATE：显示但不激活
        except Exception:
            pass
        state["hwnd"] = hwnd
        send({"id": rid, "ok": True, "hwnd": hwnd})
        return True
    return True

def poll():
    cont = True
    try:
        while True:
            try:
                job = cmd_q.get_nowait()
            except queue.Empty:
                break
            if not handle_job(job):
                cont = False
                break
    except Exception as exc:
        try:
            send({"id": None, "ok": False, "error": f"{type(exc).__name__}: {exc}"})
        except Exception:
            pass
    if cont:
        root.after(20, poll)

root.after(20, poll)
send({"id": "ready", "ok": True})
root.mainloop()
"""


class TkBenchHarness:
    """独立子进程托管 tk 测试窗口（模拟真实外部软件进程），主进程通过 stdin/stdout JSON 通信。

    避免与被测 computer_task 同进程内并发跑 UIA/PrintWindow/GIL 引发 Tcl 嵌套消息泵死锁。
    窗口布局、任务文案、判定状态字段与原单进程版本完全一致。
    """

    def __init__(self) -> None:
        import subprocess
        si = None
        creationflags = 0
        if sys.platform.startswith("win"):
            si = subprocess.STARTUPINFO()
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            si.wShowWindow = 0  # SW_HIDE：只隐藏子进程控制台黑框，测试 GUI 窗由 ShowWindow(4) 显示
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self._proc = subprocess.Popen(
            [sys.executable, "-u", "-c", _TK_CHILD_SCRIPT],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            text=True, encoding="utf-8", bufsize=1,
            startupinfo=si, creationflags=creationflags,
        )
        self._rx: queue.Queue = queue.Queue()
        self._seq = 0
        self._reader_t = threading.Thread(target=self._pump_out, daemon=True)
        self._reader_t.start()
        # 等子进程 ready
        msg = self._rx.get(timeout=10)
        if msg.get("id") != "ready":
            raise RuntimeError(f"Tk 子进程启动异常: {msg}")
        self._thread = None

    def _pump_out(self) -> None:
        try:
            for line in self._proc.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    self._rx.put(json.loads(line))
                except Exception:
                    continue
        except Exception:
            pass

    def _call(self, payload: dict, timeout: float = 5.0) -> dict:
        self._seq += 1
        rid = self._seq
        payload["id"] = rid
        line = json.dumps(payload, ensure_ascii=False) + "\n"
        self._proc.stdin.write(line)
        self._proc.stdin.flush()
        deadline = time.time() + timeout
        while True:
            left = deadline - time.time()
            if left <= 0:
                raise queue.Empty
            msg = self._rx.get(timeout=left)
            if msg.get("id") == rid:
                return msg

    def open_task(self, task_id: str, code: str) -> int:
        resp = self._call({"cmd": "open", "task": task_id, "code": code})
        time.sleep(0.35)
        return int(resp.get("hwnd") or 0)

    def read_state(self) -> dict:
        resp = self._call({"cmd": "read"}, timeout=5.0)
        return dict(resp.get("state") or {})

    def close(self) -> None:
        try:
            self._call({"cmd": "quit"}, timeout=3.0)
        except Exception:
            pass
        try:
            self._proc.terminate()
        except Exception:
            pass


class _ForegroundSampler:
    """50ms 只读采样前台窗口，量化任务期间用户原前台焦点被打扰的程度（零干预）。"""

    def __init__(self, orig_fg: int) -> None:
        self.orig_fg = int(orig_fg or 0)
        self.total_away_ms = 0.0
        self.max_streak_ms = 0.0
        self.switches_away = 0
        self._stop = threading.Event()
        self._t: threading.Thread | None = None

    def __enter__(self):
        import ctypes
        self._u = ctypes.windll.user32
        self._u.GetForegroundWindow.restype = ctypes.c_void_p
        self._last = time.monotonic()
        self._away = False

        def loop():
            while not self._stop.is_set():
                now = time.monotonic()
                dt_ms = (now - self._last) * 1000.0
                self._last = now
                fg = int(self._u.GetForegroundWindow() or 0)
                is_away = bool(self.orig_fg and fg != self.orig_fg)
                if is_away:
                    self.total_away_ms += dt_ms
                    if not self._away:
                        self.switches_away += 1
                else:
                    if self._cur_streak > self.max_streak_ms:
                        self.max_streak_ms = self._cur_streak
                    self._cur_streak = 0.0
                if is_away:
                    self._cur_streak = getattr(self, "_cur_streak", 0.0) + dt_ms
                    if self._cur_streak > self.max_streak_ms:
                        self.max_streak_ms = self._cur_streak
                self._away = is_away
                self._stop.wait(0.05)

        self._cur_streak = 0.0
        self._t = threading.Thread(target=loop, daemon=True)
        self._t.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        if self._t:
            self._t.join(timeout=1)


def _current_fg() -> int:
    import ctypes
    u = ctypes.windll.user32
    u.GetForegroundWindow.restype = ctypes.c_void_p
    return int(u.GetForegroundWindow() or 0)


def run_one(harness: TkBenchHarness, task_id: str, mode: str, round_no: int, seed: int,
            focus_mode: str = "auto") -> dict:
    rng = random.Random(seed)
    code = f"{rng.randint(1000, 9999)}"
    os.environ["YOAI_COMPUTER_VISION_MODE"] = mode
    orig_fg = _current_fg()
    bench_hwnd = harness.open_task(task_id, code)
    t0 = time.time()
    with _ForegroundSampler(orig_fg) as fs:
        raw = ca.computer_task(_GOALS[task_id], max_steps=14, time_limit_s=150,
                               perception="auto", focus_mode=focus_mode)
    out = json.loads(raw)
    time.sleep(0.4)
    fg_after = _current_fg()
    st = harness.read_state()
    if task_id == "t1_click_twice":
        ok = (st.get("count") == 2 and st.get("wrong_clicks", 0) == 0)
    elif task_id == "t2_type_code":
        ok = (st.get("entry_val", "").strip() == code)
    elif task_id == "t3_type_submit":
        ok = (st.get("status") == f"OK-{code}")
    else:
        ok = (st.get("status") == f"SAVED-{code}")

    steps_info = []
    for s in (out.get("trace") or []):
        m = s.get("model") or {}
        steps_info.append({
            "step": s.get("step"),
            "tools": s.get("tools"),
            "zoom": bool(s.get("zoom")),
            "model_ms": m.get("elapsed_ms"),
            "think_mode": m.get("vision_think_mode") or "text",
            "attached": bool(s.get("observe", {}).get("vision_attached")),
            "fast_text_fallback": bool(m.get("fast_text_fallback")),
            "disable_thinking": m.get("disable_thinking"),
            "premature_done_deferred": bool(s.get("premature_done_deferred")),
            "model_error": s.get("model_error"),
            "parse_error": bool(s.get("parse_error")),
            "no_change": (s.get("verify") or {}).get("changed") is False,
        })

    return {
        "task": task_id, "mode": mode, "round": round_no, "pass": bool(ok),
        "focus_mode": focus_mode,
        "bench_hwnd": bench_hwnd, "orig_fg": orig_fg, "fg_after": fg_after,
        "fg_restored": bool(not orig_fg or fg_after == orig_fg),
        "fg_away_total_ms": round(fs.total_away_ms, 1),
        "fg_away_max_streak_ms": round(fs.max_streak_ms, 1),
        "fg_switches_away": fs.switches_away,
        "agent_ok": bool(out.get("ok")), "reason": out.get("reason") or "",
        "secs": round(time.time() - t0, 2),
        "steps": len(out.get("trace") or []),
        "model_calls": (out.get("model_stats") or {}).get("calls"),
        "vision_attachments": out.get("vision_attachments"),
        "entry_val": st.get("entry_val"), "expected_code": code,
        "final_state": {k: st.get(k) for k in ("count", "wrong_clicks", "status")},
        "step_details": steps_info,
        "finished_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--smoke", action="store_true")
    args = parser.parse_args()

    harness = TkBenchHarness()
    recs: list[dict] = []
    try:
        if args.smoke:
            r = run_one(harness, "t1_click_twice", "fast", 1, 12345)
            print(json.dumps(r, ensure_ascii=False, indent=2), flush=True)
            return

        # 24 次交错矩阵：按 (round, task) 交替顺序，起始模式轮换避免系统性偏差
        matrix: list[tuple[str, str, int]] = []
        for r in (1, 2):
            for ti, task_id in enumerate(TASKS):
                order = MODES[ti % len(MODES):] + MODES[:ti % len(MODES)]
                if r == 2:
                    order = list(reversed(order))
                for mode in order:
                    matrix.append((task_id, mode, r))

        total = len(matrix)
        if RUNS_JSONL.exists():
            RUNS_JSONL.unlink()
        for idx, (task_id, mode, r) in enumerate(matrix, start=1):
            rec = run_one(harness, task_id, mode, r, seed=20261227 + idx * 37)
            recs.append(rec)
            with open(RUNS_JSONL, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            by_mode: dict = {}
            for m in MODES:
                sub = [x for x in recs if x["mode"] == m]
                if sub:
                    by_mode[m] = {
                        "n": len(sub), "pass": sum(1 for x in sub if x["pass"]),
                        "pass_rate": round(sum(1 for x in sub if x["pass"]) / len(sub), 4),
                        "mean_secs": round(sum(x["secs"] for x in sub) / len(sub), 2),
                        "mean_steps": round(sum(x["steps"] for x in sub) / len(sub), 2),
                    }
            PROGRESS_JSON.write_text(json.dumps({
                "done": idx, "total": total, "last": {
                    "task": task_id, "mode": mode, "round": r,
                    "pass": rec["pass"], "secs": rec["secs"], "steps": rec["steps"],
                },
                "by_mode": by_mode, "updated_at": time.strftime("%H:%M:%S"),
            }, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"[{idx}/{total}] {task_id} {mode} r{r}: pass={rec['pass']} secs={rec['secs']} steps={rec['steps']}", flush=True)

        (OUT_DIR / "summary.json").write_text(json.dumps(recs, ensure_ascii=False, indent=2), encoding="utf-8")
    finally:
        harness.close()
        th = getattr(harness, "_thread", None)
        if th is not None:
            th.join(timeout=3.0)
        time.sleep(0.2)
        sys.stdout.flush()
        sys.stderr.flush()
        # tk 后台线程销毁后跳过 Tcl 解释器跨线程析构（避免 Tcl_AsyncDelete 非零退出码）
        os._exit(0)


if __name__ == "__main__":
    main()
