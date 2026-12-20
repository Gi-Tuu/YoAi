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


def _data_dir() -> Path:
    """数据目录（对齐旧端便携语义：exe/runtime 同级的 output）。
    优先级：① 宿主显式传 YOAI_DATA_DIR；② dist/runtime → dist/output（旧端
    数据连续性）；③ yoai.agent._default_data_dir()（源码开发态=项目根/output）。
    """
    env = os.environ.get("YOAI_DATA_DIR", "").strip()
    if env:
        path = Path(env).expanduser()
        path.mkdir(parents=True, exist_ok=True)
        return path
    sibling = _HERE.parent.parent / "output"
    if _HERE.parent.name == "runtime" and sibling.is_dir():
        return sibling
    from yoai.agent import _default_data_dir
    return _default_data_dir()


def _gate_blocked_tools(agent: Any) -> tuple[str, ...]:
    """本轮被长期记忆门控拦下的工具名。

    为什么需要（2026-12-09）：Core 只在 gate 通过**之后**才发 TOOL_CALL 事件，
    被门控拒绝的调用只有收据（status=not_started）、没有 TOOL_CALL。采集器因此
    拿不到工具名，这类轮次会掉进 (untagged)——看板就看不出"模型反复想写记忆
    却被拒"，而这正是 RSI 最该盯的信号。这里从门控自己的记录里取回来。
    """
    gate = getattr(agent, "memory_gate", None)
    blocked = getattr(gate, "blocked_tools", None)
    if not callable(blocked):
        return ()
    try:
        return tuple(str(t) for t in blocked() or ())
    except Exception:  # noqa: BLE001 - 取不到门控记录就按旧规则算，不反噬收尾
        return ()


_HIGH_RISK_TOOLS = frozenset({
    "shell_run", "computer_batch", "computer_task",
    "mouse_action", "key_action", "window_action",
    "blender_run", "blender_render",
    "file_create", "file_patch", "forget_fact", "forget_event",
})


def _task_timeout_s() -> float:
    """单轮任务总时长上限（秒），默认 1800；YOAI_TASK_TIMEOUT_S=0 关闭。"""
    try:
        value = float(os.environ.get("YOAI_TASK_TIMEOUT_S", "1800").strip())
    except ValueError:
        value = 1800.0
    return value if value > 0 else 0.0


def _append_run_usage(rec: dict[str, Any]) -> None:
    try:
        base = _data_dir() / "runs"
        base.mkdir(parents=True, exist_ok=True)
        with open(base / "usage.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:  # noqa: BLE001
        pass


def _usage_snapshot(provider: Any) -> dict[str, int]:
    raw = getattr(provider, "total_usage", None)
    if not isinstance(raw, dict):
        return {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    return {k: int(raw.get(k, 0) or 0) for k in
            ("prompt_tokens", "completion_tokens", "total_tokens")}


def _claim_guard_enabled() -> bool:
    """「宣称完成但无工具收据」护栏开关。默认开。

    关掉（YOAI_CLAIM_GUARD=0）只是不再追问——模型的假宣称照样会出现，
    只是证据系统仍会如实记成 not_verifiable（无收据 → 不算成功）。
    """
    return os.environ.get("YOAI_CLAIM_GUARD", "1") != "0"


def _first_line(lines: Any) -> str:
    """导入知识时给无标题段落生成标题：取第一行非空文本的前 60 字。"""
    if isinstance(lines, str):
        lines = [lines]
    for line in lines or []:
        text = str(line or "").strip().lstrip("#>*- ").strip()
        if text:
            return text[:60]
    return "未命名知识"


def _log(msg: str) -> None:
    """日志只走 stderr，stdout 保持协议纯净。"""
    print(f"[yoai-runtime] {msg}", file=sys.stderr, flush=True)


def search_local(query, history_dir, sessions, actions, root, cancelled):
    """Search visible history by original ordinal and workspace names without switching agents."""
    import sqlite3
    from contextlib import closing
    from yoai.bootstrap import clean_final_text

    hits, files = [], []
    needle = query.lower()
    partial = False
    for sid in sessions:
        if cancelled.is_set() or len(hits) >= 80:
            partial = True
            break
        db = history_dir / (sid + ".db")
        if db.parent != history_dir or not db.is_file() or db.is_symlink():
            continue
        try:
            raw = str(db.resolve())
            if raw.startswith("\\\\?\\"):
                raw = raw[4:]
            with closing(sqlite3.connect(Path(raw).as_uri()+"?mode=ro", uri=True, timeout=.15)) as conn:
                conn.execute("BEGIN")
                count = conn.execute("SELECT count(*) FROM history WHERE scope=?", (sid,)).fetchone()[0]
                hidden = actions.hidden_indices(sid, count)
                rows = conn.execute("SELECT role,content FROM history WHERE scope=? ORDER BY id DESC", (sid,))
                for n, (role, content) in enumerate(rows):
                    if cancelled.is_set() or len(hits) >= 80:
                        partial = True
                        break
                    idx = count-1-n
                    if idx in hidden or role not in ("user","assistant") or not isinstance(content, str):
                        continue
                    text = clean_final_text(content) if role == "assistant" else content
                    pos = text.lower().find(needle)
                    if pos >= 0:
                        hits.append(dict(sid=sid, idx=idx, role=role,
                                         text=text[max(0,pos-36):pos+len(query)+70]))
        except (sqlite3.Error, OSError):
            partial = True

    if root:
        visited = 0
        skipped = {".git","node_modules","__pycache__",".venv","target"}
        for directory, dirs, names in os.walk(root):
            if cancelled.is_set() or visited >= 16000 or len(files) >= 60:
                partial = True
                break
            dirs[:] = [d for d in dirs if d not in skipped and not (Path(directory)/d).is_symlink()
                       and not getattr(Path(directory)/d, "is_junction", lambda: False)()]
            visited += 1
            for name in names:
                visited += 1
                if cancelled.is_set() or visited > 16000 or len(files) >= 60:
                    partial = True
                    break
                path = Path(directory)/name
                rel = path.relative_to(root).as_posix()
                if needle in rel.lower() and not path.is_symlink():
                    files.append(rel)
    return dict(hits=hits, files=files, partial=partial)


class Runtime:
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

    # ---- 调度器产物收集：把本次定时运行写入的文件交给 IM 推送 ----
    def _scheduler_artifacts(self, run_id: str) -> list[dict[str, Any]]:
        if self.file_changes is None:
            return []
        data_dir = _data_dir()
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

    # ---- 构造 agent（复用桌面生产语义，不改内核）----
    def _ensure_agent(self) -> None:
        if self.agent is not None:
            return
        from yoai.bootstrap import agent_kwargs, available_main_models
        from yoai.user_config import UserConfig
        from yoai.session import SessionManager
        from yoai.project import ProjectStore
        from yoai.file_changes import FileChangeStore
        from yoai.conversation_actions import ConversationActions, ConversationMemory
        from yai_core_sidecar_channel import make_sidecar_channel  # 本目录辅助

        data_dir = _data_dir()
        self.projects = ProjectStore(data_dir / "projects")
        from yoai.knowledge import KnowledgeStore
        self.knowledge = KnowledgeStore(data_dir / "knowledge")
        self.file_changes = FileChangeStore(data_dir)
        self.actions = ConversationActions(data_dir)
        self.attachments = data_dir / "attachments"
        from yoai.evolution import (
            EvolutionReportStore, MetaEvolution, MetaPolicyStore, TrialStore,
        )
        from yoai.evidence import FeedbackStore
        self.evolution_reports = EvolutionReportStore(data_dir)
        self.meta_store = MetaPolicyStore(data_dir)
        self.meta_evolution = MetaEvolution(self.meta_store, self.evolution_reports)
        self.feedback_store = FeedbackStore(data_dir)
        self.trial_store = TrialStore(data_dir)
        from yoai.mcp import McpManager
        from yoai.skills import SkillMarket, SkillStore
        self.mcp_manager = McpManager(data_dir)
        self.skill_store = SkillStore(data_dir)
        self.skill_market = SkillMarket(data_dir, self.skill_store)
        channel_cb = make_sidecar_channel(self._request_host)
        # 用户在配置页保存的模型网关 → 注入环境变量（仅内存），再枚举可用模型
        from yoai.model_config import ModelConfig
        ModelConfig(data_dir).apply_to_env()
        self.model_options = available_main_models()
        preferred = UserConfig(data_dir).load().get("desktop_model")
        self.model_id = preferred if isinstance(preferred, str) and preferred in self.model_options else next(iter(self.model_options))
        provider, _archive = self._build_model_provider(data_dir, self.model_id)
        self.router = getattr(provider, "router", None)
        agent_kwargs_base = agent_kwargs(data_dir, channel=channel_cb)
        agent_kwargs_base["mcp_manager"] = self.mcp_manager
        agent_kwargs_base["skill_store"] = self.skill_store
        agent_kwargs_base["knowledge"] = self.knowledge
        agent_kwargs_base["knowledge_scope"] = "global"
        # S3：对话里管理定时任务。callable 在 agent 构造时求值；调度器未开启 → 不注册任何工具
        agent_kwargs_base["extra_tool_specs"] = (
            lambda: ((self.scheduler.tool_specs() if self.scheduler is not None else [])
                     + (getattr(self, "business", None).tool_specs() if getattr(self, "business", None) is not None else [])))
        def kwargs_for_session(session: Any) -> dict[str, Any] | None:
            """项目模式：给该会话的 agent 挂项目读写工具；聊天模式返回 None 用默认。"""
            # 定时任务专用会话：独立 channel + 无人值守白名单（不弹窗、fail closed）
            if self.scheduler is not None and self.scheduler.is_session(getattr(session, "id", "")):
                return self.scheduler.agent_overrides()
            # 业务任务专用会话：同样独立、无人值守白名单，由 BusinessHost 每次运行前锁定
            if getattr(self, "business", None) is not None and getattr(self, "business", None).is_session(getattr(session, "id", "")):
                return getattr(self, "business", None).agent_overrides()
            # 消息通道会话：独立 channel（审批/澄清发到对应 IM 聊天）+ smart 权限
            host = getattr(self, "channel_host", None)
            if host is not None and host.is_session(getattr(session, "id", "")):
                return host.agent_overrides(getattr(session, "id", ""))
            if getattr(session, "mode", "chat") != "project":
                return None
            proj = self.projects.get(getattr(session, "project_id", ""))
            if proj is None:
                return None
            return {
                "project_root": proj.path,
                "project_name": proj.name,
                "file_change_store": self.file_changes,
                "knowledge_scope": proj.id,
                "change_context": {"session_id": session.id, "project_id": proj.id},
            }

        def memory_dir_for_session(session: Any) -> Path | None:
            """项目模式：记忆按项目隔离；聊天模式用全局共享目录。"""
            if getattr(session, "mode", "chat") != "project":
                return None
            pid = getattr(session, "project_id", "")
            return data_dir / "projects" / pid / "memory" if pid else None

        self.sessions = SessionManager(
            data_dir / "sessions",
            model_factory=lambda: provider,
            agent_kwargs=agent_kwargs_base,
            agent_kwargs_for_session=kwargs_for_session,
            memory_dir_for_session=memory_dir_for_session,
            memory_for_session=lambda sid, store: self._wrap_memory(
                sid, ConversationMemory(store, self.actions, sid)),
        )
        # 首次启动（数据目录为空）必须建初始会话——旧端 app.py main() 语义，
        # 否则 current_agent() 会 KeyError，新用户第一句话就失败。
        if not self.sessions.list_sessions():
            self.sessions.create("新会话")
        # 定时任务：默认开启（开箱即食）；设 YOAI_SCHEDULER=0 可显式关闭。
        # 预置心跳任务默认关闭，所以默认开启不会自动跑任何任务。失败只记日志，不影响对话。
        if os.environ.get("YOAI_SCHEDULER", "1").strip() != "0":
            try:
                from yoai.scheduler.host import SchedulerHost

                async def _push_scheduler_notice(payload: dict[str, Any]) -> None:
                    host = getattr(self, "channel_host", None)
                    if host is not None:
                        await host.push(payload)

                def _schedule_push_targets() -> list[dict[str, Any]]:
                    host = getattr(self, "channel_host", None)
                    return host.notify_target_options() if host is not None else []

                self.scheduler = SchedulerHost(
                    data_dir, self.sessions, self.send,
                    is_busy=lambda: any(not t.done() for t in self.tasks.values()),
                    channel_factory=make_sidecar_channel,
                    fallback_request=self._request_host,
                    on_history_changed=self._push_snapshot,
                    log=_log,
                    evidence_store=lambda: self.evidence_store,
                    notify_push=_push_scheduler_notice,
                    targets_provider=_schedule_push_targets,
                    file_change_store=lambda: self.file_changes,
                    artifact_resolver=self._scheduler_artifacts,
                )
            except Exception as exc:  # noqa: BLE001
                _log(f"scheduler init failed: {exc}")
                self.scheduler = None

        # 业务任务中心：独立会话 + 无人值守白名单 + 人工确认门 + 产物/知识库/IM 闭环
        if os.environ.get("YOAI_BUSINESS", "1").strip() != "0":
            try:
                from yoai.business.host import BusinessHost

                async def _push_business_notice(payload: dict[str, Any]) -> list[dict[str, Any]]:
                    host = getattr(self, "channel_host", None)
                    if host is not None:
                        return await host.push(payload)
                    return []

                def _business_push_targets() -> list[dict[str, Any]]:
                    host = getattr(self, "channel_host", None)
                    return host.notify_target_options() if host is not None else []

                self.business = BusinessHost(
                    data_dir, self.sessions, self.send,
                    is_busy=lambda: any(not t.done() for t in self.tasks.values()),
                    channel_factory=make_sidecar_channel,
                    fallback_request=self._request_host,
                    on_history_changed=self._push_snapshot,
                    notify_push=_push_business_notice,
                    targets_provider=_business_push_targets,
                    archive_provider=self._archive_business_task,
                    file_change_store=lambda: self.file_changes,
                    log=_log,
                )
            except Exception as exc:  # noqa: BLE001
                _log(f"business init failed: {exc}")
                self.business = None

        # 消息通道：IM ↔ YoAi 独立会话（Telegram 收发 + 群机器人出站推送）
        # 必须在 self.agent = current_agent() 之前建好：当前会话若恰是通道会话，
        # kwargs_for_session 会向 channel_host 取独立 channel。
        try:
            from yoai.channels import ChannelHost

            def _clean_channel_text(text: str) -> str:
                try:
                    from yoai.bootstrap import clean_final_text
                    return clean_final_text(text)
                except Exception:  # noqa: BLE001
                    return text

            async def _on_channel_inbound(msg: Any, text: str) -> None:
                biz = getattr(self, "business", None)
                if biz is None:
                    return
                try:
                    await biz.emit_event(
                        "im_message",
                        platform=str(getattr(msg, "platform", "") or ""),
                        chat_id=str(getattr(msg, "chat_id", "") or ""),
                        chat_type=str(getattr(msg, "chat_type", "private") or "private"),
                        user_id=str(getattr(msg, "user_id", "") or ""),
                        user_name=str(getattr(msg, "user_name", "") or ""),
                        chat_title=str(getattr(msg, "chat_title", "") or ""),
                        text=str(text or "")[:2000],
                    )
                except Exception as exc:  # noqa: BLE001
                    _log(f"business inbound event failed: {exc}")

            self.channel_host = ChannelHost(
                data_dir, self.sessions, self.send,
                on_history_changed=self._push_snapshot,
                model_provider=lambda: self.model_id,
                log=_log,
                clean_text=_clean_channel_text,
                scheduler=self.scheduler,
                business=getattr(self, "business", None),
                on_inbound=_on_channel_inbound,
            )
        except Exception as exc:  # noqa: BLE001
            _log(f"channel host init failed: {exc}")
            self.channel_host = None
        self.agent = self.sessions.current_agent()
        if getattr(self.agent, "context", None) is not None:
            self.knowledge.recover_facts(self.agent.context)

        # thinking 持久化（YoAi 侧，内核零改动）：历史消息也能看思考过程
        try:
            from yoai.thinking_store import ThinkingStore
            self.thinking_store = ThinkingStore(data_dir)
        except Exception as exc:  # noqa: BLE001
            _log(f"thinking store init failed: {exc}")
            self.thinking_store = None

        # 通讯基础设施：不再预置演示 peer / 演示群；旧存档里的演示数据做一次性清理
        from yoai.adapters import ExternalAgentHub
        from yoai.chat import Channel, ChatStore
        self.channel = Channel(ChatStore(data_dir / "chat" / "chat.json"))
        try:
            removed = self.channel.store.purge_demo({"p1", "p2", "p3"}, "YoAi 工作台")
            if removed["groups"] or removed["messages"]:
                _log(f"purged demo chat data: {removed}")
        except Exception as exc:  # noqa: BLE001
            _log(f"demo chat purge failed: {exc}")
        try:
            self.agent_hub: Any = ExternalAgentHub(data_dir, drop_dir=data_dir / "drops")
        except Exception as exc:  # noqa: BLE001
            _log(f"external agent hub init failed: {exc}")
            self.agent_hub = None
        try:
            from yoai.comms_tasks import CommsTaskStore
            self.comms_task_store: Any = CommsTaskStore(data_dir / "comms_tasks")
        except Exception as exc:  # noqa: BLE001
            _log(f"comms task store init failed: {exc}")
            self.comms_task_store = None

        # 证据落盘（旧端 worker.py 旁路语义：失败不影响任务）
        try:
            from yoai.evidence import EvidenceStore
            self.evidence_store = EvidenceStore(data_dir / "evidence" / "evidence.json")
        except Exception as exc:  # noqa: BLE001
            _log(f"evidence store init failed: {exc}")
            self.evidence_store = None

        # 被打断的对话轮次（S5-2）：上次进程没来得及收尾的轮次在这里变成"被打断"
        try:
            from yoai.inflight import InflightTurns
            self.inflight = InflightTurns(data_dir)
        except Exception as exc:  # noqa: BLE001
            _log(f"inflight init failed: {exc}")
            self.inflight = None
        try:
            from yoai.run_checkpoints import RunCheckpoints
            self.checkpoints = RunCheckpoints(data_dir)
        except Exception as exc:  # noqa: BLE001
            _log(f"checkpoints init failed: {exc}")
            self.checkpoints = None
        # 对话队列落盘（任务队列可靠性）：崩溃/重启后还能把排队中的消息接着跑
        try:
            from yoai.task_queue_store import TaskQueueStore
            self._queue_store = TaskQueueStore(data_dir)
        except Exception as exc:  # noqa: BLE001
            _log(f"task queue store init failed: {exc}")
            self._queue_store = None

    def _wrap_memory(self, session_id: str, memory: Any) -> Any:
        if self.scheduler is not None:
            try:
                wrapped = self.scheduler.wrap_memory(session_id, memory)
                if wrapped is not memory:
                    return wrapped
            except Exception as exc:  # noqa: BLE001
                _log(f"scheduler wrap_memory failed: {exc}")
        if getattr(self, "business", None) is not None:
            try:
                wrapped = getattr(self, "business", None).wrap_memory(session_id, memory)
                if wrapped is not memory:
                    return wrapped
            except Exception as exc:  # noqa: BLE001
                _log(f"business wrap_memory failed: {exc}")
        return memory

    async def _push_interrupted(self) -> None:
        items = self.inflight.interrupted() if self.inflight is not None else []
        await self.send({"v": PROTOCOL_VERSION, "type": "task.interrupted", "items": items})

    def _public_checkpoint(self, cp: dict[str, Any]) -> dict[str, Any]:
        inp = str(cp.get("input") or "")
        return {
            "run_id": str(cp.get("run_id", "")),
            "task_id": str(cp.get("task_id", "")),
            "session_id": str(cp.get("session_id", "")),
            "session_name": str(cp.get("session_name", "")),
            "reason": str(cp.get("reason", "")),
            "error": str(cp.get("error", ""))[:240],
            "input_preview": inp[:160],
            "input_truncated": len(inp) > 160,
            "tools": list(cp.get("tools") or [])[-12:],
            "created_at": str(cp.get("created_at", "")),
        }

    async def _push_checkpoints(self) -> None:
        items = ([self._public_checkpoint(c) for c in self.checkpoints.list()]
                 if self.checkpoints is not None else [])
        await self.send({"v": PROTOCOL_VERSION, "type": "task.checkpoints", "items": items})

    async def _request_host(self, kind: str, payload: dict[str, Any]) -> Any:
        if kind == "approval/request":
            # 只展示一个待签请求，后续请求等待本次决定。
            async with self._approval_lock:
                return await self._wait_for_host(kind, payload)
        return await self._wait_for_host(kind, payload)

    async def _wait_for_host(self, kind: str, payload: dict[str, Any]) -> Any:
        """SidecarChannel 回调：把审批/澄清发到前端并等待回答。"""
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        key = f"{kind}:{id(fut)}"
        if kind == "approval/request":
            task_id = self._current_task_id()
            run_id = self._current_run_id()
            seq = self.seq.for_run(task_id, run_id)
            tool = str(payload.get("tool", ""))
            reason = str(payload.get("prompt", "") or payload.get("reason", ""))
            if (tool in _HIGH_RISK_TOOLS or tool.startswith("mcp__")) and not reason.startswith("⚠"):
                reason = ("⚠ 高风险操作：可能执行代码、控制系统或访问外部服务，请核对参数。"
                          + (reason or "确认执行？"))
            key = f"{kind}:" + json.dumps([task_id, run_id, seq])
            self.pending_approvals[key] = fut
            await self.send(approval_request(
                task_id, run_id, seq, tool,
                reason or "确认执行该操作？",
                json.dumps(payload, ensure_ascii=False)[:800],
            ))
        # clarify 走通用 event，前端用输入框回 reply
        elif kind == "clarify/request":
            self.pending_approvals[key] = fut
            await self.send(event(
                self._current_task_id(), self._current_run_id(),
                self.seq.for_run(self._current_task_id(), self._current_run_id()),
                "clarify_requested", payload,
            ))
        try:
            result = await fut
            if kind == "approval/request":
                await self.send(event(task_id, run_id, self.seq.for_run(task_id, run_id),
                                      "approval_resolved", {"request_seq": seq, "allow": result is True,
                                                            "tool": tool}))
                try:
                    from yoai.security import audit_security
                    audit_security(_data_dir(), "approval",
                                   tool=str(payload.get("tool", "")),
                                   args=payload.get("arguments") or payload.get("args") or {},
                                   decision=bool(result),
                                   task_id=self._current_task_id(),
                                   run_id=self._current_run_id())
                except Exception:  # noqa: BLE001
                    pass
            return result
        finally:
            self.pending_approvals.pop(key, None)

    def _current_task_id(self) -> str:
        return getattr(self, "_active_task_id", "")

    def _current_run_id(self) -> str:
        return getattr(self, "_active_run_id", "")

    # ---- 状态快照（旧端侧栏卡片 + 会话管理的数据源）----
    def _model_name(self) -> str:
        try:
            from yoai.bootstrap import resolve_model_name
            return resolve_model_name(getattr(self.agent, "model", None) or self.agent)
        except Exception:  # noqa: BLE001
            return "未知"

    def _snapshot(self) -> dict[str, Any]:
        from yoai.bootstrap import clean_final_text
        from yai_core.kernel.context import Context
        context = Context("")
        sessions = [s.to_dict() for s in self.sessions.list_sessions()]
        current = self.sessions.current
        history: list[dict[str, Any]] = []
        try:
            memory = self.agent.core.memory
            pairs = (memory.history_with_indices() if hasattr(memory, "history_with_indices")
                     else list(enumerate(memory.history())))
            messages = [m for _, m in pairs]
            timestamps = self.sessions.history_timestamps(current.id, messages) if current else []
            for pos, (index, message) in enumerate(pairs):
                context.add(message)
                role = getattr(message, "role", "")
                if role not in ("user", "assistant"):
                    continue
                content = getattr(message, "content", "")
                if isinstance(content, list):
                    content = " ".join(
                        str(part.get("text", "")) for part in content
                        if isinstance(part, dict)
                    )
                if role == "assistant":
                    content = clean_final_text(str(content))
                item = {"role": role, "text": str(content), "idx": index}
                if timestamps and pos < len(timestamps):
                    item["at"] = timestamps[pos]
                history.append(item)
        except Exception as exc:  # noqa: BLE001
            _log(f"history load failed: {exc}")
        facts: dict[str, str] = {}
        try:
            facts = {str(k): str(v) for k, v in self.agent.context.list_all().items()}
        except Exception:  # noqa: BLE001
            pass
        goals: list[dict[str, Any]] = []
        try:
            goals = [dict(g) for g in self.agent.goals.list_goals(journey=True)]
        except Exception:  # noqa: BLE001
            pass
        write_stats: dict[str, int] = {}
        try:
            write_stats = {k: int(v) for k, v in self.agent.last_write_stats().items()}
        except Exception:  # noqa: BLE001
            pass
        tools: list[str] = []
        try:
            tools = [str(t) for t in self.agent.list_tools()]
        except Exception:  # noqa: BLE001
            pass
        thinking_log: list[dict[str, Any]] = []
        if self.thinking_store is not None and current:
            try:
                thinking_log = self.thinking_store.load(current.id)
            except Exception:  # noqa: BLE001
                pass
        state = snapshot(
            sessions=sessions,
            current_id=current.id if current else "",
            history=history,
            model=self._model_name(),
            facts=facts,
            goals=goals,
            write_stats=write_stats,
            tools=tools,
            thinking_log=thinking_log,
            projects=self.projects.to_list() if self.projects is not None else [],
            **(self.file_changes.summary(
                session_id=self._session_id(),
                project_id=getattr(current, "project_id", "") if current else "",
            ) if self.file_changes is not None else {"artifacts": [], "changes": []}),
        )

        state["model_id"] = self.model_id
        state["model_options"] = [{"id": key, "label": label} for key, label in self.model_options.items()]
        state["context_usage"] = {"used": min(context.total_chars(), context.max_chars), "limit": context.max_chars}
        # 会话工作模式 + 按模型对齐的上下文预算（2026-12-16）
        from yoai.agent_modes import mode_catalog, normalize_mode
        state["agent_mode"] = normalize_mode(getattr(current, "agent_mode", "normal") if current else "normal")
        state["agent_modes"] = mode_catalog()
        ctx_budget: dict[str, Any] = {}
        try:
            policy = getattr(getattr(self.agent, "core", None), "policy", None)
            max_tokens = int(getattr(self.agent, "_context_max_tokens", 0) or 0)
            ctx_budget = {
                "model": str(getattr(self.agent, "_context_model_name", "") or ""),
                "window_tokens": int(getattr(self.agent, "_context_window_tokens", 0) or 0),
                "budget_tokens": max_tokens,
                "source": str(getattr(self.agent, "_context_budget_source", "") or ""),
                "hard_tokens": int(max_tokens * 0.85) if max_tokens > 0 else 0,
                "keep_recent_rounds": int(getattr(policy, "keep_recent_rounds", 3) or 3),
            }
        except Exception:  # noqa: BLE001
            ctx_budget = {}
        state["context_budget"] = ctx_budget
        return state

    def _build_model_provider(self, data_dir: Path, model_id: str):
        """构建主对话模型：openai/responses 走多模型编排，其余/未配置退回旧路径。"""
        from yoai.bootstrap import build_main_model, build_orchestrated_model
        if model_id in ("", "openai", "responses"):
            try:
                provider, archive, router_model = build_orchestrated_model(
                    data_dir, model_id=model_id)
                self.model_router = router_model
                return provider, archive
            except Exception as exc:  # noqa: BLE001 - 编排异常不拖垮启动
                _log(f"model orchestration unavailable, fallback: {exc}")
        self.model_router = None
        return build_main_model(data_dir, model_id=model_id)

    def _model_config_view(self, cfg: Any) -> dict[str, Any]:
        """模型配置页视图：脱敏配置 + 各供应商最近 7 天健康/熔断状态 + 指纹定时与趋势。"""
        view = cfg.masked()
        try:
            from yoai.model_failover import ModelHealthStore
            cooldowns = (self.model_router.breaker_snapshot()
                         if getattr(self, "model_router", None) is not None else {})
            ids = [str(p.get("id", "")) for p in view.get("providers", [])]
            view["health"] = ModelHealthStore(_data_dir()).summary(
                ids, days=7, cooldowns=cooldowns)
        except Exception:  # noqa: BLE001 - 健康统计失败不影响配置读取
            view["health"] = {}
        try:
            from yoai.model_fingerprint_schedule import load_schedule
            view["fingerprint_schedule"] = load_schedule(_data_dir())
        except Exception:  # noqa: BLE001
            view["fingerprint_schedule"] = {}
        try:
            from yoai.model_fingerprint import fingerprint_history, fingerprint_key
            if view.get("base_url") and view.get("model"):
                key = fingerprint_key(
                    str(view.get("active_id", "") or ""),
                    str(view.get("base_url", "") or ""),
                    str(view.get("model", "") or ""),
                )
                view["fingerprint_trend"] = fingerprint_history(_data_dir(), key, limit=12)
        except Exception:  # noqa: BLE001 - 趋势读取失败不影响配置页
            pass
        return view

    async def _select_model(self, model_id: str) -> None:
        from yoai.user_config import UserConfig

        self._ensure_agent()
        if model_id not in self.model_options or any(not task.done() for task in self.tasks.values()):
            await self.send(error("protocol", "模型不可用或任务仍在执行"))
            return
        if model_id == self.model_id:
            return
        data_dir = _data_dir()
        provider, _archive = self._build_model_provider(data_dir, model_id)
        UserConfig(data_dir).save({"desktop_model": model_id})
        self.sessions.replace_model_factory(lambda: provider)
        self.agent = self.sessions.current_agent()
        self.model_id = model_id
        await self._push_snapshot()
        await self._push_permission_state()

    async def _rebuild_main_model(self) -> bool:
        """按当前环境变量重建主对话模型；有任务在跑时不打断。"""
        if self.agent is None or any(not t.done() for t in self.tasks.values()):
            return False
        from yoai.bootstrap import available_main_models
        from yoai.user_config import UserConfig
        self.model_options = available_main_models()
        data_dir = _data_dir()
        saved = UserConfig(data_dir).load().get("desktop_model")
        model_id = saved if isinstance(saved, str) and saved in self.model_options \
            else next(iter(self.model_options))
        provider, _archive = self._build_model_provider(data_dir, model_id)
        self.sessions.replace_model_factory(lambda: provider)
        self.agent = self.sessions.current_agent()
        self.model_id = model_id
        await self._push_snapshot()
        await self._push_permission_state()
        return True

    async def _handle_search_config(self, typ: str, cmd: dict[str, Any]) -> None:
        """联网搜索配置：读取（脱敏）/ 保存即生效 / 草稿测试。"""
        from yoai.web_search import SearchConfig, test_provider
        cfg = SearchConfig(_data_dir())
        try:
            if typ == "search.config_get":
                await self.send(search_config(config=cfg.view()))
                return

            patch: dict[str, Any] = {}
            if isinstance(cmd.get("patch"), dict):
                patch.update(cmd["patch"])
            for key in ("tavily_enabled", "tavily_api_key", "searxng_url",
                        "serper_api_key", "brave_api_key", "exa_api_key",
                        "jina_mode", "jina_api_key", "language"):
                if key in cmd:
                    patch[key] = cmd[key]

            if typ == "search.config_set":
                cfg.save(patch)
                await self.send(search_config_ack(
                    message="搜索配置已保存并生效",
                    config=cfg.view(),
                ))
                return

            # search.config_test：用已保存配置 + 本次草稿合并后的配置测试，不落盘
            draft = cfg.merge(patch)
            query = str(cmd.get("query") or "Python 官方文档").strip() or "Python 官方文档"
            result = await asyncio.to_thread(
                test_provider, query, 3, config=draft)
            if result.get("ok"):
                names = ",".join(result.get("providers", {}).get("succeeded", [])) or "-"
                msg = (f"搜索测试成功：{result.get('count', 0)} 条结果，"
                       f"来源 {names}，用时 {result.get('elapsed_ms', 0)}ms")
            else:
                msg = f"搜索测试失败：{result.get('error') or '没有返回结果'}"
            await self.send(search_config_ack(
                message=msg, config=cfg.view(), test=result))
        except (ValueError, OSError) as exc:
            await self.send(error("search", f"搜索配置操作失败：{exc}"))

    async def _handle_model_config(self, typ: str, cmd: dict[str, Any]) -> None:
        """模型网关配置：读取（脱敏）/ 保存并生效 / 测试连接 / 多供应商切换与删除。"""
        from yoai.model_config import ModelConfig
        cfg = ModelConfig(_data_dir())
        try:
            if typ == "model.config_get":
                await self.send(model_config(config=self._model_config_view(cfg)))
                return

            if typ == "model.routing_set":
                roles = cmd.get("roles") if isinstance(cmd.get("roles"), dict) else {}
                fallback_ids = cmd.get("fallback_ids") if isinstance(cmd.get("fallback_ids"), list) else []
                cfg.save_routing(roles, fallback_ids)
                cfg.apply_to_env()
                rebuilt = await self._rebuild_main_model()
                msg = "模型编排已保存并生效" if rebuilt else "模型编排已保存（有任务在运行，空闲后生效）"
                await self.send(model_config_ack(
                    message=msg, config=self._model_config_view(cfg),
                ))
                return

            if typ == "model.provider_switch":
                pid = str(cmd.get("provider_id", "") or "")
                data = cfg.switch_provider(pid)
                cfg.apply_to_env()
                await self._rebuild_main_model()
                active = next((p for p in data["providers"] if p["id"] == data["active_id"]), None)
                name = active.get("name", "") if active else ""
                await self.send(model_config_ack(
                    message=f"已切换到供应商：{name}" if name else "已切换供应商",
                    config=self._model_config_view(cfg),
                ))
                return

            if typ == "model.provider_delete":
                pid = str(cmd.get("provider_id", "") or "")
                cfg.delete_provider(pid)
                cfg.apply_to_env()
                await self._rebuild_main_model()
                await self.send(model_config_ack(
                    message="供应商已删除", config=self._model_config_view(cfg),
                ))
                return

            if typ == "model.drill_failover":
                route = "main"
                result: dict[str, Any]
                if self.model_router is None:
                    try:
                        self._ensure_agent()
                    except Exception as exc:  # noqa: BLE001
                        _log(f"drill ensure agent failed: {exc}")
                router_obj = self.model_router
                if router_obj is None:
                    result = {
                        "ok": False, "mode": "none", "role": "main", "role_label": "主对话",
                        "chain": [], "steps": [],
                        "message": "当前没有可用的多模型编排路由：请先保存模型配置并确认主对话已启用 OpenAI 兼容或 Responses 后端。",
                    }
                else:
                    try:
                        result = await router_obj.drill_failover(route)
                    except Exception as exc:  # noqa: BLE001 - 演练失败要返回可读原因
                        result = {
                            "ok": False, "mode": "error", "role": "main", "role_label": "主对话",
                            "chain": [], "steps": [],
                            "message": f"回退演练执行失败：{type(exc).__name__}: {str(exc)[:160]}",
                        }
                await self.send(model_config_ack(
                    message=str(result.get("message", "回退演练完成")),
                    config=self._model_config_view(cfg),
                    drill=result,
                ))
                return

            if typ == "model.config_test":
                # 用请求里的临时配置做最小验证，不落盘、不改当前生效配置
                patch = {k: cmd.get(k, "") for k in
                         ("backend", "base_url", "api_key", "model", "context_window")}
                headers = cmd.get("headers") or {}
                patch["headers"] = headers if isinstance(headers, dict) else {}
                # 前端拿着脱敏 key 来测试：还原成该供应商已保存的真 key
                pid: str | None = str(cmd.get("provider_id", "") or "") \
                    if "provider_id" in cmd else None
                patch["api_key"] = cfg.resolve_key(pid, patch["api_key"])
                ok, detail = await asyncio.to_thread(self._test_model_config, patch)
                await self.send(model_config_ack(
                    message=f"连接{'成功' if ok else '失败'}：{detail}",
                    config=self._model_config_view(cfg),
                ))
                return

            if typ == "model.fingerprint_run":
                # 测指纹：裸 API 固定探针 + 本地基线/历史；不落盘 key、不影响当前生效配置
                from yoai.model_fingerprint import run_fingerprint
                patch = {k: cmd.get(k, "") for k in
                         ("backend", "base_url", "api_key", "model", "context_window")}
                headers = cmd.get("headers") or {}
                patch["headers"] = headers if isinstance(headers, dict) else {}
                pid = str(cmd.get("provider_id", "") or "")
                patch["api_key"] = cfg.resolve_key(pid, patch["api_key"])
                result = await asyncio.to_thread(
                    run_fingerprint, patch, _data_dir(),
                    provider_id=pid,
                    provider_name=str(cmd.get("provider_name", "") or ""),
                    samples=cmd.get("samples", 1),
                )
                await self.send(model_config_ack(
                    message=str(result.get("message") or "指纹测量完成"),
                    config=self._model_config_view(cfg),
                    fingerprint=result,
                ))
                return

            if typ == "model.fingerprint_baseline":
                from yoai.model_fingerprint import set_fingerprint_baseline
                key = str(cmd.get("key", "") or "")
                snapshot_id = str(cmd.get("snapshot_id", "") or "")
                set_fingerprint_baseline(_data_dir(), key, snapshot_id)
                await self.send(model_config_ack(
                    message="已将本次指纹结果设为基线",
                    config=self._model_config_view(cfg),
                ))
                return

            if typ == "model.fingerprint_schedule_set":
                from yoai.model_fingerprint_schedule import schedule_message, set_schedule
                sched = set_schedule(_data_dir(), {
                    "enabled": bool(cmd.get("enabled", False)),
                    "interval_minutes": cmd.get("interval_minutes", 24 * 60),
                    "samples": cmd.get("samples", 1),
                })
                if sched.get("enabled"):
                    self._ensure_fingerprint_monitor()
                await self.send(model_config_ack(
                    message=schedule_message(sched),
                    config=self._model_config_view(cfg),
                    fingerprint_schedule=sched,
                ))
                return

            # model.config_set
            patch = {k: cmd.get(k, "") for k in
                     ("backend", "base_url", "api_key", "model", "context_window")}
            headers = cmd.get("headers") or {}
            patch["headers"] = headers if isinstance(headers, dict) else {}
            if "provider_id" in cmd:
                patch["name"] = str(cmd.get("provider_name", "") or "")
                cfg.save_provider(patch, provider_id=str(cmd.get("provider_id", "") or ""),
                                  activate=True)
            else:
                # 兼容旧调用：不带 provider_id 时保存当前生效供应商
                cfg.save(patch)
            cfg.apply_to_env()
            # 重建主对话模型：有任务在跑时不打断（与 _select_model 同口径）
            await self._rebuild_main_model()
            await self.send(model_config_ack(
                message="模型配置已保存并生效", config=self._model_config_view(cfg),
            ))
        except (ValueError, OSError) as exc:
            await self.send(error("model", f"模型配置操作失败：{exc}"))

    # ---- 指纹定时监控（后台轻量定时器，不经过对话 agent，不烧额外工具 token） ----

    def _ensure_fingerprint_monitor(self) -> None:
        """启动指纹定时监控协程；重复调用无副作用。"""
        task = getattr(self, "_fingerprint_monitor_task", None)
        if task is not None and not task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._fingerprint_monitor_task = loop.create_task(
            self._fingerprint_monitor_loop(), name="yoai-fingerprint-monitor")

    async def _stop_fingerprint_monitor(self) -> None:
        task = getattr(self, "_fingerprint_monitor_task", None)
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self._fingerprint_monitor_task = None

    async def _fingerprint_monitor_loop(self) -> None:
        # 30 秒检查一次是否到点；到点才发裸 API 探针，不会没有任务也产生 token。
        while True:
            try:
                await self._run_scheduled_fingerprint_if_due()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 定时器异常不能拖垮 runtime
                _log(f"fingerprint monitor error: {exc}")
            await asyncio.sleep(30)

    async def _run_scheduled_fingerprint_if_due(self, now: Any = None) -> dict[str, Any] | None:
        """检查并执行一次到点的定时指纹检测；未开启/未到点返回 None。"""
        from yoai.model_fingerprint_schedule import (
            is_due, load_schedule, record_run, should_alert,
        )
        data_dir = _data_dir()
        sched = load_schedule(data_dir)
        if not is_due(sched, now):
            return None
        if getattr(self, "_fingerprint_running", False):
            return None
        self._fingerprint_running = True
        try:
            from yoai.model_config import ModelConfig
            from yoai.model_fingerprint import fingerprint_history, run_fingerprint
            try:
                cfg = ModelConfig(data_dir)
                view = cfg.masked()
                patch = {k: view.get(k, "") for k in
                         ("backend", "base_url", "model", "context_window")}
                headers = view.get("headers") or {}
                patch["headers"] = headers if isinstance(headers, dict) else {}
                patch["api_key"] = cfg.resolve_key(None, "")
                result = await asyncio.to_thread(
                    run_fingerprint, patch, data_dir,
                    provider_id=str(view.get("active_id", "") or ""),
                    provider_name=str(view.get("name", "") or ""),
                    samples=int(sched.get("samples") or 1),
                )
            except Exception as exc:  # noqa: BLE001 - 异常也记录并推进下次，避免反复重试
                result = {
                    "ok": False, "key": "", "provider": {},
                    "message": f"定时指纹检测失败：{type(exc).__name__}: {str(exc)[:160]}",
                    "error": str(exc)[:300], "snapshot": None, "comparison": None,
                    "history_count": 0,
                }
            updated = record_run(data_dir, result, now=now)
            trend = None
            try:
                key = str(result.get("key") or "")
                if key:
                    trend = fingerprint_history(data_dir, key, limit=12)
            except Exception:  # noqa: BLE001
                trend = None
            try:
                await self.send(model_fingerprint_event(
                    fingerprint=result, schedule=updated,
                    alert=should_alert(result), trend=trend,
                ))
            except Exception as exc:  # noqa: BLE001 - 输出断开时不拖垮后台循环
                _log(f"fingerprint event send failed: {exc}")
            return result
        finally:
            self._fingerprint_running = False

    @staticmethod
    def _test_model_config(patch: dict[str, Any]) -> tuple[bool, str]:
        """最小连通性验证：列模型 + 一句 chat，不发真实任务。key 不回显。"""
        backend = str(patch.get("backend", "openai")).strip().lower()
        base = str(patch.get("base_url", "")).strip().rstrip("/")
        key = str(patch.get("api_key", "")).strip()
        model = str(patch.get("model", "")).strip()
        if not (base and key and model):
            return False, "URL / API Key / 模型名不能为空"
        # 临时覆盖环境变量，测试后恢复：不能污染当前正在生效的配置
        keys = (("YOAI_RESPONSES_BASE_URL", "YOAI_RESPONSES_API_KEY",
                 "YOAI_RESPONSES_MODEL", "YOAI_RESPONSES_HEADERS")
                if backend == "responses" else
                ("YOAI_BASE_URL", "YOAI_API_KEY", "YOAI_MODEL"))
        saved = {k: os.environ.get(k) for k in keys}
        try:
            from yoai.models.responses_adapter import ResponsesAdapter
            if backend == "responses":
                adapter = ResponsesAdapter(timeout_s=30)
                os.environ["YOAI_RESPONSES_BASE_URL"] = base
                os.environ["YOAI_RESPONSES_API_KEY"] = key
                os.environ["YOAI_RESPONSES_MODEL"] = model
                hdrs = patch.get("headers") or {}
                os.environ["YOAI_RESPONSES_HEADERS"] = ",".join(
                    f"{k}={v}" for k, v in hdrs.items())
            else:
                from yoai.models.openai_compat_adapter import OpenAICompatAdapter
                adapter = OpenAICompatAdapter(timeout_s=30)
                os.environ["YOAI_BASE_URL"] = base
                os.environ["YOAI_API_KEY"] = key
                os.environ["YOAI_MODEL"] = model
            result = adapter.send("只回复：OK")
            if not result.ok:
                return False, result.detail[:120]
            return True, f"模型 {model} 响应正常"
        except Exception as exc:  # noqa: BLE001 - 测试连接要吞掉所有异常返回友好信息
            return False, f"{type(exc).__name__}: {str(exc)[:100]}"
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def _session_id(self) -> str:
        current = getattr(self.sessions, "current", None) if self.sessions else None
        return str(current.id) if current else ""

    def _file_root(self) -> tuple[Path, str]:
        """文件面板根目录：项目会话=项目文件夹；聊天会话=data_dir/workspace。

        与项目工具同一套越界防护（resolve_in_project），面板只读，不发放写能力。
        """
        current = getattr(self.sessions, "current", None) if self.sessions else None
        if current is not None and getattr(current, "mode", "chat") == "project":
            proj = self.projects.get(getattr(current, "project_id", "")) if self.projects else None
            if proj is not None:
                return Path(proj.path).resolve(), f"项目 · {proj.name}"
        root = _data_dir() / "workspace"
        root.mkdir(parents=True, exist_ok=True)
        return root.resolve(), "工作区"

    def _agents_clear(self) -> None:
        """清空会话 agent 缓存（项目变更/删除后必须重建，否则工具集是旧的）。"""
        if self.sessions is not None and hasattr(self.sessions, "_agents"):
            self.sessions._agents.clear()

    def _sync_permission_for_session(self, agent: Any = None, *, is_new: bool = False) -> str:
        """把指定 agent 的 policy 设为「该会话自己的」档位，返回档位名。

        按会话独立：每个 session 首次使用时把初始档位固化为自己的，
        之后各会话改档互不影响。is_new=True 时初始值取全局默认（不继承上一会话）。
        """
        from yoai.bootstrap import apply_permission_level, permission_level_of
        from yoai.user_config import UserConfig

        target = agent if agent is not None else self.agent
        if self.scheduler is not None and self.scheduler.owns(target):
            return "smart"   # 定时任务会话的权限由调度器在每次运行前锁定，不跟随档位
        if getattr(self, "business", None) is not None and getattr(self, "business", None).owns(target):
            return "smart"   # 业务任务会话固定无人值守白名单，由 BusinessHost 每次运行前锁定
        ch_host = getattr(self, "channel_host", None)
        if ch_host is not None and ch_host.owns(target):
            return "smart"   # 消息通道会话固定 smart，写操作发到对应 IM 聊天审批
        policy = getattr(getattr(target, "core", None), "policy", None)
        if policy is None:
            return ""
        # 防止改到 SessionManager 共享的 policy 模板（新会话会继承）
        import copy as _copy
        policy = _copy.copy(policy)
        target.core.policy = policy
        executor = getattr(target.core, "executor", None)
        if executor is not None:
            executor.policy = policy
        cfg = UserConfig(_data_dir())
        sid = self._session_id()
        if not sid:
            return permission_level_of(policy)
        level = cfg.permission_level(sid)
        if not level:
            # 未存过：优先全局默认；没有全局默认时用当前 policy（由环境变量/
            # 构造参数决定）作为初始值。create 时 agent 是全新的，policy 本就
            # 是环境默认，不会继承另一个会话改过的档位。
            level = cfg.default_level() or permission_level_of(policy) or "smart"
            cfg.apply_default_to(sid, level)
        apply_permission_level(policy, level)
        return level

    # ---- 会话工作模式（normal / plan / goal，2026-12-16）----
    def _current_agent_mode(self) -> str:
        from yoai.agent_modes import normalize_mode
        cur = self.sessions.current if self.sessions is not None else None
        return normalize_mode(getattr(cur, "agent_mode", "normal") if cur else "normal")

    def _apply_agent_mode(self, agent: Any = None) -> None:
        """把当前会话模式落到 agent：Plan 强制只读策略；Goal 提高迭代上限；退出时恢复。"""
        from yoai.agent_modes import normalize_mode
        target = agent if agent is not None else self.agent
        if target is None:
            return
        if self.scheduler is not None and self.scheduler.owns(target):
            return
        if getattr(self, "business", None) is not None and getattr(self, "business", None).owns(target):
            return
        ch_host = getattr(self, "channel_host", None)
        if ch_host is not None and ch_host.owns(target):
            return
        mode = normalize_mode(self._current_agent_mode())
        core = getattr(target, "core", None)
        loop = getattr(core, "loop", None) or getattr(core, "_loop", None)
        saved = getattr(target, "_goal_saved_max_iters", None)
        if mode != "goal" and saved is not None and loop is not None:
            loop.max_iters = saved
            target._goal_saved_max_iters = None
        if mode == "plan":
            from yoai.bootstrap import apply_permission_level
            policy = getattr(core, "policy", None)
            if policy is not None:
                import copy as _copy
                policy = _copy.copy(policy)
                core.policy = policy
                executor = getattr(core, "executor", None)
                if executor is not None:
                    executor.policy = policy
                apply_permission_level(policy, "readonly")
                target._plan_policy_active = True
        elif getattr(target, "_plan_policy_active", False):
            target._plan_policy_active = False
            # 退出 Plan：恢复该会话自己保存的权限档位
            self._sync_permission_for_session(target)
        if mode == "goal" and loop is not None:
            if saved is None:
                target._goal_saved_max_iters = int(getattr(loop, "max_iters", 0) or 0)
                saved = target._goal_saved_max_iters
            loop.max_iters = max(int(saved or 0), 24)

    def _set_agent_mode(self, mode: str) -> bool:
        from yoai.agent_modes import normalize_mode
        mode = normalize_mode(mode)
        sid = self._session_id()
        if not sid or self.sessions is None:
            return False
        if not self.sessions.set_agent_mode(sid, mode):
            return False
        self._apply_agent_mode(self.agent)
        return True

    def _mode_prompt_input(self, agent: Any, text: str) -> str:
        from yoai.agent_modes import build_mode_input
        mode = self._current_agent_mode()
        if mode == "normal":
            return text
        active_goals: list[dict[str, Any]] = []
        try:
            active_goals = [dict(g) for g in agent.goals.list_goals()
                            if str(g.get("status", "")) == "active"]
        except Exception:  # noqa: BLE001
            pass
        return build_mode_input(text, mode, active_goals=active_goals)

    async def _push_permission_state(self) -> None:
        """推当前会话的权限档位给前端（UI 控件显示）。"""
        from yoai.bootstrap import permission_level_of
        from yoai.user_config import UserConfig
        level = self._sync_permission_for_session()
        try:
            self._apply_agent_mode(self.agent)
        except Exception as exc:  # noqa: BLE001
            _log(f"apply agent mode failed: {exc}")
        mode = self._current_agent_mode()
        if not level:
            level = permission_level_of(
                getattr(getattr(self.agent, "core", None), "policy", None)) or \
                UserConfig(_data_dir()).default_level() or "smart"
        descriptions = {
            "full": "允许完全访问：所有工具自动执行，不弹窗",
            "smart": "智能访问：只读/记忆类自动放行，写操作弹窗确认",
            "manual": "手批访问：每个工具调用都弹窗确认",
            "readonly": "只读访问：只放行只读工具，写操作直接拒绝（不弹窗）",
        }
        env_mode = os.environ.get("YOAI_PERMISSION_MODE", "").strip().lower()
        default_level = UserConfig(_data_dir()).default_level() or (
            "full" if env_mode == "allow_all" else "smart")
        if self.scheduler is not None and self.scheduler.is_session(self._session_id()):
            await self.send(permission_state(
                level="smart", default_level=default_level,
                description="定时任务会话：固定为无人值守白名单（只读 + 记忆类），其他工具需要你手动确认"))
            return
        if getattr(self, "business", None) is not None and getattr(self, "business", None).is_session(self._session_id()):
            await self.send(permission_state(
                level="smart", default_level=default_level,
                description="业务任务会话：按步骤无人值守白名单运行；人工确认由业务任务页处理"))
            return
        ch_host = getattr(self, "channel_host", None)
        if ch_host is not None and ch_host.is_session(self._session_id()):
            await self.send(permission_state(
                level="smart", default_level=default_level,
                description="消息通道会话：只读自动放行，其余操作发到对应聊天里审批"))
            return
        if mode == "plan":
            level = "readonly"
            descriptions = {**descriptions, "readonly": "Plan 模式：本轮强制只读（只调研并输出计划），退出 Plan 后恢复原权限档位"}
        await self.send(permission_state(
            level=level, description=descriptions.get(level, ""), default_level=default_level))

    async def _push_snapshot(self) -> None:
        if self.sessions is None:
            return
        await self.send(self._snapshot())

    # ---- 通讯页 ----
    EXTERNAL_PEER_PREFIX = "ext-"

    def _chat_state(self) -> dict[str, Any]:
        conversations: list[dict[str, Any]] = []
        try:
            for peer in self.channel.peers.values():
                is_external = getattr(peer, "adapter", None) is not None
                conversations.append({
                    "id": peer.id, "name": peer.name, "kind": "peer",
                    "members": 1, "external": is_external,
                })
            for group in self.channel.groups():
                conversations.append({
                    "id": group.id, "name": group.name, "kind": "group",
                    "members": len(group.members),
                    "member_ids": list(group.members),
                })
        except Exception as exc:  # noqa: BLE001
            _log(f"chat state failed: {exc}")
        external: list[dict[str, Any]] = []
        hidden = 0
        hub = getattr(self, "agent_hub", None)
        if hub is not None:
            try:
                external = hub.list_agents()
                hidden = hub.hidden_count()
            except Exception as exc:  # noqa: BLE001
                _log(f"external agents state failed: {exc}")
        return chat_state(conversations=conversations, external=external,
                          hidden_builtin=hidden)

    def _chat_entry_payload(self, m: Any) -> dict[str, Any]:
        own = m.sender == "user"
        meta = m.meta if isinstance(m.meta, dict) else {}
        task = meta.get("task") if isinstance(meta.get("task"), dict) else None
        files = meta.get("files") if isinstance(meta.get("files"), list) else None
        if task:
            files = task.get("files") or []
        entry: dict[str, Any] = {
            "id": str(getattr(m, "id", "")),
            "sender": str(m.sender),
            "name": "我" if own else str(meta.get("peer_name", m.sender)),
            "content": str(m.content),
            "own": own,
            "at": str(getattr(m, "timestamp", "")),
            "kind": str(getattr(m, "kind", "chat") or "chat"),
        }
        if task:
            entry["task"] = task
            entry["files"] = files or []
        elif files:
            entry["files"] = files
        return entry

    def _chat_history(self, target: str) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        try:
            for m in self.channel.history(target):
                out.append(self._chat_entry_payload(m))
        except Exception as exc:  # noqa: BLE001
            _log(f"chat history failed: {exc}")
        return out

    # ---- 通讯任务（外部智能体任务化 + 文件/产物）----
    @staticmethod
    def _comms_now() -> str:
        from datetime import datetime, timezone
        return datetime.now(timezone.utc).isoformat()

    @staticmethod
    def _parse_deadline(value: str) -> float | None:
        from datetime import datetime, timezone
        raw = str(value or "").strip()
        if not raw:
            return None
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()

    def _comms_task_store(self):
        store = getattr(self, "comms_task_store", None)
        if store is None:
            try:
                from yoai.comms_tasks import CommsTaskStore
                store = CommsTaskStore(_data_dir() / "comms_tasks")
                self.comms_task_store = store
            except Exception as exc:  # noqa: BLE001
                _log(f"comms task store init failed: {exc}")
                return None
        return store

    async def _update_comms_task(self, message_id: str, patch: dict[str, Any], *,
                                 push: bool = True) -> Any:
        updated = self.channel.store.update_message_meta(message_id, {"task": patch})
        if updated is not None and push:
            task = (updated.meta or {}).get("task") or {}
            await self.send(chat_msg_updated(
                target=str(updated.recipient), id=str(updated.id),
                task=task, at=self._comms_now()))
        return updated

    async def _cancel_task_letter(self, message: Any) -> None:
        task = (message.meta or {}).get("task") if isinstance(message.meta, dict) else None
        if not isinstance(task, dict):
            return
        letter_id = str(task.get("letter_id") or "")
        if not letter_id:
            return
        peer = self.channel.peers.get(str(message.recipient))
        adapter = getattr(peer, "adapter", None)
        cancel = getattr(adapter, "cancel", None)
        if callable(cancel):
            try:
                await asyncio.to_thread(cancel, letter_id)
            except Exception as exc:  # noqa: BLE001
                _log(f"cancel bridge letter failed: {exc}")

    async def _start_comms_task(
        self, target: str, title: str, text: str, *,
        deadline: str = "", file_payloads: list[dict[str, Any]] | None = None,
        retry_inputs: list[dict[str, Any]] | None = None,
        retry_of: str = "", task_id: str = "",
    ) -> tuple[str, str]:
        """创建并启动一条任务消息。返回 (task_id, error)；error 非空表示未创建。"""
        from yoai.chat import Message
        from yoai.comms_tasks import TaskFileError
        peer = self.channel.peers.get(target)
        if peer is None or getattr(peer, "adapter", None) is None:
            return "", "请选择一个外部智能体单聊"
        adapter = getattr(peer, "adapter", None)
        if not bool(getattr(adapter, "enabled", True)):
            return "", "该外部智能体已停用，请先启用"
        goal = str(text or "").strip()
        if not goal:
            return "", "任务目标不能为空"
        deadline_raw = str(deadline or "").strip()
        deadline_ts = self._parse_deadline(deadline_raw)
        if deadline_raw and deadline_ts is None:
            return "", "截止时间格式无效"
        if deadline_ts is not None and deadline_ts <= time.time():
            return "", "截止时间必须晚于当前时间"
        store = self._comms_task_store()
        if store is None:
            return "", "任务文件存储未初始化"
        tid = task_id or ("t_" + __import__("uuid").uuid4().hex[:12])
        try:
            if retry_inputs is not None:
                inputs = store.copy_inputs(tid, retry_inputs)
            else:
                inputs = store.save_inputs(tid, file_payloads)
        except TaskFileError as exc:
            return "", str(exc)
        now = self._comms_now()
        task = {
            "id": tid,
            "title": str(title or "").strip() or "任务",
            "status": "queued",
            "deadline": deadline_raw,
            "created_at": now,
            "updated_at": now,
            "files": inputs,
            "artifacts": [],
            "warnings": [],
            "letter_id": "",
            "error": "",
            "result": "",
            "retry_of": str(retry_of or ""),
        }
        message = Message.create("user", target, goal, kind="task", meta={"task": task})
        await self.send(chat_msg(
            target=target, sender="user", name="我", content=goal, own=True,
            at=message.timestamp, id=message.id, kind="task", task=task,
            files=inputs or None,
        ))
        try:
            self.channel._emit(message)  # noqa: SLF001 - 与 channel 内部落盘同一路径
        except Exception as exc:  # noqa: BLE001
            return "", f"任务消息落盘失败：{exc}"
        run = asyncio.create_task(self._run_comms_task(message, target))
        self.comms_task_runs[message.id] = run
        return tid, ""

    async def _run_comms_task(self, message: Any, target: str) -> None:
        from yoai.chat import Message
        task = (message.meta or {}).get("task") or {}
        task_id = str(task.get("id") or "")
        try:
            await self._update_comms_task(message.id, {
                "status": "running", "updated_at": self._comms_now()})
            peer = self.channel.peers.get(target)
            if peer is None or getattr(peer, "adapter", None) is None:
                await self._update_comms_task(message.id, {
                    "status": "failed", "error": "外部智能体已不可用",
                    "updated_at": self._comms_now()})
                return
            loop = asyncio.get_running_loop()

            def on_letter(letter_id: str) -> None:
                def apply() -> None:
                    current = self.channel.store.get_message(message.id)
                    status = str((((current.meta or {}).get("task") or {})
                                  if current is not None else {}).get("status") or "")
                    if status in ("cancelled", "timeout"):
                        # 取消/超时发生在信件投递途中：拿到 letter_id 后立刻撤回，避免外部再取到
                        async def cancel_late() -> None:
                            peer = self.channel.peers.get(target)
                            cancel = getattr(getattr(peer, "adapter", None), "cancel", None)
                            if callable(cancel):
                                try:
                                    await asyncio.to_thread(cancel, letter_id)
                                except Exception as exc:  # noqa: BLE001
                                    _log(f"cancel late letter failed: {exc}")
                        asyncio.ensure_future(cancel_late())
                        return
                    asyncio.ensure_future(self._update_comms_task(
                        message.id, {"letter_id": letter_id, "updated_at": self._comms_now()},
                        push=False))
                try:
                    loop.call_soon_threadsafe(apply)
                except RuntimeError:
                    pass

            try:
                res = await peer.handle_result(message, on_letter)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                await self._update_comms_task(message.id, {
                    "status": "failed", "error": f"{type(exc).__name__}: {exc}",
                    "updated_at": self._comms_now()})
                return
            current = self.channel.store.get_message(message.id)
            cur_task = ((current.meta or {}).get("task") if current is not None else {}) or {}
            if str(cur_task.get("status") or "") in ("cancelled", "timeout"):
                return  # 已取消/超时：迟到结果不再覆盖终态
            meta = res.meta if isinstance(res.meta, dict) else {}
            letter_id = str(meta.get("letter_id") or "")
            patch: dict[str, Any] = {"updated_at": self._comms_now()}
            if letter_id:
                patch["letter_id"] = letter_id
            if res.ok and res.text:
                store = self._comms_task_store()
                artifacts: list[dict[str, Any]] = []
                warnings: list[str] = []
                if store is not None and meta.get("files"):
                    artifacts, warnings = await asyncio.to_thread(
                        store.save_artifacts, task_id, meta.get("files"))
                patch.update(status="done", result=str(res.text)[:2000],
                             artifacts=artifacts, warnings=warnings, error="")
                await self._update_comms_task(message.id, patch)
                reply = Message.create(
                    target, "user", str(res.text), kind="reply",
                    meta={"in_reply_to": message.id, "peer_name": peer.name,
                          "task_id": task_id, "files": artifacts},
                )
                self.channel._emit(reply)  # noqa: SLF001
                await self.send(chat_msg(
                    target=target, sender=target, name=str(peer.name),
                    content=str(reply.content), own=False, at=reply.timestamp,
                    id=reply.id, kind="reply", files=artifacts or None,
                ))
            elif meta.get("bridge") and meta.get("pending") and not meta.get("cancelled"):
                patch.update(status="waiting", error="", result=str(res.detail)[:300])
                await self._update_comms_task(message.id, patch)
            else:
                patch.update(status="failed", error=str(res.detail or "调用失败")[:500])
                await self._update_comms_task(message.id, patch)
        finally:
            self.comms_task_runs.pop(str(message.id), None)

    async def _handle_chat_task(self, typ: str, cmd: dict[str, Any]) -> None:
        """任务命令：创建（带附件/截止时间）、取消、重试、打开产物文件。"""
        from yoai.comms_tasks import TaskFileError
        target = str(cmd.get("target", ""))
        task_id = str(cmd.get("task_id") or "")
        ok, message = True, ""
        if typ == "chat.task.create":
            title = str(cmd.get("title") or "").strip() or "任务"
            text = str(cmd.get("text") or "")
            deadline = str(cmd.get("deadline") or "")
            raw_files = cmd.get("files")
            files = raw_files if isinstance(raw_files, list) else []
            if len(files) > 5:
                ok, message = False, "一次最多附带 5 个附件"
            else:
                _, err = await self._start_comms_task(
                    target, title, text, deadline=deadline, file_payloads=files)
                if err:
                    ok, message = False, err
        elif typ == "chat.task.cancel":
            if not task_id:
                ok, message = False, "缺少任务编号"
            else:
                msg = self.channel.store.get_message(task_id)
                task = ((msg.meta or {}).get("task") if msg is not None else None)
                if msg is None or not isinstance(task, dict):
                    ok, message = False, "任务不存在"
                elif str(task.get("status") or "") in ("done", "failed", "cancelled", "timeout"):
                    ok, message = False, "任务已结束，无法取消"
                else:
                    await self._update_comms_task(msg.id, {
                        "status": "cancelled", "updated_at": self._comms_now()})
                    run = self.comms_task_runs.pop(msg.id, None)
                    if run is not None and not run.done():
                        run.cancel()
                    await self._cancel_task_letter(msg)
                    ok, message = True, "任务已取消"
        elif typ == "chat.task.retry":
            orig = self.channel.store.get_message(task_id)
            task = ((orig.meta or {}).get("task") if orig is not None else None)
            if orig is None or not isinstance(task, dict):
                ok, message = False, "原任务不存在"
            elif str(orig.recipient) not in self.channel.peers:
                ok, message = False, "外部智能体会话已不存在"
            else:
                new_tid = "t_" + __import__("uuid").uuid4().hex[:12]
                _, err = await self._start_comms_task(
                    target=str(orig.recipient), title=str(task.get("title") or "任务"),
                    text=str(orig.content), deadline="",
                    retry_inputs=list(task.get("files") or []),
                    retry_of=str(task.get("id") or task_id), task_id=new_tid)
                if err:
                    ok, message = False, err
                else:
                    ok, message = True, "已重新发起任务"
        elif typ == "chat.file.open":
            path = str(cmd.get("path") or "").strip()
            store = self._comms_task_store()
            if not path or store is None or not store.owns_path(path):
                ok, message = False, "只能打开 YoAi 任务目录内的文件"
            elif not Path(path).is_file():
                ok, message = False, "文件不存在或已被移动"
            else:
                try:
                    if sys.platform.startswith("win"):
                        os.startfile(path)  # type: ignore[attr-defined]
                    else:
                        import subprocess
                        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", path])
                    message = "已打开文件"
                except Exception as exc:  # noqa: BLE001
                    ok, message = False, f"打开失败：{exc}"
        else:
            ok, message = False, "未知任务操作"
        if (not ok) or message:
            await self.send(chat_ack(command=typ, ok=ok, message=message, target=target))

    async def _expire_comms_tasks(self) -> int:
        """检查并关闭超过截止时间的活动任务；由桥轮询循环周期调用。"""
        expired = 0
        try:
            all_messages = self.channel.store.messages()
        except Exception:  # noqa: BLE001
            return 0
        for msg in all_messages:
            task = (msg.meta or {}).get("task") if isinstance(msg.meta, dict) else None
            if not isinstance(task, dict):
                continue
            if str(task.get("status") or "") not in ("queued", "running", "waiting"):
                continue
            deadline_ts = self._parse_deadline(str(task.get("deadline") or ""))
            if deadline_ts is None or deadline_ts > time.time():
                continue
            await self._update_comms_task(msg.id, {
                "status": "timeout", "error": "超过截止时间",
                "updated_at": self._comms_now()})
            run = self.comms_task_runs.pop(msg.id, None)
            if run is not None and not run.done():
                run.cancel()
            await self._cancel_task_letter(msg)
            expired += 1
        return expired

    async def _cancel_target_comms_tasks(self, target: str) -> None:
        for mid, run in list(self.comms_task_runs.items()):
            msg = self.channel.store.get_message(mid)
            if msg is None or str(msg.recipient) != target:
                continue
            task = (msg.meta or {}).get("task") or {}
            if str(task.get("status") or "") in ("queued", "running", "waiting"):
                await self._update_comms_task(mid, {
                    "status": "cancelled", "error": "会话已删除",
                    "updated_at": self._comms_now()})
                await self._cancel_task_letter(msg)
            if not run.done():
                run.cancel()
            self.comms_task_runs.pop(mid, None)

    async def _push_chat_state(self, opened_target: str = "") -> None:
        state = self._chat_state()
        state["history_target"] = ""
        if opened_target:
            state["opened_target"] = opened_target
        await self.send(state)

    def _find_agent_adapter(self, ref: str) -> tuple[str, Any]:
        """按 id 或当前显示名查找外部智能体，返回 (agent_id, adapter)。"""
        hub = getattr(self, "agent_hub", None)
        if hub is None or not ref:
            return "", None
        adapter = hub.get_adapter(ref)
        if adapter is not None:
            return ref, adapter
        for item in hub.list_agents():
            if item.get("name") == ref:
                found = hub.get_adapter(str(item["id"]))
                if found is not None:
                    return str(item["id"]), found
        return "", None

    def _register_external(self, ref: str) -> str:
        """把外部智能体注册为通讯 peer（幂等），返回 peer_id。ref 可为 id 或显示名。"""
        from yoai.adapters import ExternalPeer
        agent_id, adapter = self._find_agent_adapter(ref)
        if adapter is None:
            return ""
        peer_id = f"{self.EXTERNAL_PEER_PREFIX}{agent_id}"
        existing = self.channel.peers.get(peer_id)
        if existing is None:
            self.channel.register(ExternalPeer(peer_id, adapter))
        else:
            existing.adapter = adapter
        return peer_id

    def _drop_external_peer(self, peer_id: str, *, purge_history: bool) -> None:
        """让某个外部 peer 退出通讯：移出所有群；按需清掉会话与历史。"""
        if purge_history:
            self.channel.delete_conversation(peer_id)
        else:
            self.channel.unregister(peer_id)
        for group in self.channel.groups():
            if peer_id in group.members:
                self.channel.remove_member(group.id, peer_id)

    def _sync_external_peers(self) -> None:
        """智能体配置变化后同步已注册的 peer：重命名/停用生效，被删除或隐藏的退出通讯。"""
        hub = getattr(self, "agent_hub", None)
        if hub is None:
            return
        prefix = self.EXTERNAL_PEER_PREFIX
        for peer_id in [pid for pid in list(self.channel.peers) if pid.startswith(prefix)]:
            agent_id = peer_id[len(prefix):]
            adapter = hub.get_adapter(agent_id)
            peer = self.channel.peers.get(peer_id)
            if peer is None:
                continue
            if adapter is None:
                self._drop_external_peer(peer_id, purge_history=False)
            else:
                peer.adapter = adapter

    # ---- 传信桥：迟到回信轮询（信箱桥投递超时后，对方回的信自动落回会话） ----
    def _ensure_bridge_poller(self) -> None:
        task = getattr(self, "_bridge_poll_task", None)
        if task is not None and not task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._bridge_poll_task = loop.create_task(
            self._bridge_poll_loop(), name="yoai-bridge-poller")

    async def _stop_bridge_poller(self) -> None:
        task = getattr(self, "_bridge_poll_task", None)
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self._bridge_poll_task = None

    async def _bridge_poll_loop(self) -> None:
        while True:
            try:
                await self._flush_bridge_replies()
                await self._expire_comms_tasks()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 轮询异常不能拖垮 runtime
                _log(f"bridge poll error: {exc}")
            await asyncio.sleep(1.5)

    async def _flush_bridge_replies(self) -> int:
        """领取信箱桥里尚未送回会话的回信，写回任务卡/消息并推给前端。返回处理条数。"""
        from yoai.chat import Message
        hub = getattr(self, "agent_hub", None)
        channel = getattr(self, "channel", None)
        if hub is None or channel is None:
            return 0
        try:
            items = await asyncio.to_thread(hub.claim_bridge_replies)
        except Exception as exc:  # noqa: BLE001
            _log(f"bridge claim failed: {exc}")
            return 0
        handled = 0
        for item in items or []:
            agent_id = str(item.get("agent_id") or "")
            text = str(item.get("text") or "")
            if not agent_id or not text:
                continue
            letter_id = str(item.get("letter_id") or "")
            peer_id = f"{self.EXTERNAL_PEER_PREFIX}{agent_id}"
            peer = channel.peers.get(peer_id)
            if peer is None:
                peer_id = self._register_external(agent_id) or peer_id
                peer = channel.peers.get(peer_id)
            if peer is None:
                continue  # 智能体已删除或隐藏：回信无人领取
            name = str(getattr(peer, "name", agent_id))
            store = self._comms_task_store()
            task_msg = channel.store.find_task_by_letter(letter_id)
            task_id = ""
            artifacts: list[dict[str, Any]] = []
            warnings: list[str] = []
            if task_msg is not None:
                task = ((task_msg.meta or {}).get("task") or {})
                task_id = str(task.get("id") or "")
                if store is not None and item.get("files"):
                    artifacts, warnings = await asyncio.to_thread(
                        store.save_artifacts, task_id, item.get("files"))
                if task_id and str(task.get("status") or "") not in ("cancelled", "timeout"):
                    await self._update_comms_task(task_msg.id, {
                        "status": "done", "letter_id": letter_id,
                        "result": text[:2000], "artifacts": artifacts,
                        "warnings": warnings, "error": "",
                        "updated_at": self._comms_now()})
            elif store is not None and item.get("files"):
                artifacts, warnings = await asyncio.to_thread(
                    store.save_artifacts, f"mail_{letter_id}", item.get("files"))
            meta: dict[str, Any] = {
                "in_reply_to": letter_id, "peer_name": name, "bridge": True,
            }
            if task_id:
                meta["task_id"] = task_id
                if task_msg is not None and str(
                        ((task_msg.meta or {}).get("task") or {}).get("status") or "") in ("cancelled", "timeout"):
                    meta["late_for_terminal"] = True
            if artifacts:
                meta["files"] = artifacts
            msg = Message.create(peer_id, "user", text, kind="reply", meta=meta)
            try:
                channel._emit(msg)  # noqa: SLF001 - 与 channel 内部落盘/回调同一路径
            except Exception as exc:  # noqa: BLE001
                _log(f"bridge emit failed: {exc}")
                continue
            await self.send(chat_msg(
                target=peer_id, sender=peer_id, name=name, content=text, own=False,
                at=msg.timestamp, id=msg.id, kind="reply", files=artifacts or None,
            ))
            handled += 1
        return handled

    async def _chat_send(self, target: str, text: str) -> None:
        """群/单聊投递：复用 channel.send，回复逐条推给前端。"""
        from yoai.chat import Message
        try:
            message = Message.create("user", target, text)
            produced = await self.channel.send(message)
            for m in produced or []:
                if m.sender == "user":
                    continue
                await self.send(chat_msg(
                    target=target, sender=str(m.sender),
                    name=str(m.meta.get("peer_name", m.sender)),
                    content=str(m.content), own=False, at=str(getattr(m, "timestamp", "")),
                    id=str(getattr(m, "id", "")), kind=str(getattr(m, "kind", "reply") or "reply"),
                ))
        except Exception as exc:  # noqa: BLE001
            await self.send(chat_msg(
                target=target, sender="system", name="系统",
                content=f"发送失败：{type(exc).__name__}: {exc}", own=False,
            ))
        finally:
            self.chat_tasks.pop(target, None)

    # ---- 星图 ----
    def _archive_state(self) -> dict[str, Any]:
        from yoai.evolution import EvolutionArchive

        archive = EvolutionArchive(
            _data_dir() / "evolution" / "evolution.json")
        nodes: list[dict[str, Any]] = []
        by_id: dict[str, Any] = {}
        for node in archive.list_nodes():
            by_id[node.id] = node
        for node in archive.list_nodes():
            depth, cur, seen = 0, node, set()
            while cur.parent_id and cur.id not in seen:
                seen.add(cur.id)
                parent = by_id.get(cur.parent_id)
                if parent is None:
                    break
                depth += 1
                cur = parent
            nodes.append({
                "id": node.id, "name": node.name,
                "lifecycle": str(node.lifecycle),
                "version": int(getattr(node, "version", 1)),
                "parent_id": node.parent_id or "",
                "depth": depth,
                "traits": {key: getattr(node.spec, key, None) for key in
                           ("method", "tool_preference", "verify", "memory_policy", "budget")},
                "capability_tags": list(getattr(node.spec, "capability_tags", []) or []),
                "tools": list(getattr(node.spec, "tools", []) or []),
                "strategy_bias": str(getattr(node.spec, "strategy_bias", "") or ""),
                "model_tier": str(getattr(node.spec, "model_tier", "") or ""),
                "diff": str(getattr(node, "diff", "") or ""),
                "evidence_count": len(getattr(node, "evidence", []) or []),
                "evidence": [e.to_dict() if hasattr(e, "to_dict") else dict(e)
                             for e in (getattr(node, "evidence", []) or [])],
                "reports": (self.evolution_reports.list(node.id)
                            if self.evolution_reports is not None else []),
                "created_at": str(getattr(node, "created_at", "")),
                "prompt_suffix": str(getattr(node.spec, "prompt_suffix", "") or ""),
            })
        return archive_state(nodes=nodes)

    def _trial_for_task(self, task: str):
        if self.trial_store is None:
            return None
        from yoai.evolution.fingerprint import fingerprint
        tags = fingerprint(task).tags
        for record in self.trial_store.list(status="running"):
            if record.scope.startswith("tag:") and record.primary_tag in tags:
                return record
        return None

    def _schedule_evidence_classify(self, evidence) -> None:
        """落盘后异步补标签：空标签证据问一次主模型，成功才写回 store。

        开关 YOAI_EVIDENCE_CLASSIFY=0；只判 should_classify 的证据（进化样本 +
        空标签），验证集与已有标签不花钱。任务登记进 self.tasks 保活并防泄漏；
        任何失败只记日志，证据原样保留（与旁路捕获的既有语义一致）。"""
        try:
            if os.environ.get("YOAI_EVIDENCE_CLASSIFY", "1").strip().lower() in ("0", "off", "false", "no"):
                return
            from yoai.evidence.classify import should_classify
            if not should_classify(evidence):
                return
            model = getattr(getattr(self, "agent", None), "model", None)
            if model is None or self.evidence_store is None:
                return
            store = self.evidence_store
            ev_id, task_text = evidence.id, evidence.task

            async def job() -> None:
                try:
                    from yoai.evidence.classify import classify_tags
                    tags = await classify_tags(model, task_text)
                    if tags:
                        store.update_tags(ev_id, tags)
                except Exception as exc:  # noqa: BLE001
                    _log(f"evidence classify failed for {ev_id}: {exc}")

            key = f"{ev_id}:classify"
            task = asyncio.create_task(job())
            self.tasks[key] = task
            task.add_done_callback(lambda _t: self.tasks.pop(key, None))
        except Exception as exc:  # noqa: BLE001
            _log(f"evidence classify schedule failed: {exc}")

    async def _run_shadow_parent(self, task: str, trial) -> None:
        """R3.3：同题后台跑 parent，只落 trial 证据，不推 UI、不污染记忆。"""
        if self.evidence_store is None:
            return
        from yai_core.memory import InMemoryStore
        from yoai.agent import YoAiAgent
        from yoai.evidence import ExecutionEvidenceCollector, SAMPLE_TRIAL
        from yoai.evolution import EvolutionArchive, ForcedExpertRouter
        from yoai.evolution.fingerprint import fingerprint as evo_fingerprint
        from yoai.models import ExpertModelProvider

        try:
            archive = EvolutionArchive(_data_dir() / "evolution" / "evolution.json")
            parent = archive.get(trial.parent_id)
            if parent is None:
                return
            base = getattr(self.agent.model, "base", None) or self.agent.model
            forced_router = ForcedExpertRouter(archive, parent.id)
            shadow_provider = ExpertModelProvider(base, forced_router, archive)
            shadow_agent = YoAiAgent(
                model=shadow_provider, data_dir=_data_dir() / "shadow",
                memory=InMemoryStore(), temporal_memory=False,
                builtin_tools=False, outcome_verifier=None,
            )
            collector = ExecutionEvidenceCollector()
            async for event in shadow_agent.astream(task):
                collector.observe(event)
            fp = evo_fingerprint(task)
            evidence = collector.finish(
                session_id=f"shadow-{trial.id}", task=task,
                task_fingerprint=fp.key, fingerprint_tags=fp.tags,
                sample_class=SAMPLE_TRIAL, expert_id=parent.id,
                parent_id=parent.parent_id or "", trial_id=trial.id,
                trial_role="parent",
                blocked_tools=_gate_blocked_tools(shadow_agent),
            )
            self.evidence_store.add(evidence)
        except Exception as exc:  # noqa: BLE001
            _log(f"parent shadow failed: {exc}")

    def _trial_controller(self):
        from yoai.evolution import EvolutionArchive, TrialController
        if (self.evidence_store is None or self.feedback_store is None
                or self.evolution_reports is None or self.trial_store is None):
            raise RuntimeError("RSI 试用存储尚未初始化")
        archive = EvolutionArchive(_data_dir() / "evolution" / "evolution.json")
        return TrialController(archive, self.evidence_store, self.feedback_store,
                               self.evolution_reports, self.trial_store)

    async def _push_usage_state(self) -> None:
        """运行观察与成本中心：从本地 usage/audit 日志即时聚合。"""
        from yoai.usage_stats import build_usage_report
        report = build_usage_report(_data_dir())
        await self.send(usage_state(report=report))

    async def _push_boundary_state(self) -> None:
        """RSI R1：把能力边界统计推给看板（只统计，不触发进化）。"""
        from yoai.evidence import build_boundary_report
        if self.evidence_store is None or self.feedback_store is None:
            report = {"window_days": 30, "total": 0, "success": 0,
                      "success_rate": 0.0, "rework": 0, "rework_rate": 0.0, "rows": []}
        else:
            report = build_boundary_report(
                self.evidence_store, self.feedback_store).to_dict()
            # RSI R6.1：节点能力画像（只读统计，不改路由）；失败不影响看板
            try:
                from yoai.evolution import EvolutionArchive, build_capability_profiles
                archive = EvolutionArchive(_data_dir() / "evolution" / "evolution.json")
                report["profiles"] = [p.to_dict() for p in build_capability_profiles(
                    archive, self.evidence_store, self.feedback_store)]
            except Exception as exc:  # noqa: BLE001
                _log(f"capability profile failed: {exc}")
        await self.send(boundary_state(report=report))

    # ---- 斜杠指令 ----
    async def _run_slash_command(self, task_id: str, run_id: str,
                                 parsed: tuple[str, str], raw: str) -> None:
        """执行 /help /compact /clear /new /model /permission /status /memory。

        指令不进入对话历史、不触发模型调用（/compact 的摘要模型除外），
        结果以普通 final 文本回复，随后刷新快照。"""
        from yoai.commands import COMMANDS, help_text

        name, arg = parsed
        self._active_task_id, self._active_run_id = task_id, run_id
        self.seq.reset_run(task_id, run_id)
        await self.send(status(task_id, run_id, self.seq.for_run(task_id, run_id), "running"))
        known = {c["name"] for c in COMMANDS}
        reply = ""
        push_snapshot = False
        push_permission = False
        try:
            if name not in known:
                reply = f"未知指令 /{name}。\n\n{help_text()}"
            elif name == "help":
                reply = help_text()
            elif name == "compact":
                result = await self.agent.compact_now(arg) if hasattr(self.agent, "compact_now") else {
                    "ok": False, "error": "当前版本不支持手工压缩"}
                if result.get("ok"):
                    preview = str(result.get("summary", ""))[:400]
                    reply = (
                        f"已压缩上下文：{result.get('compacted_messages', 0)} 条消息 / "
                        f"{result.get('compacted_chars', 0)} 字 → 摘要 {result.get('summary_chars', 0)} 字，"
                        f"当前上下文 {result.get('context_chars_after', 0)} 字。\n\n摘要预览：\n{preview}"
                    )
                    push_snapshot = True
                else:
                    reply = str(result.get("error") or "压缩失败")
            elif name == "clear":
                memory = getattr(getattr(self.agent, "core", None), "memory", None)
                if self.actions is None or memory is None:
                    reply = "消息动作尚未初始化，无法清空"
                else:
                    full = (memory.history_full() if hasattr(memory, "history_full")
                            else list(memory.history()))
                    self.actions.add_clear(self._session_id(), len(full))
                    reply = f"已清空当前会话上下文（{len(full)} 条原始历史上隐藏，仍可审计）。"
                    push_snapshot = True
            elif name == "new":
                self.sessions.create(arg or "新会话")
                self.agent = self.sessions.current_agent()
                self._sync_permission_for_session(self.agent)
                reply = f"已新建会话「{self.sessions.current.name}」。"
                push_snapshot = True
            elif name == "model":
                if not arg:
                    lines = [f"当前模型：{self.model_id}（{self._model_name()}）", "可用模型："]
                    for key, label in self.model_options.items():
                        lines.append(f"  {key}  —  {label}")
                    lines.append("切换：/model <模型 ID>")
                    reply = "\n".join(lines)
                elif arg not in self.model_options:
                    reply = f"未找到模型 {arg}。可用：{', '.join(self.model_options)}"
                elif arg == self.model_id:
                    reply = f"当前已是 {arg}。"
                else:
                    await self._select_model(arg)
                    reply = f"已切换模型到 {arg}（{self._model_name()}）。"
                    push_snapshot = True
            elif name == "permission":
                from yoai.bootstrap import PERMISSION_LEVELS, apply_permission_level, permission_level_of
                from yoai.user_config import UserConfig
                policy = getattr(getattr(self.agent, "core", None), "policy", None)
                cur = permission_level_of(policy) if policy is not None else "smart"
                if not arg:
                    reply = ("当前权限档位：" + cur + "\n"
                             "可切换：readonly（只读）/ smart（智能）/ manual（手批）/ full（完全访问）\n"
                             "用法：/permission <档位>")
                elif self.scheduler is not None and self.scheduler.is_session(self._session_id()):
                    reply = "定时任务会话的权限固定为无人值守白名单，不能修改。"
                elif getattr(self, "business", None) is not None and getattr(self, "business", None).is_session(self._session_id()):
                    reply = "业务任务会话的权限按步骤固定为无人值守白名单，不能修改。"
                elif arg not in PERMISSION_LEVELS:
                    reply = f"未知权限档位 {arg}。可选：readonly / smart / manual / full"
                elif policy is not None:
                    import copy as _copy
                    policy = _copy.copy(policy)
                    self.agent.core.policy = policy
                    executor = getattr(self.agent.core, "executor", None)
                    if executor is not None:
                        executor.policy = policy
                    err = apply_permission_level(policy, arg)
                    if err:
                        reply = f"切换失败：{err}"
                    else:
                        UserConfig(_data_dir()).set_permission(self._session_id(), arg)
                        reply = f"已切换权限档位到 {arg}。"
                        push_permission = True
                else:
                    reply = "当前 agent 没有可调整的策略对象"
            elif name in ("plan", "goal", "mode"):
                from yoai.agent_modes import AGENT_MODES, MODE_INFO
                cur = self._current_agent_mode()
                target = ""
                if name in ("plan", "goal"):
                    off = arg.strip().lower() in ("off", "normal", "close", "exit", "退出", "关闭")
                    target = "normal" if off else name
                else:
                    if not arg:
                        lines = [f"当前工作模式：{cur}（{MODE_INFO[cur]['label']}）", "可用模式："]
                        for m in AGENT_MODES:
                            lines.append(f"  {m}  —  {MODE_INFO[m]['desc']}")
                        reply = "\n".join(lines)
                    elif arg.strip().lower() not in AGENT_MODES:
                        reply = f"未知模式 {arg}。可选：normal / plan / goal"
                    else:
                        target = arg.strip().lower()
                if target:
                    if self._set_agent_mode(target):
                        info = MODE_INFO[target]
                        reply = f"已切换到 {info['label']} 模式（{target}）。{info['desc']}。"
                        if target == "plan":
                            reply += "\nPlan 模式下权限已临时锁定为只读，输入任务开始调研规划；/plan off 退出。"
                        elif target == "goal":
                            reply += "\nGoal 模式下会持续推进目标并自动提高迭代上限；/goal off 退出。"
                        push_snapshot = True
                        push_permission = True
                    else:
                        reply = "切换模式失败：当前没有活动会话"
            elif name == "status":
                from yoai.bootstrap import permission_level_of
                memory = getattr(getattr(self.agent, "core", None), "memory", None)
                stats = (memory.context_stats() if hasattr(memory, "context_stats")
                         else {"messages": len(memory.history()) if memory is not None else 0,
                               "chars": 0, "summaries": 0})
                cur = self.sessions.current if self.sessions is not None else None
                policy = getattr(getattr(self.agent, "core", None), "policy", None)
                level = permission_level_of(policy) if policy is not None else "smart"
                max_chars = int(getattr(self.agent, "_context_max_chars", 0) or 0)
                max_tokens = int(getattr(self.agent, "_context_max_tokens", 0) or 0)
                compact_on = getattr(self.agent, "_compaction_policy", None) is not None
                window = int(getattr(self.agent, "_context_window_tokens", 0) or 0)
                budget_src = str(getattr(self.agent, "_context_budget_source", "") or "default")
                keep_recent = int(getattr(policy, "keep_recent_rounds", 3) or 3)
                from yoai.agent_modes import MODE_INFO
                cur_mode = self._current_agent_mode()
                lines = [
                    f"会话：{getattr(cur, 'name', '') or '（无）'}  [{self._session_id()}]",
                    f"模型：{self.model_id}（{self._model_name()}）· 窗口 {window or '未知'} tokens",
                    f"工作模式：{cur_mode}（{MODE_INFO[cur_mode]['label']}）",
                    f"权限：{level}",
                    f"上下文：{stats.get('messages', 0)} 条消息 / 约 {stats.get('chars', 0)} 字，"
                    f"已含摘要 {stats.get('summaries', 0)} 份",
                    f"自动压缩：{'开' if compact_on else '关'}（预算 {max_tokens or max_chars} "
                    f"{'tokens' if max_tokens else '字符'}，来源 {budget_src}，超过 85% 触发，保留最近 {keep_recent} 轮）",
                ]
                reply = "\n".join(lines)
            elif name == "memory":
                facts: dict[str, str] = {}
                goals: list[dict[str, Any]] = []
                try:
                    facts = {str(k): str(v) for k, v in self.agent.context.list_all().items()}
                except Exception:  # noqa: BLE001
                    pass
                try:
                    goals = [dict(g) for g in self.agent.goals.list_goals()]
                except Exception:  # noqa: BLE001
                    pass
                lines = ["已记住的事实："]
                if facts:
                    for k, v in list(facts.items())[:20]:
                        lines.append(f"  {k}：{v[:120]}")
                else:
                    lines.append("  （暂无）")
                lines.append("长期目标：")
                if goals:
                    for g in goals[:20]:
                        lines.append(f"  [{g.get('status', '')}] {g.get('title', '')}")
                else:
                    lines.append("  （暂无）")
                reply = "\n".join(lines)
        except Exception as exc:  # noqa: BLE001
            reply = f"指令执行失败：{type(exc).__name__}: {exc}"
        await self.send(final(task_id, run_id, self.seq.for_run(task_id, run_id), reply))
        await self.send(status(task_id, run_id, self.seq.for_run(task_id, run_id), "done"))
        if push_snapshot:
            await self._push_snapshot()
        if push_permission:
            await self._push_permission_state()

    # ---- 任务执行 ----
    _MAX_TASK_QUEUE = 20

    def _persist_task_queue(self) -> None:
        """把当前排队中的消息写盘（失败只记日志，不影响对话）。"""
        store = getattr(self, "_queue_store", None)
        if store is None:
            return
        try:
            store.save([
                {"task_id": tid, "run_id": rid, "input": inp, "session_id": sid}
                for tid, rid, inp, sid in self.task_queue
            ])
        except Exception as exc:  # noqa: BLE001
            _log(f"task queue persist failed: {exc}")

    def _queue_session_id(self) -> str:
        try:
            return self._session_id()
        except Exception:  # noqa: BLE001
            return ""

    async def _switch_for_queued(self, session_id: str) -> None:
        """排队任务属于发它时的会话：出队时若已切到别的会话，先切回原会话再执行。"""
        if not session_id or self.sessions is None:
            return
        current = getattr(self.sessions, "current", None)
        if current is not None and str(getattr(current, "id", "")) == session_id:
            return
        if self.sessions.get(session_id) is None:
            return
        try:
            self.sessions.switch(session_id)
            self.agent = self.sessions.current_agent()
            self._sync_permission_for_session(self.agent)
            await self._push_snapshot()
            await self._push_permission_state()
        except Exception as exc:  # noqa: BLE001
            _log(f"queued session switch failed: {exc}")

    async def _restore_task_queue(self) -> None:
        """启动时恢复上次退出/崩溃前还没跑到的排队消息，并继续串行消费。"""
        store = getattr(self, "_queue_store", None)
        if store is None or self.task_queue:
            return
        try:
            rows = store.load()
        except Exception as exc:  # noqa: BLE001
            _log(f"task queue restore failed: {exc}")
            return
        restored: list[tuple[str, str, str, str]] = []
        for row in rows:
            session_id = str(row.get("session_id") or "")
            if session_id and self.sessions is not None and self.sessions.get(session_id) is None:
                continue  # 原会话已删除：丢弃
            restored.append((str(row["task_id"]), str(row["run_id"]),
                             str(row["input"]), session_id))
        if not restored:
            store.clear()
            return
        self.task_queue.extend(restored)
        self._persist_task_queue()
        for task_id, run_id, _text, _sid in restored:
            await self.send(status(task_id, run_id, 0, "queued"))
        if self._active_chat_run is None and not self._queue_pumping:
            asyncio.create_task(self._pump_task_queue())

    async def start_task(self, task_id: str, run_id: str, user_input: str) -> None:
        """入口：空闲就直接跑，否则排进对话队列，等当前轮结束后自动出队。"""
        if self._active_chat_run is not None or self._queue_pumping or self.task_queue:
            if len(self.task_queue) >= self._MAX_TASK_QUEUE:
                msg = (f"排队已满（最多 {self._MAX_TASK_QUEUE} 条），"
                       "请等前面的任务跑完或先取消几条再发")
                await self.send(error("runtime", msg, task_id=task_id, run_id=run_id))
                await self.send(status(task_id, run_id, -1, "failed", msg))
                return
            self.task_queue.append((task_id, run_id, user_input, self._queue_session_id()))
            self._persist_task_queue()
            await self.send(status(task_id, run_id, 0, "queued"))
            if self._active_chat_run is None and not self._queue_pumping:
                asyncio.create_task(self._pump_task_queue())
            return
        await self._start_task_now(task_id, run_id, user_input)
        if self._active_chat_run is None and self.task_queue and not self._queue_pumping:
            asyncio.create_task(self._pump_task_queue())

    async def _pump_task_queue(self) -> None:
        """串行消费对话队列：前一轮完全结束后才启动下一轮。"""
        if self._queue_pumping or self._active_chat_run is not None:
            return
        self._queue_pumping = True
        try:
            while self._active_chat_run is None and self.task_queue:
                task_id, run_id, user_input, session_id = self.task_queue.popleft()
                self._persist_task_queue()
                await self._switch_for_queued(session_id)
                await self._start_task_now(task_id, run_id, user_input)
        finally:
            self._queue_pumping = False

    async def _start_task_now(self, task_id: str, run_id: str, user_input: str) -> None:
        try:
            self._ensure_agent()
        except Exception as exc:  # noqa: BLE001
            await self.send(error("startup", f"{type(exc).__name__}: {exc}",
                                  task_id=task_id, run_id=run_id))
            await self.send(status(task_id, run_id, -1, "failed", str(exc)))
            return

        # 桌面任务完成/失败的推送通知需要知道这轮的任务内容
        ch_host = getattr(self, "channel_host", None)
        if ch_host is not None:
            try:
                ch_host.note_run_input(run_id, user_input)
            except Exception as exc:  # noqa: BLE001
                _log(f"channel note input failed: {exc}")

        if (self.scheduler is not None and self.scheduler.is_session(self._session_id())
                and self.scheduler.busy()):
            msg = "定时任务正在这个会话里运行，请稍后再发，或换到其他会话"
            await self.send(error("runtime", msg, task_id=task_id, run_id=run_id))
            await self.send(status(task_id, run_id, -1, "failed", msg))
            return
        if (getattr(self, "business", None) is not None and getattr(self, "business", None).is_session(self._session_id())
                and getattr(self, "business", None).busy()):
            msg = "业务任务正在这个会话里运行，请等待完成，或到其他会话继续对话"
            await self.send(error("runtime", msg, task_id=task_id, run_id=run_id))
            await self.send(status(task_id, run_id, -1, "failed", msg))
            return

        if self.inflight is not None:
            try:
                current = self.sessions.current if self.sessions is not None else None
                self.inflight.start(run_id, task_id=task_id, session_id=self._session_id(),
                                    session_name=getattr(current, "name", ""), user_input=user_input)
            except Exception as exc:  # noqa: BLE001
                _log(f"inflight start failed: {exc}")

        # 斜杠指令：不进对话历史、不调主模型，直接执行并返回文本
        from yoai.commands import parse_command
        parsed = parse_command(user_input)
        if parsed is not None:
            if self.inflight is not None:
                self.inflight.finish(run_id)
            await self._run_slash_command(task_id, run_id, parsed, user_input)
            return

        self._active_task_id, self._active_run_id = task_id, run_id
        self.seq.reset_run(task_id, run_id)
        self.stream_text[run_id] = ""
        await self.send(status(task_id, run_id, self.seq.for_run(task_id, run_id),
                               "running"))

        async def _run() -> None:
            run_started = time.monotonic()
            task_timeout = _task_timeout_s()
            deadline = (run_started + task_timeout) if task_timeout > 0 else 0.0
            keep_inflight = False   # 被关应用 / 进程退出打断时保留记录，下次启动提示
            run_status = "failed"
            run_final_text = ""
            run_model_calls = 0
            run_session_id = self._session_id()
            run_session_name = ""
            try:
                if self.sessions is not None and self.sessions.current is not None:
                    run_session_name = str(getattr(self.sessions.current, "name", "") or "")
            except Exception:  # noqa: BLE001
                run_session_name = ""
            tool_timing: dict[str, Any] = {"starts": {}, "duration_ms": 0, "failures": 0}
            usage_start = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
            usage_provider: Any = None
            self._run_tools = getattr(self, "_run_tools", {})
            self._run_tools.setdefault(run_id, [])

            def _save_checkpoint(reason: str, err: str) -> None:
                if getattr(self, "checkpoints", None) is None:
                    return
                try:
                    current = self.sessions.current if self.sessions is not None else None
                    self.checkpoints.save(
                        run_id=run_id, task_id=task_id,
                        session_id=self._session_id(),
                        session_name=getattr(current, "name", ""),
                        input=user_input, reason=reason, error=err,
                        tools=self._run_tools.get(run_id, []),
                        partial_text=self.stream_text.get(run_id, ""),
                    )
                except Exception as exc:  # noqa: BLE001
                    _log(f"checkpoint save failed: {exc}")
            # 让文件操作记录带上本轮 run_id（产物/改动卡片按轮次分组）
            ctx = getattr(self.agent, "change_context", None)
            if isinstance(ctx, dict):
                ctx["run_id"] = run_id
            evidence_meta: dict[str, Any] = {}
            try:
                from yoai.evidence import ExecutionEvidenceCollector
                collector = (ExecutionEvidenceCollector()
                             if self.evidence_store is not None else None)
            except Exception:  # noqa: BLE001
                collector = None
            try:
                # 证据元数据（旧端主窗口 evidence_meta 语义）
                try:
                    from yoai.evolution.fingerprint import fingerprint
                    fp = fingerprint(user_input)
                    evidence_meta = {
                        "session_id": self.sessions.current.id if self.sessions.current else "",
                        "task_fingerprint": fp.key,
                        "fingerprint_tags": fp.tags,
                        "sample_class": "evolution",
                        "expert_id": None,
                        "parent_id": None,
                        "model_provider": getattr(self.agent, "model", None),
                    }
                except Exception:  # noqa: BLE001
                    evidence_meta = {}

                trial_for_task = self._trial_for_task(user_input)
                if trial_for_task and evidence_meta:
                    evidence_meta.update({
                        "sample_class": "trial",
                        "expert_id": trial_for_task.node_id,
                        "parent_id": trial_for_task.parent_id,
                        "trial_id": trial_for_task.id,
                        "trial_role": "child",
                    })

                # 本轮用的 agent：门控记录挂在它身上，收尾时要取出来
                agent = self.agent
                # 工作模式（Plan/Goal）落策略与迭代上限；模式提示只加给模型输入
                try:
                    self._apply_agent_mode(agent)
                except Exception as exc:  # noqa: BLE001
                    _log(f"apply agent mode failed: {exc}")
                run_input = self._mode_prompt_input(agent, user_input)
                usage_provider = getattr(agent, "model", None)
                usage_start = _usage_snapshot(usage_provider)

                kb_before: set[str] | None = None

                async def _consume_impl(text_in: str) -> tuple[int, str, dict[str, Any], int]:
                    """跑一轮对话，返回 (工具收据数, 最终文本, DONE 事件数据, DONE 的 seq)。"""
                    from yoai.security import audit_security
                    receipts = 0
                    text_out = ""
                    done_data: dict[str, Any] = {}
                    done_seq = self.seq.for_run(task_id, run_id)
                    nonlocal kb_before
                    async for ev in agent.astream(text_in):
                        name = getattr(ev.type, "value", str(ev.type))
                        data = dict(getattr(ev, "data", {}) or {})
                        seq = self.seq.for_run(task_id, run_id)
                        if name == "tool_call":
                            tool_name = str(data.get("tool") or data.get("name")
                                            or data.get("tool_name") or "")
                            if tool_name == "kb_remember" and kb_before is None:
                                try:
                                    kb_before = {e["id"] for e in self.knowledge.list_entries()}
                                except Exception:
                                    _log("knowledge baseline unavailable")
                            if tool_name:
                                self._run_tools.setdefault(run_id, []).append(tool_name)
                                tool_timing["starts"].setdefault(tool_name, []).append(time.monotonic())
                            audit_security(_data_dir(), "tool_call",
                                           task_id=task_id, run_id=run_id,
                                           tool=tool_name,
                                           args=data.get("arguments") or data.get("args") or {})
                        if name == "tool_result":
                            receipts += 1
                            result_tool = str(data.get("tool") or data.get("name") or "")
                            result_status = str(data.get("status") or "").strip().lower()
                            raw_ok = data.get("ok")
                            if not result_status and raw_ok is True:
                                result_status = "ok"
                            elif not result_status and raw_ok is False:
                                result_status = "error"
                            starts = tool_timing["starts"].get(result_tool)
                            if starts:
                                started_at = starts.pop(0)
                                tool_timing["duration_ms"] += max(
                                    0, int((time.monotonic() - started_at) * 1000))
                            if result_status not in {"", "ok", "success", "done", "completed",
                                                     "succeeded", "cached"}:
                                tool_timing["failures"] += 1
                            audit_security(_data_dir(), "tool_result",
                                           task_id=task_id, run_id=run_id,
                                           tool=result_tool,
                                           status=result_status)
                        if collector is not None:
                            collector.observe(ev)
                        if name == "delta":
                            self.stream_text[run_id] = (
                                self.stream_text.get(run_id, "") + str(data.get("text", "")))
                        if name == "thinking":
                            self.think_buffer[run_id] = (
                                self.think_buffer.get(run_id, "") + str(data.get("text", "")))
                        if name == "done":
                            done_data = data
                            done_seq = seq
                            text_out = str(data.get("final_text", ""))
                        else:
                            await self.send(event(task_id, run_id, seq, name, data))
                    if done_data and not text_out.strip():
                        # final 空但流式有内容（异常收尾/网关差异）→ 流式兜底
                        text_out = self.stream_text.get(run_id, "")
                    return receipts, text_out, done_data, done_seq

                async def _consume(text_in: str) -> tuple[int, str, dict[str, Any], int]:
                    coro = _consume_impl(text_in)
                    if deadline <= 0:
                        return await coro
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        coro.close()
                        raise asyncio.TimeoutError()
                    return await asyncio.wait_for(coro, timeout=remaining)

                receipts, text, done_data, done_seq = await _consume(run_input)
                try:
                    run_model_calls = max(0, int(done_data.get("model_calls", 0) or 0))
                except (TypeError, ValueError):
                    run_model_calls = 0

                # 护栏（2026-12-09）：模型宣称"已完成"但本轮**没有任何工具收据** →
                # 实际根本没做。真实案例：说"已把目标状态改成进行中"，状态其实没变，
                # 下一轮它自查才发现。追问一次，让它真去调工具；做不到就如实说。
                # Plan 模式本来就只读调研，不触发"没工具收据"追问。
                if _claim_guard_enabled() and self._current_agent_mode() != "plan":
                    from yoai.verification.unverified_claim import CLAIM_NUDGE, should_reask
                    if should_reask(user_input, text, receipts):
                        _log("claim guard: 宣称完成但无工具收据，追问一次")
                        self.stream_text[run_id] = ""   # 第二轮的流式文本另记
                        r2, t2, d2, s2 = await _consume(CLAIM_NUDGE)
                        if t2:
                            text, done_data, done_seq = t2, (d2 or done_data), s2
                            try:
                                run_model_calls = max(
                                    0, int((d2 or {}).get("model_calls", 0) or 0))
                            except (TypeError, ValueError):
                                pass

                if done_data:
                    # thinking 与用时落盘（历史消息回放也能看到思考与用时）
                    think = self.think_buffer.get(run_id, "")
                    duration_ms = max(0, int((time.monotonic() - run_started) * 1000))
                    if self.thinking_store is not None:
                        try:
                            sid = (self.sessions.current.id
                                   if self.sessions and self.sessions.current else "")
                            self.thinking_store.append(
                                session_id=sid, run_id=run_id,
                                text=think, user_input=user_input,
                                duration_ms=duration_ms)
                        except Exception as exc:  # noqa: BLE001
                            _log(f"thinking persist failed: {exc}")
                    try:
                        from yoai.bootstrap import clean_final_text
                        text = clean_final_text(text)
                    except Exception:  # noqa: BLE001
                        pass
                    # 本轮的文件操作 → file.changed，前端实时出产物/改动卡片
                    if self.file_changes is not None:
                        try:
                            mine = [r for r in self.file_changes.load(
                                session_id=self._session_id())
                                if r.get("run_id") == run_id]
                            for rec in mine:
                                await self.send(file_changed(
                                    task_id, run_id, self.seq.for_run(task_id, run_id),
                                    record=self.file_changes._public(rec)))
                        except Exception as exc:  # noqa: BLE001
                            _log(f"file.changed push failed: {exc}")
                    await self.send(final(task_id, run_id, done_seq, text))
                    run_final_text = text
                    run_status = "done"
                    await self.send(status(task_id, run_id,
                                           self.seq.for_run(task_id, run_id),
                                           "done"))
                    await self._capture_knowledge_after_run(
                        user_input, text, run_session_id, run_id, kb_before)
                    await self._push_snapshot()   # 刷新侧栏（记忆/事实/目标）
                    if self.checkpoints is not None:
                        self.checkpoints.remove(run_id)
            except asyncio.CancelledError:
                keep_inflight = run_id not in self._user_cancelled
                self._user_cancelled.discard(run_id)
                run_status = "cancelled"
                await self.send(status(task_id, run_id,
                                       self.seq.for_run(task_id, run_id),
                                       "cancelled"))
                return
            except asyncio.TimeoutError:
                run_status = "timeout"
                msg = (f"任务超过 {task_timeout:g} 秒仍未完成，已中止并保存断点；"
                       "可以点「继续执行」从当前进度接着跑。")
                _save_checkpoint("timeout", msg)
                await self._push_checkpoints()
                await self.send(error("runtime", msg, task_id=task_id, run_id=run_id))
                await self.send(status(task_id, run_id,
                                       self.seq.for_run(task_id, run_id),
                                       "failed", msg))
                return
            except Exception as exc:  # noqa: BLE001
                run_status = "failed"
                err_text = f"{type(exc).__name__}: {exc}"
                _save_checkpoint("failed", err_text)
                await self._push_checkpoints()
                await self.send(error("runtime", err_text,
                                      task_id=task_id, run_id=run_id))
                await self.send(status(task_id, run_id,
                                       self.seq.for_run(task_id, run_id),
                                       "failed", err_text))
                return
            finally:
                run_tool_count = len(self._run_tools.get(run_id, []))
                self.stream_text.pop(run_id, None)
                self.think_buffer.pop(run_id, None)
                self._run_tools.pop(run_id, None)
                try:
                    usage_end = _usage_snapshot(usage_provider)
                    _append_run_usage({
                        "run_id": run_id, "task_id": task_id,
                        "session_id": run_session_id,
                        "session_name": run_session_name,
                        "model_id": self.model_id,
                        "status": run_status,
                        "duration_ms": max(0, int((time.monotonic() - run_started) * 1000)),
                        "prompt_tokens": usage_end["prompt_tokens"] - usage_start["prompt_tokens"],
                        "completion_tokens": usage_end["completion_tokens"] - usage_start["completion_tokens"],
                        "total_tokens": usage_end["total_tokens"] - usage_start["total_tokens"],
                        "model_calls": run_model_calls,
                        "tool_calls": run_tool_count,
                        "tool_duration_ms": tool_timing["duration_ms"],
                        "tool_failures": tool_timing["failures"],
                        "final_chars": len(run_final_text),
                        "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
                    })
                except Exception:  # noqa: BLE001
                    pass
                if self.inflight is not None and not keep_inflight:
                    try:
                        self.inflight.finish(run_id)
                    except Exception as exc:  # noqa: BLE001
                        _log(f"inflight finish failed: {exc}")
            # 证据落盘（旁路，失败不影响任务结果；旧端 worker.py 语义）
            if collector is not None and self.evidence_store is not None:
                try:
                    from yoai.evidence import AttributionEngine
                    meta = evidence_meta
                    provider = meta.get("model_provider")
                    usage_override = (getattr(provider, "total_usage", None)
                                      if provider else None)
                    expert_id = meta.get("expert_id")
                    parent_id = meta.get("parent_id")
                    decision = None
                    if provider is not None and hasattr(provider, "last_decision"):
                        decision = getattr(provider, "last_decision", None)
                        expert_id = getattr(provider, "last_expert_id", None) or expert_id
                        get_parent = getattr(provider, "last_parent_id", None)
                        parent_id = get_parent if get_parent is not None else parent_id
                    # 接话短句（"？""再试一次"）继承同会话上一条证据的标签（evidence/tags.py）
                    from yoai.evidence.tags import previous_session_tags
                    prev_tags = previous_session_tags(
                        self.evidence_store.query(), meta.get("session_id", ""))
                    evidence = collector.finish(
                        session_id=meta.get("session_id", ""),
                        task=user_input,
                        task_fingerprint=meta.get("task_fingerprint", ""),
                        fingerprint_tags=tuple(meta.get("fingerprint_tags", ())),
                        sample_class=meta.get("sample_class", "evolution"),
                        expert_id=expert_id,
                        parent_id=parent_id,
                        usage_override=usage_override,
                        route_decision=decision.to_dict() if decision else None,
                        trial_id=meta.get("trial_id", ""),
                        trial_role=meta.get("trial_role", ""),
                        previous_tags=prev_tags,
                        blocked_tools=_gate_blocked_tools(agent),
                    )
                    try:
                        self.evidence_store.add(evidence)
                    except Exception as exc:  # noqa: BLE001
                        # 落盘失败也要让前端知道（本轮未计入证据），再按原样记日志走旁路捕获。
                        try:
                            await self.send(evidence_recorded(
                                task_id, run_id, self.seq.for_run(task_id, run_id),
                                recorded=False, error=str(exc)))
                        except Exception:  # noqa: BLE001
                            pass
                        raise
                    self.run_evidence[run_id] = evidence.id
                    # 确认事件在落盘之后推（final 已先发）：前端据此标「已计入证据」。
                    try:
                        await self.send(evidence_recorded(
                            task_id, run_id, self.seq.for_run(task_id, run_id),
                            evidence_id=evidence.id))
                    except Exception as exc:  # noqa: BLE001
                        _log(f"evidence.recorded push failed: {exc}")
                    # 未打标签证据的旁路模型分类（异步补标签，不挡本轮回复）：
                    # 词典判不出的长句落盘后问一次主模型补进标签表，来源可审计。
                    self._schedule_evidence_classify(evidence)
                    if trial_for_task and trial_for_task.id == meta.get("trial_id", ""):
                        await self._run_shadow_parent(user_input, trial_for_task)

                    # R3.3：active 节点每次真实任务后做回归监控，命中则退役回退。
                    if (expert_id and self.feedback_store is not None
                            and self.evolution_reports is not None):
                        from yoai.evolution import EvolutionArchive, RollbackMonitor
                        active_archive = EvolutionArchive(
                            _data_dir() / "evolution" / "evolution.json")
                        active_node = active_archive.get(expert_id)
                        if active_node and active_node.lifecycle == "active":
                            policy = self.meta_store.active() if self.meta_store else None
                            rollback = RollbackMonitor(
                                active_archive, self.evidence_store,
                                self.feedback_store, self.evolution_reports,
                                policy=policy).check(expert_id)
                            if rollback.rolled_back:
                                await self.send(rsi_rolled_back(decision=rollback.to_dict()))
                                await self.send(self._archive_state())

                    attribution = AttributionEngine(self.evidence_store).attribute(evidence)
                    self.evidence_store.add_attribution(attribution)

                    # 显式进化开关：默认关闭，避免每次对话都长分支。
                    # 开启后也只在证据落盘成功后旁路尝试，失败不影响任务结果。
                    if os.environ.get("YOAI_EVOLUTION", "0") == "1":
                        from yoai.evolution import EvolutionArchive, EvolutionEngine
                        archive = EvolutionArchive(_data_dir() / "evolution" / "evolution.json")
                        engine = EvolutionEngine(archive, self.evidence_store)
                        report = engine.evolve(evidence.id)
                        payload = report.to_dict()
                        if self.evolution_reports is not None:
                            self.evolution_reports.add(payload)
                        await self.send(evolution_report(report=payload))
                        await self.send(self._archive_state())
                except Exception as exc:  # noqa: BLE001
                    _log(f"evidence record failed: {exc}")

        self._active_chat_run = run_id
        task = asyncio.create_task(_run())
        self.tasks[run_id] = task

        def _after_run(_task: asyncio.Task) -> None:
            self.tasks.pop(run_id, None)
            if self._active_chat_run == run_id:
                self._active_chat_run = None
                if self.task_queue and not self._queue_pumping:
                    asyncio.create_task(self._pump_task_queue())

        task.add_done_callback(_after_run)

    async def cancel_task(self, task_id: str, run_id: str) -> None:
        # 排队中的任务直接从队列摘掉并回 cancelled
        for index, item in enumerate(self.task_queue):
            if item[1] == run_id:
                del self.task_queue[index]
                self._persist_task_queue()
                await self.send(status(task_id, run_id, 0, "cancelled"))
                return
        task = self.tasks.get(run_id)
        if task and not task.done():
            self._user_cancelled.add(run_id)   # 用户点停止：正常结束，不算"被打断"
            task.cancel()

    # ---- 命令分发 ----
    async def handle(self, cmd: dict[str, Any]) -> bool:
        """返回 False 表示要求退出。"""
        typ = cmd.get("type", "")
        task_id = str(cmd.get("task_id", ""))
        run_id = str(cmd.get("run_id", ""))

        if typ == "goal.propose":
            from yoai.goals import propose_routes
            ticket = str(cmd.get("ticket", ""))
            reply = {"v": PROTOCOL_VERSION, "type": "goal.proposals", "ticket": ticket}
            if getattr(self, "_planning", None) and not self._planning.done():
                await self.send(dict(reply, error="已有路线正在生成，请稍后再试"))
                return True
            self._ensure_agent()
            agent = self.agent
            goal = agent.goals.get_goal(str(cmd.get("id", "")))
            if not goal or goal.get("updated_at") != cmd.get("updated_at"):
                await self.send(dict(reply, error="目标已更新，请重新打开路线规划"))
                return True

            async def propose():
                try:
                    options = await asyncio.wait_for(propose_routes(
                        agent.model, goal, cmd.get("prompt"), cmd.get("drafts", [])), timeout=75)
                    await self.send(dict(reply, options=options))
                except ValueError as exc:
                    await self.send(dict(reply, error=str(exc)[:160]))
                except Exception:
                    await self.send(dict(reply, error="规划模型未响应，请检查当前模型或手动调整路线"))
            self._planning = asyncio.create_task(propose())
            return True
        if typ == "goal.save":
            ticket = str(cmd.get("ticket", ""))
            try:
                self._ensure_agent()
                gid = self.agent.goals.save_plan(cmd["plan"])
            except (ValueError, TypeError, KeyError, OSError) as exc:
                await self.send({"v": PROTOCOL_VERSION, "type": "goal.saved", "ticket": ticket,
                                 "error": str(exc)})
            else:
                await self.send({"v": PROTOCOL_VERSION, "type": "goal.saved", "ticket": ticket, "id": gid})
            await self._push_snapshot()
            return True
        if typ == "search.local":
            import threading
            previous = getattr(self, "_search_stop", None)
            if previous:
                previous.set()
            query = str(cmd.get("query", "")).strip()[:120]
            if not query:
                return True
            stop = self._search_stop = threading.Event()
            ticket = str(cmd.get("ticket", ""))
            sid = self._session_id()
            scope = cmd.get("scope")
            ids = [s.id for s in self.sessions.list_sessions() if s.id != sid and scope != "files"]
            root = None if scope == "messages" else self._file_root()[0]

            async def lookup():
                try:
                    data = await asyncio.to_thread(search_local, query, self.sessions.data_dir / "history",
                                                   ids, self.actions, root, stop)
                except Exception as exc:
                    _log(f"search failed: {type(exc).__name__}")
                    data = dict(files=[], hits=[], partial=True)
                if not stop.is_set() and self._session_id() == sid:
                    await self.send(search_results(ticket, **data))
            self._search_task = asyncio.create_task(lookup())
            return True
        if typ == "hello":
            self._ensure_agent()
            await self.send(ready(tools=[], sessions=[], config={},
                                  python=sys.version.split()[0]))
            await self._push_snapshot()
            await self._push_chat_state()
            await self._push_permission_state()
            if self.scheduler is not None and not self.scheduler.started:
                try:
                    await self.scheduler.start()
                except Exception as exc:  # noqa: BLE001
                    _log(f"scheduler start failed: {exc}")
            if getattr(self, "business", None) is not None and not getattr(self, "business", None).started:
                try:
                    await getattr(self, "business", None).start()
                except Exception as exc:  # noqa: BLE001
                    _log(f"business start failed: {exc}")
            if self.channel_host is not None and not self.channel_host.started:
                try:
                    await self.channel_host.start()
                except Exception as exc:  # noqa: BLE001
                    _log(f"channel host start failed: {exc}")
            self._ensure_fingerprint_monitor()
            await self._push_interrupted()
            await self._push_checkpoints()
            await self._restore_task_queue()
        elif typ == "task.interrupted_list":
            self._ensure_agent()
            await self._push_interrupted()
        elif typ == "task.checkpoints_list":
            self._ensure_agent()
            await self._push_checkpoints()
        elif typ == "task.checkpoints_dismiss":
            self._ensure_agent()
            if self.checkpoints is not None:
                self.checkpoints.remove(str(cmd.get("checkpoint_id")
                                            or cmd.get("run_id") or ""))
            await self._push_checkpoints()
        elif typ == "task.checkpoints_resume":
            self._ensure_agent()
            cp_id = str(cmd.get("checkpoint_id") or cmd.get("run_id") or "")
            cp = self.checkpoints.get(cp_id) if self.checkpoints is not None else None
            if cp is None:
                await self.send(status(task_id, run_id, -1, "failed", "断点不存在或已被清理"))
                await self._push_checkpoints()
            else:
                target_sid = str(cp.get("session_id") or "")
                if target_sid and target_sid != self._session_id():
                    try:
                        self.sessions.switch(target_sid)
                        self.agent = self.sessions.current_agent()
                        self._sync_permission_for_session(self.agent)
                        await self._push_snapshot()
                        await self._push_permission_state()
                    except Exception as exc:  # noqa: BLE001
                        await self.send(status(task_id, run_id, -1, "failed", f"切回原会话失败：{exc}"))
                        await self._push_checkpoints()
                        return True
                from yoai.run_checkpoints import build_resume_input
                resume_prompt = build_resume_input(cp)
                await self.start_task(task_id, run_id, resume_prompt)
                # 启动失败或队列已满时，保留原断点供下次尝试。
                if self._active_chat_run == run_id or any(row[1] == run_id for row in self.task_queue):
                    self.checkpoints.remove(cp_id)
                    await self._push_checkpoints()
        elif typ == "task.interrupted_dismiss":
            self._ensure_agent()
            if self.inflight is not None:
                self.inflight.dismiss(str(cmd.get("run_id", "")))
            await self._push_interrupted()
        elif typ == "task.start":
            await self.start_task(task_id, run_id, str(cmd.get("input", "")))
        elif typ == "task.cancel":
            await self.cancel_task(task_id, run_id)
        elif typ == "approval.reply" or typ == "clarify.reply":
            approval = typ == "approval.reply"
            if approval and type(cmd.get("allow")) is not bool:
                return True
            for key, fut in list(self.pending_approvals.items()):
                if fut.done():
                    continue
                if approval:
                    if not key.startswith("approval/request:"):
                        continue
                    # 无任务标识的旧版调用只匹配无任务的请求。
                    expected_task, expected_run, expected_seq = json.loads(key.split(":", 1)[1])
                    if (task_id, run_id) != (expected_task, expected_run):
                        continue
                    if task_id or run_id or "request_seq" in cmd:
                        if type(cmd.get("request_seq")) is not int or cmd["request_seq"] != expected_seq:
                            continue
                    fut.set_result(cmd["allow"])
                elif key.startswith("clarify/request:"):
                    fut.set_result(cmd.get("answer", ""))
                else:
                    continue
                break
        elif typ in ("session.list", "session.state"):
            await self._push_snapshot()
        elif typ == "session.create":
            self._ensure_agent()
            self.sessions.create(str(cmd.get("name", "")) or "新会话")
            self.agent = self.sessions.current_agent()
            self._sync_permission_for_session(self.agent)   # 新会话固化自己的初始档位
            await self._push_snapshot()
            await self._push_permission_state()
        elif typ == "model.select":
            await self._select_model(str(cmd.get("model_id", "")))
        elif typ == "session.switch":
            self._ensure_agent()
            self.sessions.switch(str(cmd.get("session_id", "")))
            self.agent = self.sessions.current_agent()
            # 档位按会话独立：切换到目标会话时应用它自己的档位
            try:
                self._sync_permission_for_session(self.agent)
            except Exception as exc:  # noqa: BLE001
                _log(f"permission sync on switch failed: {exc}")
            await self._push_snapshot()
            await self._push_permission_state()
        elif typ == "session.rename":
            ok = self.sessions.rename(str(cmd.get("session_id", "")),
                                      str(cmd.get("name", "")))
            if not ok:
                await self.send(error("protocol", "会话名称不能为空"))
            await self._push_snapshot()
        elif typ == "session.set_mode":
            self._ensure_agent()
            from yoai.agent_modes import AGENT_MODES
            mode = str(cmd.get("mode", "")).strip().lower()
            if mode not in AGENT_MODES:
                await self.send(error("protocol", f"未知工作模式: {mode}"))
            elif self._set_agent_mode(mode):
                await self._push_snapshot()
                await self._push_permission_state()
            else:
                await self.send(error("protocol", "切换工作模式失败：没有活动会话"))
        elif typ == "session.delete":
            self._ensure_agent()
            previous = self._session_id()
            self.sessions.delete(str(cmd.get("session_id", "")))
            if self.sessions.current is None:
                self.sessions.create("新会话")
            if self._session_id() != previous:
                self.agent = self.sessions.current_agent()
                self._sync_permission_for_session()
            await self._push_snapshot()
            await self._push_permission_state()
        elif typ == "chat.state":
            self._ensure_agent()
            await self._push_chat_state()
        elif typ == "chat.history":
            self._ensure_agent()
            state = self._chat_state()
            state["history_target"] = str(cmd.get("target", ""))
            state["history"] = self._chat_history(str(cmd.get("target", "")))
            await self.send(state)
        elif typ == "chat.send":
            self._ensure_agent()
            target = str(cmd.get("target", ""))
            text = str(cmd.get("text", ""))
            if target and text:
                prev = self.chat_tasks.get(target)
                if prev is not None and not prev.done():
                    await self.send(chat_msg(
                        target=target, sender="system", name="系统",
                        content="上一条消息仍在投递，请稍候", own=False))
                else:
                    await self.send(chat_msg(
                        target=target, sender="user", name="我",
                        content=text, own=True))
                    self.chat_tasks[target] = asyncio.create_task(
                        self._chat_send(target, text))
        elif typ in ("chat.task.create", "chat.task.cancel", "chat.task.retry", "chat.file.open"):
            self._ensure_agent()
            await self._handle_chat_task(typ, cmd)
        elif typ in ("chat.new_group", "chat.add_member", "chat.add_external", "chat.group_remove",
                     "chat.rename", "chat.delete", "chat.clear_history", "chat.open_external"):
            self._ensure_agent()
            await self._handle_chat_admin(typ, cmd)
        elif typ in ("chat.agent_save", "chat.agent_delete", "chat.agent_test",
                     "chat.agent_toggle", "chat.builtins_restore", "chat.agent_rename"):
            self._ensure_agent()
            await self._handle_chat_agents(typ, cmd)
        elif typ == "archive.get":
            self._ensure_agent()
            await self.send(self._archive_state())
        elif typ == "permission.get":
            self._ensure_agent()
            await self._push_permission_state()
        elif typ == "permission.set":
            self._ensure_agent()
            if self.scheduler is not None and self.scheduler.is_session(self._session_id()):
                await self.send(error("protocol", "定时任务会话的权限固定为无人值守白名单，不能修改"))
                await self._push_permission_state()
                return True
            if getattr(self, "business", None) is not None and getattr(self, "business", None).is_session(self._session_id()):
                await self.send(error("protocol", "业务任务会话的权限固定为无人值守白名单，不能修改"))
                await self._push_permission_state()
                return True
            level = str(cmd.get("level", "")).strip().lower()
            from yoai.bootstrap import PERMISSION_LEVELS, apply_permission_level
            from yoai.user_config import UserConfig
            if level not in PERMISSION_LEVELS:
                await self.send(error("protocol", f"未知权限档位: {level}"))
            else:
                policy = getattr(getattr(self.agent, "core", None), "policy", None)
                # SessionManager 的 agent_kwargs 里 policy 是所有会话共享的引用——
                # 必须先复制，否则改当前会话会污染模板、新会话继承旧档位。
                if policy is not None:
                    import copy as _copy
                    policy = _copy.copy(policy)
                    self.agent.core.policy = policy
                    executor = getattr(self.agent.core, "executor", None)
                    if executor is not None:
                        executor.policy = policy
                err = apply_permission_level(policy, level) if policy is not None else "agent 无策略对象"
                if err:
                    await self.send(error("protocol", err))
                else:
                    from yoai.user_config import UserConfig
                    cfg = UserConfig(_data_dir())
                    sid = self._session_id()
                    # 只改当前会话；全局默认不变（新会话仍沿用原默认）
                    cfg.set_permission(sid, level)
                    await self._push_permission_state()
        elif typ == "permission.set_default":
            level = str(cmd.get("level", "")).strip().lower()
            from yoai.bootstrap import PERMISSION_LEVELS
            from yoai.user_config import UserConfig
            if level not in PERMISSION_LEVELS:
                await self.send(error("protocol", f"未知权限档位: {level}"))
            else:
                # 只改新会话初始档位，不改当前已有会话的档位
                UserConfig(_data_dir()).set_permission("", level)
                await self._push_permission_state()
        elif typ == "project.create":
            # 建项目（绑定宿主机文件夹）+ 在该项目内建一条项目模式会话。
            # 聊天模式会话不受影响；已有会话不自动归类。
            self._ensure_agent()
            from yoai.project import ProjectError
            try:
                proj = self.projects.create(
                    str(cmd.get("name", "")), str(cmd.get("path", "")))
            except ProjectError as exc:
                await self.send(error("project", str(exc)))
            else:
                sess = self.sessions.create(
                    str(cmd.get("session_name", "")) or f"{proj.name} · 会话",
                    mode="project", project_id=proj.id)
                self.agent = self.sessions.current_agent()
                self._sync_permission_for_session(self.agent)
                await self._push_snapshot()
                await self._push_permission_state()
        elif typ in ("project.list", "project.state"):
            self._ensure_agent()
            await self._push_snapshot()
        elif typ == "project.delete":
            self._ensure_agent()
            # 只删项目定义，不删项目内的会话（它们退回聊天模式语义，历史保留）。
            pid = str(cmd.get("project_id", ""))
            self.projects.delete(pid)
            for sess in self.sessions.list_sessions():
                if getattr(sess, "project_id", "") == pid:
                    sess.project_id = ""
                    sess.mode = "chat"
            self.sessions._save_index()
            self._agents_clear()
            self.agent = self.sessions.current_agent() if self.sessions.current() else None
            await self._push_snapshot()
        elif typ == "session.move":
            self._ensure_agent()
            sid = str(cmd.get("session_id", ""))
            pid = str(cmd.get("project_id", ""))
            session = self.sessions.get(sid)
            if not session or not pid or self.projects.get(pid) is None:
                await self.send(error("project", "会话或目标项目不存在"))
            elif any(not t.done() for t in self.tasks.values()):
                await self.send(error("project", "请等当前任务结束后再移动会话"))
            elif self.scheduler is not None and self.scheduler.is_session(sid):
                await self.send(error("project", "定时任务专用会话不能移入项目"))
            elif getattr(self, "business", None) is not None and getattr(self, "business", None).is_session(sid):
                await self.send(error("project", "业务任务专用会话不能移入项目"))
            elif (getattr(self, "channel_host", None) is not None
                  and self.channel_host.is_session(sid)):
                await self.send(error("project", "消息通道会话不能移入项目"))
            elif session.project_id != pid or session.mode != "project":
                # 保持会话 ID 和历史库不变；仅失效此会话的工作目录、工具与记忆绑定。
                old = session.mode, session.project_id
                cached = self.sessions._agents.pop(sid, None)
                session.mode, session.project_id = "project", pid
                try:
                    if session is self.sessions.current:
                        agent = self.sessions.current_agent()
                        self._sync_permission_for_session(agent)
                        self.agent = agent
                    else:
                        self.sessions._save_index()
                except Exception as exc:
                    session.mode, session.project_id = old
                    self.sessions._agents.pop(sid, None)
                    if cached is not None:
                        self.sessions._agents[sid] = cached
                    self.sessions._save_index()
                    await self.send(error("project", f"移动会话失败：{exc}"))
            await self._push_snapshot()
            await self._push_permission_state()
        elif typ == "session.new_in_project":
            # 在项目内新建会话（项目模式下复用项目工具，记忆按项目隔离）
            self._ensure_agent()
            pid = str(cmd.get("project_id", ""))
            if self.projects.get(pid) is None:
                await self.send(error("project", f"项目不存在：{pid}"))
            else:
                sess = self.sessions.create(
                    str(cmd.get("name", "")) or "新会话", mode="project", project_id=pid)
                self.agent = self.sessions.current_agent()
                self._sync_permission_for_session(self.agent)
                await self._push_snapshot()
                await self._push_permission_state()
        elif typ == "browser.open":
            # 内嵌 iframe 被站点 X-Frame-Options 拒绝时的兜底：只放 http/https，
            # 复用标准库 webbrowser，不给 shell 能力、不回显 key。
            from urllib.parse import urlparse
            url = str(cmd.get("url", "")).strip()
            parsed = urlparse(url)
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                await self.send(error("browser", "只支持 http/https 网址"))
            else:
                import webbrowser
                try:
                    webbrowser.open(url)
                    await self.send(browser_opened(url=url))
                except Exception as exc:  # noqa: BLE001
                    await self.send(error("browser", f"打开系统浏览器失败：{type(exc).__name__}: {exc}"))
        elif typ == "file.revert":
            # UI 撤销按钮：按 change_id 撤销一条文件改动（与模型工具 revert_file_change 同一
            # store.apply_revert 逻辑：内容核对 → 恢复/删除 → revert 记录 → 推 file.changed）。
            change_id = str(cmd.get("change_id", ""))
            if self.file_changes is None or not change_id:
                await self.send(error("file", "缺少改动记录或文件改动存储不可用。"))
            else:
                record = next((r for r in self.file_changes.load()
                               if str(r.get("id", "")) == change_id), None)
                if record is None:
                    await self.send(error("file", "改动记录不存在（可能已被清理）。"))
                else:
                    roots: list[Any] = []
                    try:
                        roots.append(self._file_root()[0])
                    except Exception:  # noqa: BLE001
                        pass
                    ws = (_data_dir() / "workspace").resolve()
                    if ws not in roots:
                        roots.append(ws)
                    result: dict[str, Any] = {"ok": False, "error": "撤销失败"}
                    for cand_root in roots:
                        result = self.file_changes.apply_revert(record, cand_root)
                        if result.get("ok"):
                            break
                    if result.get("ok"):
                        await self.send(file_changed(
                            "revert", "revert", self.seq.for_run("revert", "revert"),
                            record=self.file_changes._public(result["record"])))
                        await self._push_snapshot()
                    else:
                        await self.send(error("file", str(result.get("error", "撤销失败"))))
        elif typ in ("fs.list", "fs.read"):
            # 右侧「查看文件」面板：只读，路径限制在当前项目根 / 工作区内。
            from yoai.project import ProjectError, resolve_in_project
            rel = str(cmd.get("path", ""))
            try:
                if "project_id" in cmd:
                    project = self.projects.get(str(cmd["project_id"])) if self.projects else None
                    if project is None:
                        raise ProjectError("项目不存在或已移除")
                    root, label = Path(project.path).resolve(), project.name
                else:
                    root, label = self._file_root()
                target = resolve_in_project(root, rel)
                if typ == "fs.list":
                    if not target.is_dir():
                        raise ProjectError(f"不是目录：{rel}")
                    children = sorted(target.iterdir(),
                                      key=lambda p: (not p.is_dir(), p.name.lower()))
                    entries = [
                        {"name": c.name,
                         "path": c.relative_to(root).as_posix(),
                         "is_dir": c.is_dir()}
                        for c in children[:500]
                    ]
                    reply = file_tree(root=str(root), label=label, path=rel, entries=entries)
                else:
                    if not target.is_file():
                        raise ProjectError(f"不是文件：{rel}")
                    limit = 200_000
                    with target.open("rb") as handle:
                        raw = handle.read(limit + 1)
                    truncated = len(raw) > limit
                    reply = file_content(
                        root=str(root), path=rel,
                        content=raw[:limit].decode("utf-8", errors="replace"),
                        size=target.stat().st_size, truncated=truncated)
            except (ProjectError, OSError) as exc:
                reply = error("file", str(exc))
            if "project_id" in cmd:
                # 独立的回包避免污染当前会话文件树和全局搜索。
                reply = {"type": "project.file", "v": PROTOCOL_VERSION,
                         "project_id": cmd["project_id"], "ticket": cmd.get("ticket"), "result": reply}
            await self.send(reply)
        elif typ in ("attachment.prepare", "attachment.remove"):
            # 附件只登记到本地附件目录，不自动执行、不外传；文本类抽取进任务上下文。
            import shutil
            import uuid
            sid = self._session_id() or "shared"
            base = (self.attachments or _data_dir() / "attachments") / sid
            base.mkdir(parents=True, exist_ok=True)
            if typ == "attachment.remove":
                rid = str(cmd.get("id", ""))
                for candidate in base.glob(f"{rid}_*"):
                    try:
                        candidate.unlink()
                    except OSError:
                        pass
                await self._push_snapshot()
                return True
            ticket = str(cmd.get("ticket", ""))
            try:
                limit = 10 * 1024 * 1024
                rid = uuid.uuid4().hex[:10]
                if "payload" in cmd:
                    # WebView2 提供文件字节，不暴露拖入文件的宿主路径。
                    import base64
                    name = str(cmd.get("name", ""))
                    payload = cmd["payload"]
                    if (not name or name in (".", "..") or len(name) > 230
                            or any(c in '/\\:*?"<>|' or ord(c) < 32 for c in name)):
                        raise ValueError("文件名无效")
                    if not isinstance(payload, str) or len(payload) > ((limit + 2) // 3) * 4:
                        raise ValueError("附件超过 10MB 上限")
                    data = base64.b64decode(payload, validate=True)
                    size = len(data)
                    if size > limit:
                        raise ValueError("附件超过 10MB 上限")
                    source = Path(name)
                    target = base / f"{rid}_{name}"
                    with target.open("xb") as out:
                        out.write(data)
                else:
                    raw_path = str(cmd.get("path", "")).strip()
                    if raw_path.lower().startswith("file://") or not raw_path:
                        raise ValueError("附件只接受本地文件路径")
                    if "workspace" in cmd:
                        from yoai.project import resolve_in_project
                        root, _ = self._file_root()
                        if cmd["workspace"] != str(root):
                            raise ValueError("工作区已切换，请刷新目录后重新添加")
                        source = resolve_in_project(root, raw_path)
                    else:
                        source = Path(raw_path).expanduser()
                    if not source.is_file():
                        raise ValueError("附件路径不是文件")
                    size = source.stat().st_size
                    if size > limit:
                        raise ValueError("附件超过 10MB 上限")
                    target = base / f"{rid}_{source.name}"
                    shutil.copyfile(source, target)
                text_ext = {".txt", ".md", ".py", ".js", ".ts", ".tsx", ".json", ".csv",
                            ".html", ".css", ".yml", ".yaml", ".toml", ".log"}
                text = ""
                truncated = False
                if source.suffix.lower() in text_ext:
                    with target.open("rb") as handle:
                        raw = handle.read(200_001)
                    truncated = len(raw) > 200_000
                    text = raw[:200_000].decode("utf-8", errors="replace")
                reply = attachment_ready(item={
                    "id": rid, "name": source.name, "size": size,
                    "path": str(target), "content": text, "truncated": truncated,
                })
            except (OSError, ValueError) as exc:
                reply = error("file", f"附件登记失败：{exc}")
            if ticket:
                reply["ticket"] = ticket
            await self.send(reply)
        elif typ in ("message.retract", "message.edit", "task.regenerate"):
            # 软删除 + 分支：隐藏 Core 历史的一段区间，原始记录仍留 SQLite 可审计。
            from yoai.conversation_actions import content_hash
            sid = self._session_id()
            memory = getattr(getattr(self.agent, "core", None), "memory", None)
            if self.actions is None or memory is None:
                await self.send(error("message", "消息动作尚未初始化"))
                return True
            full = (memory.history_full() if hasattr(memory, "history_full")
                    else list(memory.history()))
            index = int(cmd.get("index", -1))
            if index < 0:
                # 新任务还没进历史时用 -1：按内容找最后一条匹配消息。
                needle = str(cmd.get("input", "")).strip()
                roles = ("assistant",) if typ == "task.regenerate" else ("user",)
                matches = [i for i, m in enumerate(full)
                           if getattr(m, "role", "") in roles
                           and (not needle or needle == str(getattr(m, "content", "")))]
                index = matches[-1] if matches else -1
            if index < 0 or index >= len(full):
                await self.send(error("message", "消息序号无效"))
                return True
            text = str(cmd.get("input", "") or getattr(full[index], "content", ""))
            if typ == "message.retract":
                end = index + 1
                for j in range(index + 1, len(full)):
                    if getattr(full[j], "role", "") == "user":
                        break
                    end = j + 1
                self.actions.add(session_id=sid, kind="retract", hide_from=index,
                                 hide_until=end, text_hash=content_hash(text))
                await self._push_snapshot()
                await self.send(message_updated(kind="retract", index=index))
                return True
            task_id = str(cmd.get("task_id", "")) or f"t{index}"
            run_id = str(cmd.get("run_id", "")) or f"r{index}"
            if typ == "message.edit":
                if not str(cmd.get("input", "")).strip():
                    await self.send(error("message", "编辑后的内容不能为空"))
                    return True
                self.actions.add(session_id=sid, kind="edit", hide_from=index,
                                 hide_until=len(full),
                                 text_hash=content_hash(str(cmd.get("input", ""))))
            else:
                self.actions.add(session_id=sid, kind="regenerate", hide_from=index,
                                 hide_until=len(full), text_hash=content_hash(text))
            await self._push_snapshot()
            await self.send(message_updated(
                kind="edit" if typ == "message.edit" else "regenerate", index=index))
            await self.start_task(task_id, run_id, text)
        elif typ == "share.export":
            path = Path(str(cmd.get("path", "")).strip()).expanduser()
            content = str(cmd.get("content", ""))
            count = int(cmd.get("count", 1))
            if path.suffix.lower() not in (".md", ".html"):
                await self.send(error("share", "只能导出 .md 或 .html"))
                return True
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8")
                await self.send(share_exported(path=str(path), count=count))
            except OSError as exc:
                await self.send(error("share", f"导出失败：{exc}"))
        elif typ == "rsi.trial_start":
            try:
                controller = self._trial_controller()
                record = controller.start(
                    str(cmd.get("node_id", "")), str(cmd.get("scope", "")),
                    int(cmd.get("max_n", 20)))
                if self.router is not None and record.scope.startswith("tag:"):
                    self.router.set_trial(record.node_id, record.scope)
                await self.send(trial_state(record=record.to_dict()))
                await self.send(self._archive_state())
            except (ValueError, RuntimeError) as exc:
                await self.send(error("message", str(exc)))
        elif typ == "rsi.trial_stop":
            try:
                controller = self._trial_controller()
                record = controller.stop(str(cmd.get("trial_id", "")),
                                         str(cmd.get("reason", "")))
                if record and self.router and self.router.trial_node_id == record.node_id:
                    self.router.clear_trial()
                await self.send(trial_state(record=record.to_dict() if record else {}))
                await self.send(self._archive_state())
            except (ValueError, RuntimeError) as exc:
                await self.send(error("message", str(exc)))
        elif typ == "rsi.trial_report":
            try:
                report = self._trial_controller().report(str(cmd.get("trial_id", "")))
                await self.send(trial_report(report=report.to_dict()))
            except (ValueError, RuntimeError) as exc:
                await self.send(error("message", str(exc)))
        elif typ in ("rsi.promote_active", "rsi.reject"):
            try:
                controller = self._trial_controller()
                trial_id = str(cmd.get("trial_id", ""))
                record = controller.trials.get(trial_id)
                if typ == "rsi.promote_active":
                    report = controller.approve(
                        trial_id, str(cmd.get("approved_by", "")),
                        str(cmd.get("reason", "")))
                    to_state, verdict = "active", "approved"
                    reason = report.reason
                else:
                    updated = controller.reject(trial_id, str(cmd.get("reason", "")))
                    to_state, verdict = "retired", "rejected"
                    reason = str(cmd.get("reason", "")) or "试用被拒绝"
                if record and self.router and self.router.trial_node_id == record.node_id:
                    self.router.clear_trial()
                decision = {"node_id": record.node_id if record else "",
                            "from_state": "probation", "to_state": to_state,
                            "changed": True, "reason": reason, "verdict": verdict}
                await self.send(approval_recorded(decision=decision))
                await self.send(rsi_promoted(decision=decision))
                await self.send(self._archive_state())
            except (ValueError, RuntimeError) as exc:
                await self.send(error("message", str(exc)))
        elif typ == "skill.market_list":
            if self.skill_market is None:
                await self.send(error("skill", "技能市场尚未初始化"))
            else:
                await self.send(skill_market_state(status=self.skill_market.status()))
        elif typ in ("skill.market_add", "skill.market_add_remote",
                     "skill.market_refresh_remote", "skill.market_install",
                     "skill.market_publish", "skill.market_remove"):
            if self.skill_market is None:
                await self.send(error("skill", "技能市场尚未初始化"))
                return True
            name = str(cmd.get("name", ""))
            try:
                if typ == "skill.market_add":
                    result = self.skill_market.add_local(str(cmd.get("source", "")))
                    message = f"已登记技能：{result['name']}"
                elif typ == "skill.market_add_remote":
                    sources = await asyncio.to_thread(
                        self.skill_market.add_remote, str(cmd.get("url", "")))
                    message = f"已登记远程源：{len(sources)} 个"
                elif typ == "skill.market_refresh_remote":
                    items = await asyncio.to_thread(self.skill_market.refresh_remote)
                    message = f"远程市场已刷新：{len(items)} 条"
                elif typ == "skill.market_install":
                    result = await asyncio.to_thread(self.skill_market.install, name)
                    deps = result.get("deps") or {}
                    dep_text = "依赖已装" if deps.get("ok") else "依赖未装"
                    message = (f"已安装技能：{name}（lock={result['lock_exists']}，"
                               f"{dep_text}，RSI 候选={result['rsi_node_id']}）")
                elif typ == "skill.market_publish":
                    result = self.skill_market.publish(name)
                    message = f"已发布技能：{name}（lock={result['lock_exists']}）"
                else:
                    removed = self.skill_market.remove(name)
                    message = f"已从市场移除：{name}" if removed else f"市场中没有：{name}"
                await self.send(skill_ack(message=message))
                await self.send(skill_market_state(status=self.skill_market.status()))
                await self.send(skill_state(status=self.skill_store.status()))
            except (ValueError, OSError, RuntimeError) as exc:
                await self.send(error("skill", str(exc)))
        elif typ in ("skill.ct_verify", "skill.ct_anchor"):
            if self.skill_market is None:
                await self.send(error("skill", "技能市场尚未初始化"))
                return True
            name = str(cmd.get("name", ""))
            try:
                action = (self.skill_market.ct_verify
                          if typ == "skill.ct_verify"
                          else self.skill_market.ct_anchor)
                result = await asyncio.to_thread(action, name)
                await self.send(skill_ct_result(result=result))
                await self.send(skill_ack(message=result["reason"]))
                await self.send(skill_market_state(status=self.skill_market.status()))
            except (ValueError, OSError, RuntimeError) as exc:
                await self.send(error("skill", str(exc)))
        elif typ in ("skill.requirements_generate", "skill.lock_generate"):
            if self.skill_store is None:
                await self.send(error("skill", "技能库尚未初始化"))
                return True
            name = str(cmd.get("name", ""))
            try:
                if typ == "skill.requirements_generate":
                    path = self.skill_store.generate_requirements(name)
                    message = f"requirements 已生成：{path}"
                else:
                    path = self.skill_store.generate_lock(name)
                    message = f"lockfile 已生成：{path}"
                await self.send(skill_ack(message=message))
                await self.send(skill_state(status=self.skill_store.status()))
            except (ValueError, RuntimeError, OSError) as exc:
                await self.send(error("skill", str(exc)))
        elif typ == "skill.status":
            if self.skill_store is None:
                await self.send(error("skill", "技能库尚未初始化"))
            else:
                await self.send(skill_state(status=self.skill_store.status()))
        elif typ == "skill.config_get":
            if self.skill_store is None:
                await self.send(error("skill", "技能库尚未初始化"))
            else:
                await self.send(skill_config(text=self.skill_store.config_text()))
        elif typ == "skill.config_set":
            if self.skill_store is None:
                await self.send(error("skill", "技能库尚未初始化"))
                return True
            try:
                self.skill_store.set_config(str(cmd.get("text", "")))
                await self.send(skill_ack(message="技能配置已保存并重载"))
                await self.send(skill_state(status=self.skill_store.status()))
            except (ValueError, OSError) as exc:
                await self.send(error("skill", f"保存配置失败：{exc}"))
        elif typ == "skill.reload":
            if self.skill_store is None:
                await self.send(error("skill", "技能库尚未初始化"))
            else:
                self.skill_store.refresh()
                await self.send(skill_ack(message="技能已重新加载"))
                await self.send(skill_state(status=self.skill_store.status()))
        elif typ == "mcp.status":
            if self.mcp_manager is None:
                await self.send(error("mcp", "MCP 管理器尚未初始化"))
            else:
                await self.send(mcp_state(status=self.mcp_manager.status()))
        elif typ == "mcp.config_get":
            if self.mcp_manager is None:
                await self.send(error("mcp", "MCP 管理器尚未初始化"))
            else:
                path = self.mcp_manager.path
                try:
                    text = path.read_text(encoding="utf-8") if path.exists() else "{\"servers\": []}"
                    await self.send(mcp_config(text=text))
                except OSError as exc:
                    await self.send(error("mcp", f"读取配置失败：{exc}"))
        elif typ == "mcp.config_set":
            if self.mcp_manager is None:
                await self.send(error("mcp", "MCP 管理器尚未初始化"))
                return True
            text = str(cmd.get("text", ""))
            try:
                parsed = json.loads(text)
                if not isinstance(parsed, dict) or not isinstance(parsed.get("servers", []), list):
                    raise ValueError("配置需为含 servers 数组的对象")
                path = self.mcp_manager.path
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
                self.mcp_manager.refresh()
                await self.send(mcp_ack(message="MCP 配置已保存并重载"))
                await self.send(mcp_state(status=self.mcp_manager.status()))
            except (ValueError, OSError) as exc:
                await self.send(error("mcp", f"保存配置失败：{exc}"))
        elif typ == "mcp.reload":
            if self.mcp_manager is None:
                await self.send(error("mcp", "MCP 管理器尚未初始化"))
            else:
                self.mcp_manager.refresh()
                await self.send(mcp_ack(message="MCP 已重新加载"))
                await self.send(mcp_state(status=self.mcp_manager.status()))
        elif typ in ("model.config_get", "model.config_set", "model.config_test",
                     "model.provider_switch", "model.provider_delete",
                     "model.routing_set", "model.drill_failover",
                     "model.fingerprint_run", "model.fingerprint_baseline"):
            await self._handle_model_config(typ, cmd)
        elif typ in ("search.config_get", "search.config_set", "search.config_test"):
            await self._handle_search_config(typ, cmd)
        elif typ == "rsi.meta_status":
            if self.meta_evolution is None:
                await self.send(error("message", "元策略尚未初始化"))
            else:
                await self.send(rsi_meta_state(status=self.meta_evolution.status()))
        elif typ == "rsi.meta_propose":
            if self.meta_evolution is None:
                await self.send(error("message", "元策略尚未初始化"))
                return True
            try:
                result = self.meta_evolution.propose()
                await self.send(rsi_meta_ack(
                    message=result.get("reason", "元策略提案完成")))
                await self.send(rsi_meta_state(status=self.meta_evolution.status()))
            except (ValueError, OSError) as exc:
                await self.send(error("message", str(exc)))
        elif typ == "rsi.meta_approve":
            if self.meta_evolution is None:
                await self.send(error("message", "元策略尚未初始化"))
                return True
            try:
                policy = self.meta_evolution.approve(
                    int(cmd.get("version", 0)), str(cmd.get("approved_by", "")))
                await self.send(rsi_meta_ack(message=f"元策略 v{policy.version} 已激活"))
                await self.send(rsi_meta_state(status=self.meta_evolution.status()))
            except (ValueError, OSError) as exc:
                await self.send(error("message", str(exc)))
        elif typ == "rsi.rollback":
            try:
                from yoai.evolution import EvolutionArchive, RollbackMonitor
                if self.evidence_store is None or self.feedback_store is None \
                        or self.evolution_reports is None:
                    raise RuntimeError("RSI 回滚存储尚未初始化")
                archive = EvolutionArchive(_data_dir() / "evolution" / "evolution.json")
                decision = RollbackMonitor(
                    archive, self.evidence_store, self.feedback_store,
                    self.evolution_reports,
                    policy=self.meta_store.active() if self.meta_store else None,
                ).check(str(cmd.get("node_id", "")))
                await self.send(rsi_rolled_back(decision=decision.to_dict()))
                await self.send(self._archive_state())
            except (ValueError, RuntimeError) as exc:
                await self.send(error("message", str(exc)))
        elif typ == "rsi.validate":
            # R2.2 验证 + R3.1 受控晋升：improved→probation，regression→retired；
            # 绝不直接 active。
            from yoai.evolution import CandidateValidator, EvolutionArchive, R3Promoter
            if self.evidence_store is None or self.evolution_reports is None:
                await self.send(error("message", "RSI 验证存储尚未初始化"))
                return True
            archive = EvolutionArchive(_data_dir() / "evolution" / "evolution.json")
            validator = CandidateValidator(archive, self.evidence_store, self.evolution_reports)
            validation = validator.validate(str(cmd.get("node_id", "")))
            await self.send(rsi_validated(validation=validation.to_dict()))
            promoter = R3Promoter(archive, self.evidence_store, self.evolution_reports,
                                  policy=self.meta_store.active() if self.meta_store else None)
            decision = promoter.apply(validation)
            await self.send(rsi_promoted(decision=decision.to_dict()))
            await self.send(self._archive_state())
        elif typ == "rsi.trigger":
            # R2.1：shadow 触发，只生成 candidate 节点，不进路由、不晋升。
            from yoai.evidence import build_boundary_report
            from yoai.evolution import EvolutionArchive, TriggerEngine
            if (self.evidence_store is None or self.feedback_store is None
                    or self.evolution_reports is None):
                await self.send(error("message", "RSI 存储尚未初始化"))
                return True
            tags = [str(t) for t in (cmd.get("tags") or []) if str(t).strip()]
            archive = EvolutionArchive(_data_dir() / "evolution" / "evolution.json")
            report = build_boundary_report(self.evidence_store, self.feedback_store)
            engine = TriggerEngine(archive, self.evidence_store, self.evolution_reports)
            decisions = [d.to_dict() for d in engine.evaluate(report, tags=tags)]
            await self.send(rsi_triggered(decisions=decisions))
            await self.send(self._archive_state())
            await self._push_boundary_state()
        elif typ == "boundary.get":
            await self._push_boundary_state()
        elif typ == "usage.get":
            await self._push_usage_state()
        elif typ == "usage.set_budget":
            from yoai.user_config import UserConfig
            try:
                limit = max(0, int(cmd.get("daily_token_limit", 0) or 0))
            except (TypeError, ValueError):
                limit = 0
            UserConfig(_data_dir()).save({"usage_daily_token_budget": limit})
            await self._push_usage_state()
        elif typ == "feedback.record":
            # RSI R0：只采集用户动作，不做任何触发/晋升判断。
            import uuid
            from yoai.evidence import FeedbackSignal
            from yoai.evolution.fingerprint import fingerprint
            kind = str(cmd.get("kind", "")).strip()
            polarity = -1 if kind in ("retract", "edit", "regenerate") else (
                1 if kind in ("copy", "share") else 0)
            task = str(cmd.get("task", ""))
            run_id = str(cmd.get("run_id", ""))
            evidence = None
            if self.evidence_store is not None:
                evidence_id = self.run_evidence.get(run_id) or str(cmd.get("evidence_id", ""))
                if evidence_id:
                    evidence = self.evidence_store.get(evidence_id)
                if evidence is None and task:
                    matches = [e for e in self.evidence_store.query()
                               if e.task == task or task in e.task]
                    evidence = matches[-1] if matches else None
            fp = fingerprint(task) if task else None
            signal = FeedbackSignal(
                id=uuid.uuid4().hex[:12],
                evidence_id=evidence.id if evidence else str(cmd.get("evidence_id", "")),
                run_id=run_id, session_id=str(cmd.get("session_id", "") or self._session_id()),
                kind=kind, polarity=polarity,
                task_fingerprint=evidence.task_fingerprint if evidence else (fp.key if fp else ""),
                fingerprint_tags=evidence.fingerprint_tags if evidence else (fp.tags if fp else ()),
                note=str(cmd.get("note", ""))[:500],
            )
            if self.feedback_store is not None:
                self.feedback_store.add(signal)
            await self.send(feedback_recorded(signal=signal.to_dict()))
            await self._push_boundary_state()
        elif typ.startswith("knowledge."):
            self._ensure_agent()
            await self._handle_knowledge(typ, cmd)
        elif typ.startswith("channel."):
            self._ensure_agent()
            if self.channel_host is not None:
                await self.channel_host.handle(typ, cmd)
            else:
                await self.send({"v": PROTOCOL_VERSION, "type": "channel.ack", "command": typ,
                                 "ok": False, "message": "消息通道模块未加载"})
        elif typ.startswith("schedule."):
            self._ensure_agent()
            if self.scheduler is not None:
                await self.scheduler.handle(typ, cmd)
            elif typ in ("schedule.list", "schedule.state", "schedule.runs"):
                # 未开启：只读展示已有任务（例如命令行建的），界面显示「未开启」
                from yoai.scheduler.host import disabled_message
                await self.send(disabled_message(_data_dir(), typ, cmd))
            else:
                await self.send({"v": PROTOCOL_VERSION, "type": "schedule.ack", "command": typ,
                                 "ok": False,
                                 "message": "定时任务已通过 YOAI_SCHEDULER=0 关闭：移除该变量后重启 YoAi"})
        elif typ.startswith("business."):
            self._ensure_agent()
            if getattr(self, "business", None) is not None:
                await getattr(self, "business", None).handle(typ, cmd)
            else:
                await self.send({"v": PROTOCOL_VERSION, "type": "business.ack",
                                 "command": typ, "ok": False,
                                 "message": "业务任务模块未加载"})
        elif typ == "shutdown":
            if self.scheduler is not None:
                try:
                    await self.scheduler.shutdown()
                except Exception as exc:  # noqa: BLE001
                    _log(f"scheduler shutdown failed: {exc}")
            if getattr(self, "business", None) is not None:
                try:
                    await getattr(self, "business", None).shutdown()
                except Exception as exc:  # noqa: BLE001
                    _log(f"business shutdown failed: {exc}")
            if self.channel_host is not None:
                try:
                    await self.channel_host.shutdown()
                except Exception as exc:  # noqa: BLE001
                    _log(f"channel host shutdown failed: {exc}")
            for task in list(self.tasks.values()):
                task.cancel()
            # 排队中的消息不丢：保留并已落盘，下次启动由 _restore_task_queue 接着跑
            self._persist_task_queue()
            for fut in self.pending_approvals.values():
                if not fut.done():
                    fut.cancel()
            if self.mcp_manager is not None:
                self.mcp_manager.close()
            return False
        else:
            await self.send(error("protocol", f"unknown command: {typ}",
                                  task_id=task_id, run_id=run_id))
        return True

    async def _push_knowledge_state(self, scope: str | None = None,
                                    extra: dict[str, Any] | None = None) -> None:
        store = getattr(self, "knowledge", None)
        if store is None:
            await self.send({"v": PROTOCOL_VERSION, "type": "knowledge.state",
                             "scope": "", "projects": [], "entries": [], "edges": [],
                             "candidates": [],
                             "graph": {"nodes": [], "edges": []},
                             "stats": {"entries": 0, "shown": 0, "edges": 0, "tags": 0,
                                       "candidates": 0},
                             "error": "知识库模块未加载"})
            return
        snap = store.snapshot(scope=scope or None)
        ctx = getattr(getattr(self, "agent", None), "context", None)
        if scope in ("global", None, "") and hasattr(ctx, "_sync_lock"):
            snap["personal"] = store.fact_preview(ctx)
        payload: dict[str, Any] = {"v": PROTOCOL_VERSION, "type": "knowledge.state",
                                   "scope": scope or "",
                                   "projects": [{"id": p.get("id", ""), "name": p.get("name", "")}
                                                for p in (self.projects.to_list()
                                                          if self.projects is not None else [])]}
        payload.update(snap)
        if extra:
            payload.update(extra)
        await self.send(payload)

    async def _capture_knowledge_after_run(self, user_input: str, final_text: str,
                                          session_id: str = "", run_id: str = "",
                                          kb_before: set[str] | None = None) -> None:
        """对话结束后的自动沉淀：明确"记住"直接入库，启发式候选进待确认收件箱。

        失败只记日志，不影响对话；定时任务会话与已调用 kb_remember 的轮次跳过。
        """
        store = getattr(self, "knowledge", None)
        if store is None:
            return
        try:
            if self.scheduler is not None and self.scheduler.is_session(session_id):
                return
            if getattr(self, "business", None) is not None and getattr(self, "business", None).is_session(session_id):
                return
            scope = "global"
            if self.sessions is not None and session_id:
                sess = self.sessions.get(session_id)
                if (sess is not None and getattr(sess, "mode", "chat") == "project"
                        and getattr(sess, "project_id", "")):
                    scope = str(sess.project_id)
            if run_id and "kb_remember" in (getattr(self, "_run_tools", {}) or {}).get(run_id, []):
                if kb_before is not None:
                    fresh = [e for e in store.list_entries(scope=scope)
                             if e["id"] not in kb_before and e.get("source") == "agent"]
                    if fresh:
                        await self.send({"v": PROTOCOL_VERSION, "type": "knowledge.changed",
                                         "scope": scope, "session_id": session_id, "run_id": run_id,
                                         "entry_ids": [e["id"] for e in fresh],
                                         "saved": [e["title"] for e in fresh], "pending": []})
                return
            entry_ids = []
            from yoai.knowledge_capture import extract_candidates
            candidates = extract_candidates(user_input, final_text, scope=scope)
            saved: list[str] = []
            pending: list[str] = []
            for cand in candidates[:3]:
                result = store.capture(cand)
                action = result.get("action")
                if action in ("saved", "updated", "merged"):
                    entry_ids.append(result["entry"].get("id", ""))
                    saved.append(str(result["entry"].get("title", "")))
                elif action == "pending":
                    update = result.get("candidate", {}).get("title", "")
                    if update not in pending:
                        pending.append(str(update))
            if not saved and not pending:
                return
            parts: list[str] = []
            if saved:
                parts.append(f"已自动记入知识库：{saved[0]}"
                             + (f" 等 {len(saved)} 条" if len(saved) > 1 else ""))
            if pending:
                parts.append(f"有 {len(pending)} 条知识候选待确认")
            await self.send({"v": PROTOCOL_VERSION, "type": "knowledge.changed",
                             "entry_ids": entry_ids, "session_id": session_id, "run_id": run_id,
                             "scope": scope, "saved": saved, "pending": pending,
                             "message": "；".join(parts)})
        except Exception as exc:  # noqa: BLE001
            _log(f"knowledge auto capture failed: {exc}")

    async def _handle_knowledge(self, typ: str, cmd: dict[str, Any]) -> None:
        """项目记忆 / 个人知识库：查询、增删改、关系维护、导入、收件箱与个人事实回填。"""
        from yoai.knowledge import KnowledgeError
        store = getattr(self, "knowledge", None)
        if store is None:
            await self.send(error("knowledge", "知识库模块未加载"))
            return
        raw_scope = str(cmd.get("scope", "") or "").strip()
        scope = raw_scope or None
        ack: dict[str, Any] = {"ok": True, "command": typ}
        try:
            if typ == "knowledge.state":
                await self._push_knowledge_state(scope)
                return
            if typ == "knowledge.revise":
                ctx = getattr(getattr(self, "agent", None), "context", None)
                ack["id"] = store.revise(cmd, ctx if hasattr(ctx, "_sync_lock") else None)
                ack["message"] = ("已同步个人事实与知识库" if cmd.get("facts") else "记忆已更新")
                if cmd.get("action") == "forget":
                    ack.update(command="knowledge.delete", message="已删除知识条目及勾选的个人事实")
            elif typ == "knowledge.add":
                links = cmd.get("links") or []
                if isinstance(links, str):
                    links = [s.strip() for s in links.replace("，", ",").split(",") if s.strip()]
                res = store.merge_or_add(
                    str(cmd.get("title", "")), str(cmd.get("content", "")),
                    kind=str(cmd.get("kind", "note") or "note"),
                    tags=cmd.get("tags", ""), scope=scope or "global",
                    source="user", importance=cmd.get("importance", 3),
                    pinned=bool(cmd.get("pinned", False)), links=list(links),
                    reason="手动合并")
                entry = res["entry"]
                ack["id"] = entry["id"]
                ack["created"] = res.get("action") == "saved"
                ack["action"] = res.get("action")
                if res.get("action") == "saved":
                    ack["message"] = f"已保存「{entry['title']}」"
                elif res.get("action") == "updated":
                    ack["message"] = f"已更新已有条目「{entry['title']}」"
                elif res.get("action") == "merged":
                    ack["message"] = f"已合并到已有条目「{entry['title']}」"
                else:
                    ack["message"] = f"「{entry['title']}」已存在，无需重复保存"
            elif typ == "knowledge.update":
                eid = str(cmd.get("id", ""))
                entry = store.update(
                    eid,
                    title=cmd.get("title") if "title" in cmd else None,
                    content=cmd.get("content") if "content" in cmd else None,
                    kind=cmd.get("kind") if "kind" in cmd else None,
                    tags=cmd.get("tags") if "tags" in cmd else None,
                    importance=cmd.get("importance") if "importance" in cmd else None,
                    pinned=bool(cmd.get("pinned")) if "pinned" in cmd else None)
                ack["id"] = entry["id"]
                ack["message"] = f"已更新「{entry['title']}」"
            elif typ == "knowledge.delete":
                eid = str(cmd.get("id", ""))
                if not store.delete(eid):
                    raise KnowledgeError("条目不存在或已被删除")
                ack["id"] = eid
                ack["message"] = "已删除条目及其关系"
            elif typ == "knowledge.link":
                edge = store.link(str(cmd.get("source", "")), str(cmd.get("target", "")),
                                  str(cmd.get("relation", "related") or "related"),
                                  float(cmd.get("weight", 1.0) or 1.0))
                ack["edge_id"] = edge["id"]
                ack["message"] = "已建立关系"
            elif typ == "knowledge.unlink":
                removed = store.unlink(str(cmd.get("edge_id", "")),
                                       source=str(cmd.get("source", "")),
                                       target=str(cmd.get("target", "")))
                ack["removed"] = removed
                ack["message"] = "已删除关系" if removed else "关系不存在"
            elif typ == "knowledge.import":
                text = str(cmd.get("text", "") or "").replace("\r\n", "\n").strip()
                if not text:
                    raise KnowledgeError("导入内容不能为空")
                tags = cmd.get("tags", "")
                kind = str(cmd.get("kind", "note") or "note")
                target_scope = scope or "global"
                chunks: list[tuple[str, str]] = []
                lines = text.split("\n")
                if any(re.match(r"^#{1,3}\s+\S", ln) for ln in lines):
                    cur_title, cur_body = "", []
                    for ln in lines:
                        m = re.match(r"^#{1,3}\s+(.+)$", ln.strip())
                        if m:
                            if cur_title or cur_body:
                                chunks.append((cur_title or _first_line(cur_body), "\n".join(cur_body).strip()))
                            cur_title, cur_body = m.group(1).strip(), []
                        else:
                            cur_body.append(ln)
                    if cur_title or cur_body:
                        chunks.append((cur_title or _first_line(cur_body), "\n".join(cur_body).strip()))
                else:
                    for para in re.split(r"\n\s*\n", text):
                        para = para.strip()
                        if para:
                            chunks.append((_first_line(para.split("\n"))[:60], para))
                created: list[str] = []
                updated: list[str] = []
                for title, body in [(t, b) for t, b in chunks if t.strip()][:200]:
                    try:
                        clean_title, clean_body = title.strip(), body.strip()
                        res = store.merge_or_add(
                            clean_title, clean_body, kind=kind, tags=tags,
                            scope=target_scope, source="import",
                            importance=cmd.get("importance", 3), reason="导入合并")
                        action = res.get("action")
                        eid = res["entry"]["id"]
                        if action == "saved":
                            created.append(eid)
                        elif action in ("updated", "merged"):
                            updated.append(eid)
                    except KnowledgeError:
                        continue
                if not created and not updated:
                    if chunks:
                        raise KnowledgeError("这些内容已经导入过，没有新增或更新条目")
                    raise KnowledgeError("没有可导入的内容")
                ack["imported"] = len(created)
                ack["updated"] = len(updated)
                ack["ids"] = created + updated
                message = f"已导入 {len(created)} 条知识"
                if updated:
                    message += f"，更新 {len(updated)} 条已有知识"
                ack["message"] = message
            elif typ == "knowledge.inbox_accept":
                cid = str(cmd.get("id", ""))
                res = store.accept_candidate(cid)
                if res is None:
                    raise KnowledgeError("候选不存在或已被处理")
                entry = res["entry"]
                ack["id"] = entry["id"]
                ack["created"] = bool(res.get("created"))
                ack["updated"] = bool(res.get("updated"))
                ack["message"] = (f"已保留「{entry['title']}」到知识库" if res.get("created")
                                  else (f"已更新已有条目「{entry['title']}」" if res.get("updated")
                                        else f"「{entry['title']}」已存在，已合并处理"))
            elif typ == "knowledge.inbox_dismiss":
                cid = str(cmd.get("id", ""))
                if not store.dismiss_candidate(cid):
                    raise KnowledgeError("候选不存在或已被处理")
                ack["id"] = cid
                ack["message"] = "已丢弃该候选"
            elif typ == "knowledge.inbox_accept_all":
                result = store.accept_all_candidates(scope)
                ack["accepted"] = result["accepted"]
                ack["created"] = result["created"]
                ack["merged"] = result["merged"]
                if result["accepted"]:
                    msg = f"已保留 {result['accepted']} 条候选"
                    if result["merged"]:
                        msg += f"（其中 {result['merged']} 条与已有条目合并）"
                else:
                    msg = "没有待确认的候选"
                ack["message"] = msg
            elif typ == "knowledge.backfill_facts":
                facts: dict[str, Any] = {}
                try:
                    agent = getattr(self, "agent", None)
                    ctx = getattr(agent, "context", None) if agent is not None else None
                    if ctx is not None:
                        facts = dict(ctx.list_all() or {})
                except Exception as exc:  # noqa: BLE001
                    _log(f"personal facts load failed: {exc}")
                if not facts:
                    ack["imported"] = 0
                    ack["skipped"] = 0
                    ack["message"] = "还没有可回填的个人事实"
                else:
                    result = store.import_personal_facts(facts, scope=scope or "global")
                    ack["imported"] = result["imported"]
                    ack["updated"] = result.get("updated", 0)
                    ack["skipped"] = result["skipped"]
                    ack["ids"] = result["ids"]
                    if result["imported"] or ack["updated"]:
                        parts = []
                        if result["imported"]:
                            parts.append(f"回填 {result['imported']} 条")
                        if ack["updated"]:
                            parts.append(f"更新 {ack['updated']} 条已有事实")
                        msg = "已从个人事实" + "，".join(parts)
                        if result["skipped"]:
                            msg += f"（跳过 {result['skipped']} 条未变化/空值）"
                    else:
                        msg = f"个人事实已全部在知识库中（跳过 {result['skipped']} 条）"
                    ack["message"] = msg
            else:
                await self.send(error("knowledge", f"unknown knowledge command: {typ}"))
                return
        except (KnowledgeError, ValueError) as exc:
            await self.send(error("knowledge", str(exc)))
            await self._push_knowledge_state(scope)
            return
        except Exception as exc:  # noqa: BLE001
            _log(f"knowledge command failed: {exc}")
            await self.send(error("knowledge", f"操作失败：{exc}"))
            return
        await self.send({"v": PROTOCOL_VERSION, "type": "knowledge.ack", **ack})
        await self._push_knowledge_state(scope)
        if typ == "knowledge.revise" and cmd.get("facts"):
            await self._push_snapshot()

    async def _handle_chat_admin(self, typ: str, cmd: dict[str, Any]) -> None:
        """通讯页会话管理：建群/拉人/移出/改名/删除/清历史/打开外部智能体单聊。"""
        target = str(cmd.get("target", ""))
        prefix = self.EXTERNAL_PEER_PREFIX
        opened = ""
        ok, message = True, ""
        try:
            group = next((g for g in self.channel.groups() if g.id == target), None)
            if typ == "chat.new_group":
                name = str(cmd.get("name", "")).strip()
                if not name:
                    ok, message = False, "群名称不能为空"
                else:
                    members = cmd.get("members")
                    peer_ids = ([str(m) for m in members if str(m) in self.channel.peers]
                                if isinstance(members, list) else [])
                    opened = self.channel.create_group(name, peer_ids).id
            elif typ == "chat.open_external":
                ref = str(cmd.get("id") or cmd.get("name") or "")
                agent_id, adapter = self._find_agent_adapter(ref)
                if adapter is None:
                    ok, message = False, "未找到该外部智能体"
                elif not bool(getattr(adapter, "enabled", True)):
                    ok, message = False, "该外部智能体已停用，请先启用"
                else:
                    opened = self._register_external(agent_id)
                    if not opened:
                        ok, message = False, "打开单聊失败"
            elif typ in ("chat.add_member", "chat.add_external"):
                ref = str(cmd.get("peer_id") or cmd.get("id") or cmd.get("name") or "")
                if group is None:
                    ok, message = False, "请先选择一个群"
                elif not ref:
                    ok, message = False, "缺少成员"
                else:
                    pid = ref if ref in self.channel.peers else self._register_external(ref)
                    if not pid:
                        ok, message = False, "找不到该外部智能体"
                    elif not self.channel.add_member(group.id, pid):
                        ok, message = False, "该成员已在群里"
            elif typ == "chat.group_remove":
                peer_id = str(cmd.get("peer_id", ""))
                if group is None:
                    ok, message = False, "请先选择一个群"
                elif not self.channel.remove_member(group.id, peer_id):
                    ok, message = False, "该成员不在群里"
            elif typ == "chat.rename":
                name = str(cmd.get("name", "")).strip()
                if not name:
                    ok, message = False, "名称不能为空"
                elif group is not None:
                    if not self.channel.rename_group(target, name):
                        ok, message = False, "重命名失败"
                elif target in self.channel.peers and target.startswith(prefix):
                    agent_id = target[len(prefix):]
                    hub = getattr(self, "agent_hub", None)
                    if hub is None:
                        ok, message = False, "外部智能体模块未加载"
                    else:
                        from yoai.adapters import AgentConfigError
                        try:
                            if hub.store.get_custom(agent_id) is not None:
                                await asyncio.to_thread(hub.update_custom, agent_id, {"name": name})
                            else:
                                await asyncio.to_thread(hub.rename_builtin, agent_id, name)
                            self._sync_external_peers()
                        except AgentConfigError as exc:
                            ok, message = False, str(exc)
                else:
                    ok, message = False, "会话不存在"
            elif typ == "chat.delete":
                if not target:
                    ok, message = False, "缺少会话"
                else:
                    task = self.chat_tasks.pop(target, None)
                    if task is not None and not task.done():
                        task.cancel()
                    await self._cancel_target_comms_tasks(target)
                    kind = self.channel.delete_conversation(target)
                    if not kind:
                        ok, message = False, "会话不存在"
            elif typ == "chat.clear_history":
                if not target:
                    ok, message = False, "缺少会话"
                else:
                    count = self.channel.clear_history(target)
                    message = f"已清空 {count} 条消息"
        except Exception as exc:  # noqa: BLE001
            ok, message = False, f"{type(exc).__name__}: {exc}"
        if (not ok) or message:
            await self.send(chat_ack(command=typ, ok=ok,
                                     message=message or ("完成" if ok else "操作失败"),
                                     target=opened or target))
        await self._push_chat_state(opened_target=opened)

    async def _handle_chat_agents(self, typ: str, cmd: dict[str, Any]) -> None:
        """外部智能体管理：新建/编辑/删除/启停/测试/恢复内置。"""
        from yoai.adapters import AgentConfigError
        hub = getattr(self, "agent_hub", None)
        prefix = self.EXTERNAL_PEER_PREFIX
        aid = str(cmd.get("id") or "")
        ack_target = aid
        ok, message = True, ""
        if hub is None:
            ok, message = False, "外部智能体模块未加载"
        else:
            try:
                if typ == "chat.agent_save":
                    payload = {k: cmd[k] for k in ("name", "kind", "timeout_s", "enabled", "cli", "openai", "bridge")
                               if k in cmd}
                    if aid:
                        if hub.store.get_custom(aid) is None:
                            raise AgentConfigError("只能编辑自定义智能体（内置项请用重命名）")
                        item = await asyncio.to_thread(hub.update_custom, aid, payload)
                        message = f"已保存：{item['name']}"
                    else:
                        item = await asyncio.to_thread(hub.create_custom, payload)
                        ack_target = str(item["id"])
                        message = f"已新建：{item['name']}"
                    self._sync_external_peers()
                elif typ == "chat.agent_delete":
                    if not aid:
                        raise AgentConfigError("缺少要删除的智能体")
                    if hub.store.get_custom(aid) is not None:
                        name = (hub.store.get_custom(aid) or {}).get("name", aid)
                        self.channel.delete_conversation(f"{prefix}{aid}")
                        for group in self.channel.groups():
                            if f"{prefix}{aid}" in group.members:
                                self.channel.remove_member(group.id, f"{prefix}{aid}")
                        await asyncio.to_thread(hub.delete, aid)
                        message = f"已删除：{name}"
                    else:
                        await asyncio.to_thread(hub.delete, aid)
                        self._drop_external_peer(f"{prefix}{aid}", purge_history=False)
                        message = "已从列表移除（内置项可在「恢复内置」找回）"
                    self._sync_external_peers()
                elif typ == "chat.agent_test":
                    if not aid:
                        raise AgentConfigError("缺少要测试的智能体")
                    ok, message = await asyncio.to_thread(hub.test, aid)
                elif typ == "chat.agent_rename":
                    new_name = str(cmd.get("name", "")).strip()
                    if not aid:
                        raise AgentConfigError("缺少智能体")
                    if not new_name:
                        raise AgentConfigError("名称不能为空")
                    if hub.store.get_custom(aid) is not None:
                        await asyncio.to_thread(hub.update_custom, aid, {"name": new_name})
                    else:
                        await asyncio.to_thread(hub.rename_builtin, aid, new_name)
                    self._sync_external_peers()
                    message = f"已重命名为：{new_name}"
                elif typ == "chat.agent_toggle":
                    enabled = bool(cmd.get("enabled", True))
                    if not aid:
                        raise AgentConfigError("缺少智能体")
                    if hub.store.get_custom(aid) is not None:
                        await asyncio.to_thread(hub.update_custom, aid, {"enabled": enabled})
                    else:
                        await asyncio.to_thread(hub.set_builtin_enabled, aid, enabled)
                    self._sync_external_peers()
                    message = "已启用" if enabled else "已停用"
                elif typ == "chat.builtins_restore":
                    count = await asyncio.to_thread(hub.restore_builtins)
                    self._sync_external_peers()
                    message = f"已恢复 {count} 个内置智能体" if count else "没有需要恢复的内置智能体"
            except AgentConfigError as exc:
                ok, message = False, str(exc)
            except Exception as exc:  # noqa: BLE001
                ok, message = False, f"{type(exc).__name__}: {exc}"
        await self.send(chat_ack(command=typ, ok=ok,
                                 message=message or ("完成" if ok else "操作失败"),
                                 target=ack_target))
        await self._push_chat_state()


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


async def amain() -> None:
    rt = Runtime()
    if hasattr(rt, "_ensure_bridge_poller"):
        rt._ensure_bridge_poller()
    queue: asyncio.Queue = asyncio.Queue()
    _stdin_commands(rt, queue)   # 启动 daemon 读线程（非协程，不需要 create_task）
    try:
        while True:
            cmd = await queue.get()
            if cmd.get("type") == "__eof__":
                break
            if not await rt.handle(cmd):
                break
    finally:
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
