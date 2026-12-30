"""YoAi Desktop Runtime — Tauri ↔ YoAiAgent 的 JSONL IPC 桥。

职责边界（严格）：
- **不改内核**：只组装 YoAiAgent（复用 yoai.bootstrap 语义），消费 astream
  事件流，翻译成协议消息；Agent Loop / 工具 / 适配器零改动。
- **事件只用现有公开信息**：Core EventType + YoAi 的 thinking/delta。
- **进程生命周期**：stdin 读命令、stdout 只写协议行、stderr 写日志；
  shutdown 取消全部任务后退出。

启动（开发模式）：
    python apps/desktop-tauri/runtime/yoai_runtime.py

PYTHONPATH 需含 yoai 的 src 与 Core 的 src（脚本内会自动探测常见位置兜底）。
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import time
from collections import deque
from pathlib import Path
from typing import Any

# --- 路径自举：兼容三种部署位置 ---
#  A) 源码树 apps/desktop-tauri/runtime/ → parents[3] = YoAi 根
#  B) 打包/执行目录 dist/runtime/       → parents[2] = YoAi 根
# 另外支持 YOAI_SRC / YAI_CORE_SRC 环境变量显式指定（脱离源码树部署时用）。
def _core_src_candidates() -> list[str]:
    """YAI_CORE_SRC 指向 Core 根目录；yai_core 可能在根/src 下，做两级探测。"""
    env = os.environ.get("YAI_CORE_SRC", "")
    if not env:
        return []
    root = Path(env)
    if (root / "yai_core").is_dir():
        return [str(root)]
    if (root / "src" / "yai_core").is_dir():
        return [str(root / "src")]
    return []


_HERE = Path(__file__).resolve()

# 生产环境 YAI_CORE_SRC 可能指向 Core/src（而不是 Core 根）。SuanliAdapter 用
# YAI_CORE_SRC 直接拼 .env 路径，指到 src 就读不到讯飞网关配置、会错误降级到
# Anthropic DeepSeek。这里在 import 任何 yoai 模块之前把它规范成 Core 根。
_env_core = os.environ.get("YAI_CORE_SRC", "").strip()
if _env_core:
    p = Path(_env_core).expanduser()
    if (p / "yai_core").is_dir() and (p.parent / ".env").is_file():
        os.environ["YAI_CORE_SRC"] = str(p.parent)

_candidates = [
    os.environ.get("YOAI_SRC", ""),      # 显式：YoAi 根（其下有 src/yoai）
    str(_HERE.parents[3] / "src"),       # A) apps/desktop-tauri/runtime → 根/src
    str(_HERE.parents[2] / "src"),       # B) dist/runtime → 根/src
    *_core_src_candidates(),             # Core 源码（yai_core 包所在）
]
for _p in _candidates:
    if _p and Path(_p).is_dir() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from protocol import (  # noqa: E402  (自举后导入)
    PROTOCOL_VERSION, Seq, approval_recorded, approval_request, archive_state,
    search_results, attachment_ready, boundary_state, browser_opened, chat_ack, chat_msg, chat_msg_updated, chat_state,
    encode, error, event, evidence_recorded, file_changed, file_content, file_tree, final,
    evolution_report, feedback_recorded, mcp_ack, mcp_config, mcp_state,
    message_updated, model_config, model_config_ack, model_fingerprint_event,
    search_config, search_config_ack,
    permission_state, ready, rsi_meta_ack, rsi_meta_state,
    rsi_promoted, rsi_rolled_back, rsi_triggered, rsi_validated, share_exported,
    skill_ack, skill_config, skill_ct_result, skill_market_state, skill_state,
    snapshot, status,
    trial_report, trial_state, usage_state,
)
from runtime_helpers import (
    _action_guard_enabled,
    _append_run_usage,
    _claim_guard_enabled,
    _data_dir,
    _first_line,
    _gate_blocked_tools,
    _log,
    _task_timeout_s,
    _usage_snapshot,
    _HIGH_RISK_TOOLS,
    runtime_data_dir,
    search_local,
)
from runtime_agent import RuntimeAgentMixin
from runtime_model import RuntimeModelMixin
from runtime_sessions import RuntimeSessionMixin
from runtime_comms import RuntimeCommsMixin
from runtime_interop import RuntimeInteropMixin
from runtime_evolution import RuntimeEvolutionMixin
from runtime_chat import RuntimeChatMixin
from runtime_tasks import RuntimeTaskMixin
from runtime_handle import RuntimeHandleMixin
from runtime_sidechat import RuntimeSideChatMixin
from runtime_handle_core import RuntimeHandleCoreMixin
from runtime_handle_files import RuntimeHandleFilesMixin
from runtime_handle_misc import RuntimeHandleMiscMixin
from runtime_handle_tools import RuntimeHandleToolsMixin
from runtime_knowledge import RuntimeKnowledgeMixin
from runtime_workbench import RuntimeWorkbenchMixin
from runtime_canvas import RuntimeCanvasMixin
from runtime_connectors import RuntimeConnectorMixin


class Runtime(
    RuntimeAgentMixin,
    RuntimeModelMixin,
    RuntimeSessionMixin,
    RuntimeCommsMixin,
    RuntimeEvolutionMixin,
    RuntimeChatMixin,
    RuntimeTaskMixin,
    RuntimeSideChatMixin,
    RuntimeHandleMixin,
    RuntimeHandleCoreMixin,
    RuntimeHandleFilesMixin,
    RuntimeHandleToolsMixin,
    RuntimeHandleMiscMixin,
    RuntimeKnowledgeMixin,
    RuntimeInteropMixin,
    RuntimeWorkbenchMixin,
    RuntimeCanvasMixin,
    RuntimeConnectorMixin,
):
    def __init__(self) -> None:
        self.seq = Seq()
        self.agent: Any = None
        self.model_id = ""
        self.model_router: Any = None     # 多模型编排路由器（无编排时为 None）
        self.model_options: dict[str, str] = {}
        self.sessions: Any = None
        self.channel: Any = None          # peer 通讯（通讯页）
        self.channel_host: Any = None     # 消息通道（IM ↔ 会话；ChannelHost）
        self.registry: dict[str, Any] = {}  # 外部智能体注册表
        self.evidence_store: Any = None   # 证据落盘（旁路）
        self.tasks: dict[str, asyncio.Task] = {}       # run_id -> task
        self.chat_tasks: dict[str, asyncio.Task] = {}  # target -> 投递任务
        self.comms_task_runs: dict[str, asyncio.Task] = {}  # task message id -> 执行任务
        self.running: dict[str, tuple[str, str]] = {}  # run_id -> (task_id, cancelled?)
        # 对话消息队列：同一时间只跑一轮，其余按顺序等待（前端“排队中”气泡即来自这里）
        # 第 4 项 session_id：任务归属发它时的会话，切走会话后出队仍回到原会话执行。
        self.task_queue: deque[tuple[str, str, str, str]] = deque()  # (task_id, run_id, input, session_id)
        self._queue_store: Any = None      # TaskQueueStore（对话队列落盘，重启/崩溃可恢复）
        self._active_chat_run: str | None = None
        self._queue_pumping = False
        self._approval_lock = asyncio.Lock()
        self.pending_approvals: dict[str, asyncio.Future] = {}
        self.stream_text: dict[str, str] = {}  # run_id -> 累积流式文本（final 空时兜底）
        self.think_buffer: dict[str, str] = {}  # run_id -> 累积 thinking（落盘用）
        self.thinking_store: Any = None
        self.projects: Any = None          # ProjectStore（项目模式）
        self.knowledge: Any = None         # KnowledgeStore（项目记忆 / 个人知识库）
        self.file_changes: Any = None      # FileChangeStore（产物/改动记录）
        self.actions: Any = None           # ConversationActions（撤回/编辑覆盖层）
        self.attachments: Any = None       # 附件目录根
        self.evolution_reports: Any = None # EvolutionReportStore（显式进化审计）
        self.feedback_store: Any = None    # FeedbackStore（R0 用户反馈信号）
        self.trial_store: Any = None       # TrialStore（R3.2 试用批次）
        self.mcp_manager: Any = None       # McpManager（标准 MCP 客户端）
        self.skill_store: Any = None       # SkillStore（技能包）
        self.skill_market: Any = None      # SkillMarket（本地技能市场）
        self.meta_store: Any = None        # MetaPolicyStore（R4）
        self.meta_evolution: Any = None    # MetaEvolution（R4）
        self.router: Any = None            # ExpertRouter（trial scope 覆盖）
        self.run_evidence: dict[str, str] = {}  # run_id -> evidence_id（反馈绑定用）
        self.scheduler: Any = None         # SchedulerHost（定时任务；YOAI_SCHEDULER=0 关闭）
        self.business: Any = None          # BusinessHost（业务任务中心）
        self.inflight: Any = None          # InflightTurns（S5-2：被打断的对话轮次）
        self.checkpoints: Any = None       # RunCheckpoints（失败/超时断点续跑）
        self._run_tools: dict[str, list[str]] = {}   # run_id -> 本轮调用过的工具名
        self._user_cancelled: set[str] = set()   # 用户主动停止的 run（不算"被打断"）
        self._write_lock = asyncio.Lock()
        self._fingerprint_monitor_task: asyncio.Task | None = None
        self._fingerprint_running = False         # 防止定时检测并发重入

    # ---- 输出 ----
    async def send(self, msg: dict[str, Any]) -> None:
        async with self._write_lock:
            sys.stdout.write(encode(msg))
            sys.stdout.flush()
        # 旁路：桌面任务关键节点（完成/失败/需审批）推送到已启用的消息通道
        host = getattr(self, "channel_host", None)
        if host is not None and isinstance(msg, dict):
            try:
                host.observe_runtime_message(msg)
            except Exception:  # noqa: BLE001
                pass
        # 旁路：同时推送到手机 YoAi App 系统通知（内部按开关与专用会话去重）
        if isinstance(msg, dict):
            try:
                self.observe_mobile_runtime_message(msg)
            except Exception:  # noqa: BLE001
                pass

    # ---- 调度器产物收集：把本次定时运行写入的文件交给 IM 推送 ----
    def _scheduler_artifacts(self, run_id: str) -> list[dict[str, Any]]:
        if self.file_changes is None:
            return []
        data_dir = runtime_data_dir()
        workspace = data_dir / "workspace"
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        try:
            records = self.file_changes.load()
        except Exception:  # noqa: BLE001
            return []
        for rec in records:
            if str(rec.get("run_id") or "") != run_id:
                continue
            if rec.get("action") not in ("create", "patch", "patch_text"):
                continue
            raw_path = str(rec.get("path") or "").strip()
            if not raw_path:
                continue
            path = Path(raw_path)
            if not path.is_absolute():
                path = workspace / path
            try:
                path = path.resolve()
                if not path.is_file():
                    continue
                size = path.stat().st_size
            except OSError:
                continue
            key = str(path)
            if key in seen:
                continue
            seen.add(key)
            out.append({
                "name": path.name, "path": key,
                "action": str(rec.get("action") or ""), "size": size,
            })
            if len(out) >= 10:
                break
        return out

    # ---- 业务任务归档：完成后的结果摘要自动进知识库，供后续检索/复用 ----
    async def _archive_business_task(self, task: dict[str, Any]) -> str:
        store = getattr(self, "knowledge", None)
        if store is None:
            return ""
        title = str(task.get("title") or "未命名业务任务").strip()
        scope = "global"
        pid = str(task.get("project_id") or "").strip()
        if pid and self.projects is not None and self.projects.get(pid) is not None:
            scope = pid
        steps = task.get("steps") if isinstance(task.get("steps"), list) else []
        artifacts = task.get("artifacts") if isinstance(task.get("artifacts"), list) else []
        lines = [
            f"业务任务：{title}",
            f"模板：{task.get('template_name') or task.get('template_id') or '自定义'}",
            f"状态：{task.get('status')}；完成 {sum(1 for s in steps if isinstance(s, dict) and s.get('status') == 'completed')}/{len(steps)} 步",
        ]
        desc = str(task.get("description") or "").strip()
        if desc:
            lines.extend(["", "目标：", desc[:800]])
        for idx, step in enumerate(steps, 1):
            if not isinstance(step, dict):
                continue
            output = str(step.get("output") or "").strip()
            if not output:
                continue
            excerpt = output[:1600] + ("…（已截断）" if len(output) > 1600 else "")
            lines.extend(["", f"## {idx}. {step.get('title') or step.get('id')}", excerpt])
        if artifacts:
            lines.extend(["", "## 产物文件"])
            for item in artifacts[:20]:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name") or "").strip()
                if name:
                    lines.append(f"- {name}（{item.get('action') or 'artifact'}）")
        content = "\n".join(lines)[:12000]
        tags = ["业务任务", str(task.get("template_name") or "").strip()]
        tags = [t for i, t in enumerate(tags) if t and t not in tags[:i]]
        entry_id = str(task.get("knowledge_id") or "").strip()
        try:
            if entry_id:
                try:
                    entry = store.update(entry_id, title=f"业务任务 · {title}",
                                         content=content, kind="note", tags=tags)
                except Exception:  # noqa: BLE001 - 旧 id 失效则重新入库
                    entry = store.add(f"业务任务 · {title}", content, kind="note",
                                      tags=tags, scope=scope, source="business",
                                      importance=3, links=[])
            else:
                entry = store.add(f"业务任务 · {title}", content, kind="note",
                                  tags=tags, scope=scope, source="business",
                                  importance=3, links=[])
            entry_id = str(entry.get("id") or "")
            await self.send({
                "v": PROTOCOL_VERSION, "type": "knowledge.changed",
                "scope": scope, "session_id": getattr(getattr(self, "business", None), "session_id", ""),
                "run_id": str(task.get("last_run_id") or ""),
                "entry_ids": [entry_id], "saved": [entry.get("title") or f"业务任务 · {title}"],
                "pending": [],
            })
            return entry_id
        except Exception as exc:  # noqa: BLE001
            _log(f"business knowledge archive failed: {exc}")
            return ""



def _stdin_commands(rt: Runtime, queue: asyncio.Queue) -> None:
    """专用线程阻塞读 stdin（daemon=True：shutdown 后进程可立即退出，
    不会像 run_in_executor 的默认线程那样在 readline 上卡住解释器退出）。"""
    import threading
    loop = asyncio.get_running_loop()

    def _read() -> None:
        while True:
            line = sys.stdin.readline()
            if not line:      # EOF = 宿主关闭
                loop.call_soon_threadsafe(queue.put_nowait, {"type": "__eof__"})
                return
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                if isinstance(obj, dict):
                    loop.call_soon_threadsafe(queue.put_nowait, obj)
                else:
                    asyncio.run_coroutine_threadsafe(
                        rt.send(error("protocol", "command must be an object")), loop)
            except json.JSONDecodeError as exc:
                asyncio.run_coroutine_threadsafe(
                    rt.send(error("protocol", f"bad json: {exc}")), loop)

    t = threading.Thread(target=_read, name="stdin-reader", daemon=True)
    t.start()


# 慢网络探测/指纹测量/回退演练：只读探测且有独立 ack 回包，放到后台任务避免队头阻塞 task.cancel 与审批
_BG_PROBE_TYPES = frozenset({
    "model.config_test", "model.fingerprint_run", "model.drill_failover", "search.config_test",
})
# 慢且同域需严格保序的重载：域内用同一把锁串行执行，域外命令照常立即处理
_BG_SERIAL_TYPES = {
    "mcp.config_set": "mcp_reload",
    "mcp.reload": "mcp_reload",
}


async def _command_consumer(rt: Any, queue: asyncio.Queue,
                            bg_tasks: set[asyncio.Task]) -> bool:
    """主循环只同步处理快命令；慢探测与重载放受跟踪的后台任务，返回 False 表示收到退出指令。"""
    domain_locks: dict[str, asyncio.Lock] = {}

    def _track(coro: Any) -> None:
        task = asyncio.create_task(coro)
        bg_tasks.add(task)

        def _done(t: asyncio.Task) -> None:
            bg_tasks.discard(t)
            if not t.cancelled() and t.exception() is not None:
                _log(f"background command failed: {t.exception()}")

        task.add_done_callback(_done)

    while True:
        cmd = await queue.get()
        typ = str(cmd.get("type") or "")
        if typ == "__eof__":
            return True
        if typ in _BG_PROBE_TYPES:
            _track(rt.handle(cmd))
            continue
        if typ in _BG_SERIAL_TYPES:
            lock = domain_locks.setdefault(_BG_SERIAL_TYPES[typ], asyncio.Lock())

            async def _serial(c: dict[str, Any] = cmd, lk: asyncio.Lock = lock) -> bool | None:
                async with lk:
                    return await rt.handle(c)

            _track(_serial())
            continue
        if not await rt.handle(cmd):
            return False


async def amain() -> None:
    rt = Runtime()
    if hasattr(rt, "_ensure_bridge_poller"):
        rt._ensure_bridge_poller()
    queue: asyncio.Queue = asyncio.Queue()
    bg_tasks: set[asyncio.Task] = set()
    _stdin_commands(rt, queue)   # 启动 daemon 读线程（非协程，不需要 create_task）
    try:
        await _command_consumer(rt, queue, bg_tasks)
    finally:
        for t in list(bg_tasks):
            t.cancel()
        if bg_tasks:
            await asyncio.gather(*list(bg_tasks), return_exceptions=True)
        if hasattr(rt, "_stop_bridge_poller"):
            try:
                await rt._stop_bridge_poller()
            except Exception as exc:  # noqa: BLE001
                _log(f"bridge poller shutdown failed: {exc}")
        if hasattr(rt, "_stop_fingerprint_monitor"):
            try:
                await rt._stop_fingerprint_monitor()
            except Exception as exc:  # noqa: BLE001
                _log(f"fingerprint monitor shutdown failed: {exc}")
        for task in list(rt.tasks.values()):
            task.cancel()
        for task in list(getattr(rt, "comms_task_runs", {}).values()):
            task.cancel()
        if rt.tasks or getattr(rt, "comms_task_runs", None):
            await asyncio.gather(*rt.tasks.values(),
                                 *getattr(rt, "comms_task_runs", {}).values(),
                                 return_exceptions=True)
        if rt.scheduler is not None:
            try:
                await rt.scheduler.shutdown()
            except Exception as exc:  # noqa: BLE001
                _log(f"scheduler shutdown failed: {exc}")
        if hasattr(rt, "_interop_shutdown"):
            try:
                await rt._interop_shutdown()
            except Exception as exc:  # noqa: BLE001
                _log(f"interop shutdown failed: {exc}")
        if getattr(rt, "channel_host", None) is not None:
            try:
                await rt.channel_host.shutdown()
            except Exception as exc:  # noqa: BLE001
                _log(f"channel host shutdown failed: {exc}")


def main() -> int:
    try:
        asyncio.run(amain())
    except KeyboardInterrupt:
        pass
    except Exception as exc:  # noqa: BLE001
        import traceback
        _log(f"fatal: {type(exc).__name__}: {exc}")
        _log(traceback.format_exc())
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
