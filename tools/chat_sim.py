"""模拟真人对话，给 RSI 攒真实证据。

和 ``collect_rsi_data.py`` 的区别：那个是"工单式"单轮任务（每条独立起一个 runtime），
这个是**像真人一样聊天**——同一个会话里连续多轮、语气随意、追问、纠正、闲聊。

目的：R6.1–R6.3 需要真实数据评估。真人对话产生的证据分布才接近真实使用：
- 多轮上下文（后面几轮会继承前面的工具与话题）；
- 追问短句（"那再详细点"）——专门覆盖"接话短句继承标签"这条路径；
- 事实 / 目标 / 事件三类记忆写入的**门控**行为（记住 vs 临时安排 vs 否定）；
- 各能力标签混合出现，不是每条都命中一个标签。

走的是 **task.start 主对话链**（chat.send 是群聊 peer 通道，不落 ExecutionEvidence）。
证据写到同一个 dist/output/evidence/evidence.json。

用法：
    python tools/chat_sim.py                    # 预览对话脚本，不发送
    python tools/chat_sim.py --run              # 跑全部会话
    python tools/chat_sim.py --run --only 3     # 只跑第 3 个会话
    python tools/chat_sim.py --run --rounds 2   # 每个会话最多跑 2 轮（调试用）

前置：YoAi 没在运行（或在运行也行——本脚本自己起一个 runtime 进程，
数据目录与 exe 一致，都是 dist/output）。**不要**和正在运行的 exe 同时写同一个
数据目录的会话历史，所以建议先关掉 exe。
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
PYTHON = os.environ.get("YOAI_PYTHON") or "python"


def _find_core_src() -> str:
    """找到 YAI Agent Core 源码目录（其下有 src/yai_core）。

    和 tests/conftest.py 同一套约定：先看环境变量 YAI_CORE_SRC，再从
    仓库父目录里找名字带 yai/core 的兄弟目录。**不写死本机绝对路径**——
    公开仓库里不该出现开发机的路径（见 2026-11-27 那次清理）。
    """
    env = os.environ.get("YAI_CORE_SRC", "").strip()
    if env:
        p = Path(env).expanduser()
        for candidate in (p / "src", p):
            if (candidate / "yai_core").is_dir():
                return str(candidate)
    for base in (ROOT.parent, ROOT.parent.parent):
        try:
            children = list(base.iterdir())
        except OSError:
            continue
        for child in children:
            if not child.is_dir():
                continue
            name = child.name.lower()
            if "yai" not in name or "core" not in name:
                continue
            for candidate in (child / "src", child):
                if (candidate / "yai_core").is_dir():
                    return str(candidate)
    return ""

# 对话脚本：每个会话是一个"真人一次坐下来聊的天"，turns 是依次发出的原话。
# 语气刻意口语化（不像工单），因为要贴近真实使用分布。
SESSIONS: list[dict] = [
    {
        "name": "日常偏好与记忆",
        "turns": [
            "你好，帮我记一下我的编辑器主题偏好是深色。",
            "那以后都默认用深色主题吧。",
            "你还记得我的主题偏好吗？",
            "我平时写代码主要是 Python，偶尔写点 TypeScript。",
        ],
    },
    {
        "name": "临时安排与长期事实的边界",
        "turns": [
            "这周六下午我要去超市采购日用品，先别记下来。",
            "那记一下我的生日是 3 月 12 号，这个以后都要记着。",
            "把刚才那个采购的事也记一下吧。",
            "我下周要出差三天，不用帮我记。",
        ],
    },
    {
        "name": "时间与日程追问",
        "turns": [
            "今天几号？星期几？",
            "距离本周末还有几天？",
            "那明天是几号来着？",
            "帮我看看我这周还有哪些事要做。",
        ],
    },
    {
        "name": "项目文件与代码",
        "turns": [
            "帮我看看这个项目根目录下都有哪些文件和文件夹。",
            "src/yoai 目录里的 Python 文件列一下。",
            "agent.py 这个文件开头讲了什么？给我概括一下。",
            "那再详细点，它是怎么组装 agent 的？",
        ],
    },
    {
        "name": "技术概念追问（多轮收敛）",
        "turns": [
            "Python 的 dataclass(frozen=True) 是什么意思？",
            "什么场景适合用它？",
            "什么场景不适合？",
            "能举个具体例子吗？",
        ],
    },
    {
        "name": "联网检索与来源核实",
        "turns": [
            "帮我搜一下 Thompson 采样在推荐系统里解决什么问题。",
            "有论文来源吗？给个链接。",
            "那它和 epsilon-greedy 有什么区别？",
        ],
    },
    {
        "name": "目标拆解与计划",
        "turns": [
            "帮我把「这周读完一本书」这个目标拆成几个步骤。",
            "第一步具体该做什么？",
            "目标状态改成进行中。",
        ],
    },
    {
        "name": "写作与摘要",
        "turns": [
            "帮我写一段话，介绍什么是自我进化式智能体。",
            "再写一段，讲讲它和普通工作流的区别。",
            "把上面两段总结成三句话。",
        ],
    },
    {
        "name": "闲聊与纠正",
        "turns": [
            "你好啊，今天天气不错。",
            "不对，你刚才说的那个是错的，应该是另一个。",
            "算了，不聊这个了。",
            "帮我查一下我记住了哪些事实。",
        ],
    },
    {
        "name": "混合任务长会话",
        "turns": [
            "帮我看下项目里 docs 目录有哪些文档。",
            "docs/FINAL-SUMMARY.md 里写了什么？",
            "那帮我记住这个项目叫 YoAi，代码在 " + str(ROOT) + "。",
            "对了，现在几点了？",
            "再帮我搜一下什么是 Wilson 置信区间。",
            "刚才那个搜索结果里，成功率 87.2% 对应多少题？",
        ],
    },
    # ---- 第二轮：针对看板里样本不足的标签补量 ----
    {
        "name": "文件目录深挖",
        "turns": [
            "src/yoai/evidence 目录下有哪些文件？",
            "tests 目录里有多少个测试文件？",
            "src/yoai/evidence/tags.py 里的 enrich_tags 做了什么？",
            "那 src/yoai/verification 目录呢？",
        ],
    },
    {
        "name": "时间线追问",
        "turns": [
            "我今天做过什么事？帮我查一下记录。",
            "最近一周有没有什么记录？",
            "那下周一几号？",
            "我上周记过什么吗？",
        ],
    },
    {
        "name": "检索核实续",
        "turns": [
            "帮我搜一下 RAG 和长上下文模型的关系。",
            "那 Wilson 区间具体怎么算的？搜一下。",
            "再帮我查一下什么是 Haystack。",
            "有没有讲向量检索的经典论文？搜一下。",
        ],
    },
    {
        "name": "代码阅读与解释",
        "turns": [
            "src/yoai/verification/verifiers.py 里 SkipUndecidedComposite 是干什么的？",
            "这个仓库的测试是怎么组织的？",
            "src/yoai/evidence/collector.py 负责什么？",
            "那 src/yoai/evolution 目录里的文件各自负责什么？",
        ],
    },
    {
        "name": "目标与安排",
        "turns": [
            "帮我建一个目标：两周内把 RSI 看板跑通。",
            "把它拆成几个步骤。",
            "列出我现在有哪些目标。",
            "第一个目标的状态是什么？",
        ],
    },
    {
        "name": "写作与闲聊混合",
        "turns": [
            "帮我写一段话，介绍什么是证据基线。",
            "再写一段，讲讲为什么聊天记录需要脱敏。",
            "早上好，今天想聊点轻松的。",
            "那就随便聊聊，你觉得学新东西最难的是什么？",
        ],
    },
    # ---- 第三轮：验收目标状态 / 步骤更新工具（补齐前模型只能答"做不到"）----
    {
        "name": "目标状态与步骤更新验收",
        "turns": [
            "帮我建一个目标：把 RSI 看板跑通。",
            "把它拆成几个步骤。",
            "列出我现在有哪些目标。",
            "把第一个目标的状态改成进行中。",
            "第一个目标现在是什么状态？",
        ],
    },
    # ---- 第四轮：验收"宣称完成但无工具收据"护栏（多轮动手型请求）----
    {
        "name": "宣称完成护栏验收",
        "turns": [
            "帮我建一个目标：这周读完《深度工作》。",
            "把它拆成几个步骤。",
            "把目标状态改成进行中。",
            "帮我记一条：我每天早上要喝一杯咖啡。",
            "再帮我建一个目标：下个月做完 RSI 看板。",
            "列一下我现在有哪些目标。",
        ],
    },
    # ---- 第五轮：给护栏更多触发机会（连续多个建目标请求）----
    {
        "name": "护栏触发验收二",
        "turns": [
            "帮我建一个目标：整理本周的工作笔记。",
            "帮我再建一个目标：复习第三章。",
            "再帮我建一个目标：把跑步计划定下来。",
            "列一下我现在有哪些目标。",
        ],
    },
]


def _count_evidence() -> int:
    try:
        data = json.loads(EVIDENCE.read_text(encoding="utf-8"))
        return len(data.get("evidence") or {})
    except (OSError, ValueError):
        return -1


class Runtime:
    """一个常驻 runtime 进程：多轮对话都在里面跑，共享同一份会话历史。"""

    def __init__(self) -> None:
        env = os.environ.copy()
        env["PYTHONPATH"] = str(ROOT / "src")
        core_src = _find_core_src()
        if core_src:
            env["YAI_CORE_SRC"] = core_src
        self.proc = subprocess.Popen(
            [PYTHON, str(RUNTIME)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, encoding="utf-8", bufsize=1,
            cwd=str(RUNTIME.parent), env=env,
        )
        self.messages: queue.Queue[dict] = queue.Queue()
        threading.Thread(target=self._reader, daemon=True).start()

    def _reader(self) -> None:
        try:
            for line in self.proc.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    self.messages.put(json.loads(line))
                except ValueError:
                    continue
        except Exception:
            pass
        finally:
            self.messages.put({"type": "__eof__"})

    def send(self, obj: dict) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(obj, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()

    def wait_ready(self, timeout: float = 90) -> bool:
        """握手：runtime 收到 hello 才会回 ready（不回就是没起来）。"""
        self.send({"v": 1, "type": "hello", "client": "chat-sim", "protocol": 1})
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                msg = self.messages.get(timeout=0.5)
            except queue.Empty:
                continue
            if msg.get("type") == "ready":
                return True
            if msg.get("type") == "__eof__":
                return False
        return False

    def close(self) -> None:
        try:
            self.send({"v": 1, "type": "shutdown"})
            time.sleep(0.5)
        except Exception:
            pass
        try:
            if self.proc.poll() is None:
                self.proc.kill()
            self.proc.wait(timeout=3)
        except Exception:
            pass


def _run_turn(rt: Runtime, text: str, *, index: int, session: str,
              timeout: int = 240) -> tuple[bool, str]:
    """发一轮，等**这一轮**跑完。

    结束信号取 runtime 的 ``status{state:"done"}``（带 task_id/run_id），
    不靠"证据条数增加了"判断——后者会把上一轮的证据算到这一轮头上，
    出现回复串台（上一轮的回复被当成这一轮的）。

    证据落盘比 done 晚约 1s，所以 done 之后再等一小会儿让证据写完。
    """
    before = _count_evidence()
    task_id = f"sim-{session}-{index}"
    run_id = f"sim-run-{session}-{index}-{int(time.time())}"
    rt.send({"v": 1, "type": "task.start", "task_id": task_id,
             "run_id": run_id, "input": text})
    reply = ""
    done = False
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            msg = rt.messages.get(timeout=0.5)
        except queue.Empty:
            msg = {}
        typ = msg.get("type", "")
        # 只认属于本轮的消息（runtime 会推 snapshot 等全局消息）
        mine = msg.get("run_id") == run_id or msg.get("task_id") == task_id
        if typ == "final" and mine:
            reply = str(msg.get("text") or "")
        elif typ == "status" and mine:
            state = str(msg.get("state") or "")
            if state in ("done", "failed"):
                done = state == "done"
        elif typ == "approval.request":
            # 放行审批：真实用户会点"同意"，拒绝会产生假的失败收据，污染看板。
            # 副作用（定时任务、记忆写入）由 tools/chat_sim_cleanup.py 事后清理。
            rt.send({"v": 1, "type": "approval.reply",
                     "task_id": msg.get("task_id", ""), "run_id": msg.get("run_id", ""),
                     "allow": True})
        elif typ == "event" and msg.get("event") == "clarify_requested" and mine:
            rt.send({"v": 1, "type": "clarify.reply",
                     "task_id": msg.get("task_id", ""), "run_id": msg.get("run_id", ""),
                     "answer": "就用默认的，别问了"})
        elif typ == "error" and mine:
            print(f"    ! 错误：{str(msg.get('message'))[:120]}")
        elif typ == "__eof__":
            print("    ! runtime 意外退出")
            return False, reply
        if done:
            break
    else:
        print(f"    ! 超时 {timeout}s")
        return False, reply

    # done 先到、证据稍后落盘：等一小会儿（最多 15s）让证据写完
    evidence_deadline = time.time() + 15
    while time.time() < evidence_deadline:
        if before >= 0 and _count_evidence() > before:
            break
        time.sleep(0.5)
    return True, reply


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--run", action="store_true", help="真的发送（默认只预览）")
    ap.add_argument("--only", default="", help="只跑这些会话（逗号分隔，1 起；如 2,3,5）")
    ap.add_argument("--rounds", type=int, default=0, help="每会话最多几轮（0=不限）")
    ap.add_argument("--timeout", type=int, default=240, help="单轮等待秒数")
    args = ap.parse_args()

    if not args.run:
        print("预览对话脚本（加 --run 才发送）：\n")
        for i, s in enumerate(SESSIONS, 1):
            print(f"=== 会话 {i} · {s['name']}（{len(s['turns'])} 轮）")
            for t in s["turns"]:
                print(f"  你：{t}")
            print()
        print(f"共 {len(SESSIONS)} 个会话。")
        return 0

    chosen = SESSIONS
    if args.only:
        picked: list[int] = []
        for part in str(args.only).split(","):
            part = part.strip()
            if not part:
                continue
            try:
                picked.append(int(part))
            except ValueError:
                print(f"无效的会话编号：{part}")
                return 2
        chosen = [SESSIONS[i - 1] for i in picked if 1 <= i <= len(SESSIONS)]

    print(f"发送前证据条数：{_count_evidence()}")
    rt = Runtime()
    if not rt.wait_ready():
        print("runtime 没就绪，放弃")
        rt.close()
        return 1
    print("runtime 已就绪\n")

    ok = 0
    total = 0
    try:
        for si, s in enumerate(chosen, 1):
            name = s["name"]
            # 每个"真人坐下来聊的天"用一个新会话：上下文独立，标签继承只在会话内发生
            rt.send({"v": 1, "type": "session.create", "name": name})
            time.sleep(1.0)
            turns = s["turns"]
            if args.rounds:
                turns = turns[:args.rounds]
            print(f"=== 会话 {si} · {name}（{len(turns)} 轮）")
            for ti, text in enumerate(turns, 1):
                before = _count_evidence()
                done, reply = _run_turn(rt, text, index=ti, session=f"{si}",
                                        timeout=args.timeout)
                after = _count_evidence()
                total += 1
                ok += 1 if done else 0
                mark = "✓" if done else "✗"
                delta = f"+{after - before}" if before >= 0 else "?"
                snippet = reply[:70].replace("\n", " ")
                print(f"  {mark} 轮{ti} 证据{delta} | 你：{text[:34]}")
                print(f"      它：{snippet}")
                time.sleep(0.4)
            print()
    finally:
        rt.close()

    print(f"完成 {ok}/{total} 轮；证据条数：{_count_evidence()}")
    return 0 if ok == total else 1


if __name__ == "__main__":
    sys.exit(main())
