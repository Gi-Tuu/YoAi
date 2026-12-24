"""会话运行轨迹持久化（UI 回放专用，不进模型上下文）。

两类数据源：
1. 新运行的完整事件流：`sessions/run_traces/<session_id>.jsonl`，每轮一条记录，
   保存 ProcessPanel 所需的事件列表、结束状态（done/failed/cancelled/timeout）与用时。
2. 存量老轮次重建：对没有新轨迹文件的旧 run，用 `runs/usage.jsonl`（每轮状态/耗时/run_id）
   与 `audit/security.jsonl`（每次 tool_call 工具名/参数与 tool_result 状态）按 run_id 合成，
   让升级前的老对话重启后同样能回放「执行过程」与「执行状态」。
"""
from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

MAX_RUN_RECORDS = 300
MAX_EVENTS_PER_RUN = 120
MAX_TEXT_CHARS = 600


def _trim_value(value: Any, *, depth: int = 0) -> Any:
    if isinstance(value, str):
        return value if len(value) <= MAX_TEXT_CHARS else value[:MAX_TEXT_CHARS] + "…"
    if depth >= 3:
        if isinstance(value, (dict, list)):
            return str(value)[:MAX_TEXT_CHARS]
        return value if isinstance(value, (int, float, bool)) or value is None else str(value)[:120]
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for i, (k, v) in enumerate(value.items()):
            if i >= 20:
                break
            key = str(k)
            if any(s in key.lower() for s in ("api_key", "authorization", "password", "secret")):
                continue
            out[key] = _trim_value(v, depth=depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        return [_trim_value(v, depth=depth + 1) for v in list(value)[:15]]
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return str(value)[:200]


def trim_event_data(data: Any) -> dict[str, Any]:
    """裁剪单条过程事件的 data，去掉超大正文与敏感键，避免 jsonl 膨胀。"""
    if not isinstance(data, dict):
        return {}
    out = _trim_value(data)
    if not isinstance(out, dict):
        return {}
    # 事件内嵌套的大字段（如 result/preview）单独再压一次长度
    for k in ("result", "preview", "output", "content", "arguments"):
        v = out.get(k)
        if isinstance(v, str) and len(v) > MAX_TEXT_CHARS:
            out[k] = v[:MAX_TEXT_CHARS] + "…"
        elif isinstance(v, (dict, list)) and k in ("result", "output", "content"):
            s = json.dumps(v, ensure_ascii=False)
            if len(s) > MAX_TEXT_CHARS:
                out[k] = s[:MAX_TEXT_CHARS] + "…"
    return out


def _parse_epoch(raw: Any, *, naive_utc: bool = False) -> float | None:
    s = str(raw or "").strip()
    if not s:
        return None
    try:
        iso = s.replace(" ", "T", 1).replace("Z", "+00:00")
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            tz = timezone.utc if naive_utc else datetime.now().astimezone().tzinfo
            dt = dt.replace(tzinfo=tz)
        return dt.timestamp()
    except ValueError:
        return None


def _parse_args(raw: Any) -> Any:
    if isinstance(raw, dict):
        return _trim_value(raw)
    if isinstance(raw, str):
        s = raw.strip()
        if s.startswith("{") or s.startswith("["):
            # Python repr（单引号）与 JSON 字符串都尽量解析，失败则原样返回字符串
            try:
                return _trim_value(json.loads(s))
            except Exception:  # noqa: BLE001
                pass
        return s[:MAX_TEXT_CHARS]
    return _trim_value(raw)


def events_from_audit(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """把 audit/security.jsonl 中同一 run_id 的记录转成 ProcessPanel 兼容事件。"""
    events: list[dict[str, Any]] = []
    base_ms: int | None = None
    for row in rows:
        ep = _parse_epoch(row.get("ts"))
        if ep is not None and base_ms is None:
            base_ms = int(ep * 1000)
        at_ms = int(ep * 1000) if ep is not None else (base_ms or 0)
        name = str(row.get("event") or "")
        tool = str(row.get("tool") or "")
        if name == "tool_call":
            events.append({
                "seq": len(events) + 1, "name": "tool_call", "at": at_ms,
                "data": {"tool": tool, "arguments": _parse_args(row.get("args"))},
            })
        elif name == "tool_result":
            st = str(row.get("status") or "ok")
            events.append({
                "seq": len(events) + 1, "name": "tool_result", "at": at_ms,
                "data": {"tool": tool, "ok": st in ("ok", "success", "done"), "result": f"状态：{st}"},
            })
    return events[:MAX_EVENTS_PER_RUN]


class RunTraceStore:
    """按会话追加/读取运行轨迹；损坏行自动跳过。"""

    def __init__(self, data_dir: str | Path) -> None:
        self.data_dir = Path(data_dir)
        self.dir = self.data_dir / "sessions" / "run_traces"
        self._lock = threading.Lock()
        self._audit_cache: tuple[int, int, dict[str, list[dict[str, Any]]]] | None = None

    def _path(self, session_id: str) -> Path:
        safe = "".join(c for c in str(session_id) if c.isalnum() or c in "-_")
        return self.dir / f"{safe}.jsonl"

    def append(
        self, *, session_id: str, run_id: str, status: str, duration_ms: int,
        events: list[dict[str, Any]], user_input: str = "",
        user_index: int | None = None, at: str | None = None,
    ) -> None:
        if not session_id or not run_id:
            return
        record = {
            "run_id": str(run_id),
            "session_id": str(session_id),
            "at": at or datetime.now().astimezone().isoformat(timespec="seconds"),
            "status": str(status or "done"),
            "duration_ms": max(0, int(duration_ms)),
            "events": list(events or [])[:MAX_EVENTS_PER_RUN],
            "input": str(user_input or "")[:200],
        }
        if user_index is not None and int(user_index) >= 0:
            record["user_index"] = int(user_index)
        try:
            with self._lock:
                self.dir.mkdir(parents=True, exist_ok=True)
                path = self._path(session_id)
                with path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(record, ensure_ascii=False) + "\n")
                self._trim(path)
        except OSError:
            pass

    def _trim(self, path: Path) -> None:
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
            if len(lines) > MAX_RUN_RECORDS:
                path.write_text("\n".join(lines[-MAX_RUN_RECORDS:]) + "\n", encoding="utf-8")
        except OSError:
            pass

    def load(self, session_id: str) -> list[dict[str, Any]]:
        path = self._path(session_id)
        if not path.exists():
            return []
        out: list[dict[str, Any]] = []
        try:
            with self._lock:
                raw = path.read_text(encoding="utf-8")
        except OSError:
            return []
        for line in raw.splitlines():
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if isinstance(obj, dict) and obj.get("run_id"):
                out.append(obj)
        return out

    def _audit_by_run(self) -> dict[str, list[dict[str, Any]]]:
        """读取工具审计日志（带文件 mtime/size 缓存，避免每次快照重扫）。"""
        p = self.data_dir / "audit" / "security.jsonl"
        try:
            st = p.stat()
            sig = (int(st.st_mtime_ns), int(st.st_size))
        except OSError:
            return {}
        if self._audit_cache and self._audit_cache[0] == sig[0] and self._audit_cache[1] == sig[1]:
            return self._audit_cache[2]
        grouped: dict[str, list[dict[str, Any]]] = {}
        try:
            with p.open("r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line or ("tool_call" not in line and "tool_result" not in line):
                        continue
                    try:
                        obj = json.loads(line)
                    except ValueError:
                        continue
                    rid = str(obj.get("run_id") or "")
                    if rid and obj.get("event") in ("tool_call", "tool_result"):
                        grouped.setdefault(rid, []).append(obj)
        except OSError:
            return {}
        self._audit_cache = (sig[0], sig[1], grouped)
        return grouped

    def _legacy_from_usage(self, session_id: str) -> list[dict[str, Any]]:
        p = self.data_dir / "runs" / "usage.jsonl"
        if not p.exists():
            return []
        try:
            raw = p.read_text(encoding="utf-8")
        except OSError:
            return []
        usage_rows: list[dict[str, Any]] = []
        for line in raw.splitlines():
            if str(session_id) not in line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if isinstance(obj, dict) and obj.get("run_id") and obj.get("session_id") == session_id:
                usage_rows.append(obj)
        audit_map = self._audit_by_run()
        out: list[dict[str, Any]] = []
        for row in usage_rows:
            rid = str(row["run_id"])
            ep = _parse_epoch(row.get("ts"))
            local_iso = (
                datetime.fromtimestamp(ep).astimezone().isoformat(timespec="seconds")
                if ep is not None else datetime.now().astimezone().isoformat(timespec="seconds")
            )
            st = str(row.get("status") or "done")
            out.append({
                "run_id": rid,
                "session_id": str(session_id),
                "at": local_iso,
                "status": st,
                "duration_ms": max(0, int(row.get("duration_ms") or 0)),
                "events": events_from_audit(audit_map.get(rid, [])),
                "input": "",
                "legacy": True,
            })
        return out

    def merged_traces(self, session_id: str) -> list[dict[str, Any]]:
        """合并新轨迹与旧用量/审计重建轨迹（同 run_id 以新轨迹为准），按时间升序返回。"""
        by_id: dict[str, dict[str, Any]] = {}
        for tr in self._legacy_from_usage(session_id):
            by_id[str(tr["run_id"])] = tr
        for tr in self.load(session_id):
            by_id[str(tr["run_id"])] = tr
        rows = list(by_id.values())
        rows.sort(key=lambda r: (_parse_epoch(r.get("at")) or 0.0))
        return rows


def match_traces_to_history(
    traces: list[dict[str, Any]],
    entries: list[tuple[str, float | None]],
) -> dict[int, dict[str, Any]]:
    """把运行轨迹映射到全量历史里对应的 assistant 原始下标。

    entries 为 [(role, utc_epoch)]，与底层 store 全量顺序一一对应。
    优先使用新轨迹记录的 user_index 定位提问；老轨迹用结束时间向前找最近 user。
    同一提问下的 assistant（含已隐藏的报错行）中，选不晚于 run 结束 +15s 且未被占用的那条。
    """
    user_positions = [i for i, (role, _) in enumerate(entries) if role == "user"]
    used_assistant: set[int] = set()
    out: dict[int, dict[str, Any]] = {}
    for tr in traces:
        tr_ep = _parse_epoch(tr.get("at"))
        u_idx: int | None = None
        ui = tr.get("user_index")
        if ui is not None:
            try:
                ui_i = int(ui)
                if 0 <= ui_i < len(entries) and entries[ui_i][0] == "user":
                    u_idx = ui_i
            except (TypeError, ValueError):
                pass
        if u_idx is None:
            candidates = [
                i for i in user_positions
                if tr_ep is not None and entries[i][1] is not None and entries[i][1] <= tr_ep + 3
            ]
            if candidates:
                u_idx = candidates[-1]
            elif user_positions:
                u_idx = user_positions[0]
        if u_idx is None:
            continue
        # 严格限定在本提问到下一条提问之间，避免跨轮抢占后续 assistant
        next_u = next((i for i in user_positions if i > u_idx), len(entries))
        after_turn = [
            i for i in range(u_idx + 1, next_u)
            if entries[i][0] == "assistant" and i not in used_assistant
        ]
        if after_turn:
            within = [
                i for i in after_turn
                if tr_ep is not None and entries[i][1] is not None and entries[i][1] <= tr_ep + 15
            ]
            a_idx = (within[-1] if within else after_turn[-1])
        else:
            after = [
                i for i in range(u_idx + 1, len(entries))
                if entries[i][0] == "assistant" and i not in used_assistant
            ]
            if not after:
                continue
            a_idx = after[0]
        used_assistant.add(a_idx)
        out[a_idx] = tr
    return out
