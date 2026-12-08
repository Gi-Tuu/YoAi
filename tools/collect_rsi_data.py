"""通过 YoAi runtime 的真实 chat 链路上交小任务，积攒 RSI 证据（默认只预览）。

目的：R6.1–R6.3 需要真实数据评估，当前进化树只有根节点。本脚本向运行中的
YoAi runtime 发只读低风险小任务（带不同能力标签），走 **task.start 主对话链**
（chat.send 是群聊 peer 通道，不落 ExecutionEvidence），证据写到同一个
dist/output/evidence/evidence.json，不另起数据目录。

**前置**：YoAi 已在运行（同一份 dist/output）；脚本只发任务，不启动第二个实例写数据。
不过 runtime 是独立进程，本脚本直连 runtime 的 JSONL 协议，数据目录一致。

用法：
    python tools/collect_rsi_data.py                 # 预览任务清单，不发送
    python tools/collect_rsi_data.py --send 1        # 发第 1 条
    python tools/collect_rsi_data.py --send all      # 逐条发全部（每条等证据落盘）
"""

from __future__ import annotations

import argparse
import json
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "dist" / "runtime" / "yoai_runtime.py"
EVIDENCE = ROOT / "dist" / "output" / "evidence" / "evidence.json"
# 真机 Python：优先环境变量，避免硬编码绝对路径
PYTHON = os.environ.get("YOAI_PYTHON") or "python"

# 小任务：工单式、只读低风险、覆盖不同能力标签。
# text 会整段发给 YoAi，风格照用户给助手的指令：编号分点、明确验收、不编造。
TASKS = [
    {
        "id": 1,
        "tag": "memory",
        "text": ("【小任务 1/6 · 记忆核验】\n"
                 "请按以下工单执行，全程只读，不要写任何文件、不要改设置：\n"
                 "1. 回忆并复述你当前记住的关于我偏好的事实（如果有）；\n"
                 "2. 说明这些事实来自哪次会话（能看到时间就说）；\n"
                 "3. 如果当前没有任何记忆，直接回答“当前无记忆”，不要编造。\n"
                 "验收：给出可核对的事实条目；不确定就明确说不确定。"),
    },
    {
        "id": 2,
        "tag": "temporal",
        "text": ("【小任务 2/6 · 时间核对】\n"
                 "请按以下工单执行，全程只读：\n"
                 "1. 告诉我当前的日期和星期几；\n"
                 "2. 算出距离本周末还有几天；\n"
                 "3. 如果时区有歧义，说明你按哪个时区算的。\n"
                 "验收：日期/星期/剩余天数三项都要给，且口径一致。"),
    },
    {
        "id": 3,
        "tag": "research",
        "text": ("【小任务 3/6 · 资料核验】\n"
                 "请按以下工单执行，只做只读检索：\n"
                 "1. 用一句话说明 Thompson 采样在推荐系统里解决什么问题；\n"
                 "2. 给出你依据的来源（能看到 URL 就给 URL，看不到就说“凭知识回答，未联网核实”）；\n"
                 "3. 不确定处标注“待核实”，不要编造。\n"
                 "验收：结论 + 来源/核实状态齐全。"),
    },
    {
        "id": 4,
        "tag": "files",
        "text": ("【小任务 4/6 · 路径只读检查】\n"
                 "请按以下工单执行，**只读、绝不写文件**：\n"
                 "1. 列出当前项目根目录下顶层文件和文件夹的名字（只看不读内容）；\n"
                 "2. 指出其中哪些是版本控制目录、哪些是产物目录；\n"
                 "3. 如果需要写操作才能回答，直接说“需要授权”，不要擅自执行。\n"
                 "验收：给出目录名清单和分类；全程零写入。"),
    },
    {
        "id": 5,
        "tag": "coding",
        "text": ("【小任务 5/6 · 代码只读审阅】\n"
                 "请按以下工单执行，只做只读分析：\n"
                 "1. 用一句话解释 Python 的 `dataclass(frozen=True)` 是什么语义；\n"
                 "2. 举一个适合用它的场景、一个不适合用它的场景；\n"
                 "3. 不要写文件、不要改代码，只给结论。\n"
                 "验收：语义 + 两个场景，简洁可核对。"),
    },
    {
        "id": 6,
        "tag": "chat",
        "text": ("【小任务 6/6 · 简短收尾】\n"
                 "请只回答一句：今天这六条小任务里，你觉得哪一类最容易验证对错？\n"
                 "不要展开，不要写文件，不要调用工具。\n"
                 "验收：一句话结论。"),
    },
]


def _count_evidence() -> int:
    try:
        data = json.loads(EVIDENCE.read_text(encoding="utf-8"))
        return len(data.get("evidence") or {})
    except (OSError, ValueError):
        return -1


def _send_one(task: dict, *, timeout: int = 180) -> bool:
    """启动一个 runtime，发一条 chat.send，等证据条数增加。"""
    before = _count_evidence()
    env = os.environ.copy()
    env["YAI_CORE_SRC"] = "E:/Competition/YAI Agent Core/src"
    env["PYTHONPATH"] = str(ROOT / "src")
    p = subprocess.Popen(
        [PYTHON, str(RUNTIME)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True, encoding="utf-8", env=env, bufsize=1,
        cwd=str(RUNTIME.parent),
    )
    send = lambda obj: (p.stdin.write(json.dumps(obj, ensure_ascii=False) + "\n"), p.stdin.flush())
    print(f"[任务 {task['id']} / {task['tag']}] 发送：{task['text'].splitlines()[0]}")
    task_id = f"rsi-{task['id']}"
    run_id = f"rsi-run-{task['id']}-{int(time.time())}"

    # stdout 用独立线程读进队列：主线程必须能轮询证据，不能被 readline 阻塞
    messages: queue.Queue[str] = queue.Queue()

    def _reader() -> None:
        try:
            for line in p.stdout:
                messages.put(line)
        except Exception:
            pass
        finally:
            messages.put("")

    threading.Thread(target=_reader, daemon=True).start()

    try:
        send({"v": 1, "type": "hello", "client": "rsi-data-collect", "protocol": 1})
        deadline = time.time() + timeout
        sent = False
        while time.time() < deadline:
            try:
                line = messages.get(timeout=0.5)
            except queue.Empty:
                line = ""
            if line == "" and not messages.empty():
                break  # reader 结束
            if line:
                try:
                    msg = json.loads(line)
                except ValueError:
                    msg = {}
                typ = msg.get("type", "")
                if typ == "ready" and not sent:
                    # 主对话任务链（chat.send 是群聊 peer，不落证据）
                    send({"v": 1, "type": "task.start", "task_id": task_id,
                          "run_id": run_id, "input": task["text"]})
                    sent = True
                    print("  任务已投递（task.start）")
                elif typ == "final":
                    text = str(msg.get("text") or "")
                    print(f"  最终回复：{text[:120].replace(chr(10), ' ')}")
                elif typ == "error":
                    print(f"  错误：{str(msg)[:200]}")
            # 证据落盘即视为完成（不依赖消息流，避免 readline 阻塞）
            if sent and _count_evidence() > before >= 0:
                after = _count_evidence()
                print(f"  证据：{before} → {after}（+{after - before}）")
                return True
        print(f"  超时（{timeout}s），证据 {before} → {_count_evidence()}")
        return False
    finally:
        # runtime 有 asyncio 子线程，terminate 后 wait 可能挂；先 kill 再短暂等待
        try:
            if p.poll() is None:
                p.kill()
            p.wait(timeout=3)
        except Exception:
            pass


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--send", default="", help="任务编号（1-6）或 all；不填只预览")
    ap.add_argument("--timeout", type=int, default=180, help="单条等待秒数")
    args = ap.parse_args()

    if not args.send:
        print("预览任务清单（默认不发送）：")
        for t in TASKS:
            print(f"\n#{t['id']} [{t['tag']}]\n{t['text']}")
        print(f"\n共 {len(TASKS)} 条。加 --send N 或 --send all 才发送。")
        return 0

    print(f"发送前证据条数：{_count_evidence()}")
    chosen = TASKS if args.send == "all" else [t for t in TASKS if str(t["id"]) == args.send]
    if not chosen:
        print(f"无效任务编号：{args.send}")
        return 2
    ok = 0
    for t in chosen:
        if _send_one(t, timeout=args.timeout):
            ok += 1
    print(f"完成 {ok}/{len(chosen)} 条；发送后证据条数：{_count_evidence()}")
    return 0 if ok == len(chosen) else 1


if __name__ == "__main__":
    sys.exit(main())
