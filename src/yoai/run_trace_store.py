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
import os
import tempfile
import threading
from bisect import bisect_right
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _file_sig(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return (int(st.st_mtime_ns), int(st.st_size))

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
        self._lock = threading.RLock()
        self._audit_cache: tuple[int, int, dict[str, list[dict[str, Any]]]] | None = None
        self._trace_cache: dict[str, tuple[tuple[int, int], list[dict[str, Any]]]] = {}
        self._usage_cache: tuple[tuple[int, int], dict[Any, list[dict[str, Any]]]] | None = None
        self._legacy_cache: dict[str, tuple[tuple, list[dict[str, Any]]]] = {}
        self._merged_cache: dict[str, tuple[tuple, list[dict[str, Any]]]] = {}
        self._line_counts: dict[str, int] = {}

    @staticmethod
    def _bounded_put(cache: dict, key: Any, value: Any, limit: int = 64) -> None:
        cache[key] = value
        while len(cache) > limit:
            cache.pop(next(iter(cache)))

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
                key = str(path)
                known = self._line_counts.get(key)
                if known is not None and known + 1 <= MAX_RUN_RECORDS:
                    # 未达上限且已知行数：直接追加即可，避免每写一轮就把整份轨迹读一遍
                    self._line_counts[key] = known + 1
                else:
                    self._trim(path)
        except OSError:
            pass

    def _trim(self, path: Path) -> None:
        try:
            with self._lock:
                lines = path.read_text(encoding="utf-8").splitlines()
                if len(lines) > MAX_RUN_RECORDS:
                    # 原子替换：防止裁剪中途崩溃把整份轨迹文件写成半截
                    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".yoai-trace-", suffix=".tmp")
                    try:
                        with os.fdopen(fd, "w", encoding="utf-8") as fh:
                            fh.write("\n".join(lines[-MAX_RUN_RECORDS:]) + "\n")
                            fh.flush()
                        os.replace(tmp, path)
                    finally:
                        if os.path.exists(tmp):
                            os.unlink(tmp)
                self._line_counts[str(path)] = min(len(lines), MAX_RUN_RECORDS)
        except OSError:
            pass

    def load(self, session_id: str) -> list[dict[str, Any]]:
        path = self._path(session_id)
        key = str(path)
        sig = _file_sig(path)
        if sig is None:
            return []
        with self._lock:
            hit = self._trace_cache.get(key)
            if hit is not None and hit[0] == sig:
                return [dict(x) for x in hit[1]]
            try:
                raw = path.read_text(encoding="utf-8")
            except OSError:
                return []
        out: list[dict[str, Any]] = []
        for line in raw.splitlines():
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if isinstance(obj, dict) and obj.get("run_id"):
                out.append(obj)
        with self._lock:
            if _file_sig(path) == sig:
                self._bounded_put(self._trace_cache, key, (sig, out))
        return [dict(x) for x in out]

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

    def _usage_by_session(self, sig: tuple[int, int]) -> dict[Any, list[dict[str, Any]]] | None:
        """按文件 (mtime, size) 缓存 usage.jsonl 并按 session_id 分组，避免每次快照逐行重扫全文件。"""
        with self._lock:
            if self._usage_cache is not None and self._usage_cache[0] == sig:
                return self._usage_cache[1]
        p = self.data_dir / "runs" / "usage.jsonl"
        try:
            raw = p.read_text(encoding="utf-8")
        except OSError:
            return None
        grouped: dict[Any, list[dict[str, Any]]] = {}
        for line in raw.splitlines():
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if isinstance(obj, dict) and obj.get("run_id"):
                sid = obj.get("session_id")
                if isinstance(sid, (str, int)):
                    grouped.setdefault(sid, []).append(obj)
        with self._lock:
            if _file_sig(p) == sig:
                self._usage_cache = (sig, grouped)
        return grouped

    def _legacy_from_usage(self, session_id: str) -> list[dict[str, Any]]:
        p = self.data_dir / "runs" / "usage.jsonl"
        usig = _file_sig(p)
        if usig is None:
            return []
        audit_path = self.data_dir / "audit" / "security.jsonl"
        asig = _file_sig(audit_path) or (0, 0)
        ckey = str(session_id)
        with self._lock:
            hit = self._legacy_cache.get(ckey)
            if hit is not None and hit[0] == (usig, asig):
                return [dict(r) for r in hit[1]]
        grouped = self._usage_by_session(usig)
        if grouped is None:
            return []
        try:
            usage_rows = grouped.get(session_id, [])
        except TypeError:
            usage_rows = []
        audit_map = self._audit_by_run()
        out: list[dict[str, Any]] = []
        for row in usage_rows:
            if row.get("session_id") != session_id:
                continue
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
        with self._lock:
            self._bounded_put(self._legacy_cache, ckey, ((usig, asig), out))
        return [dict(r) for r in out]

    def merged_traces(self, session_id: str) -> list[dict[str, Any]]:
        """合并新轨迹与旧用量/审计重建轨迹（同 run_id 以新轨迹为准），按时间升序返回。"""
        usig = _file_sig(self.data_dir / "runs" / "usage.jsonl") or (0, 0)
        asig = _file_sig(self.data_dir / "audit" / "security.jsonl") or (0, 0)
        tsig = _file_sig(self._path(session_id)) or (0, 0)
        csig = (usig, asig, tsig)
        with self._lock:
            hit = self._merged_cache.get(session_id)
            if hit is not None and hit[0] == csig:
                return [dict(r) for r in hit[1]]
        by_id: dict[str, dict[str, Any]] = {}
        for tr in self._legacy_from_usage(session_id):
            by_id[str(tr["run_id"])] = tr
        for tr in self.load(session_id):
            by_id[str(tr["run_id"])] = tr
        rows = list(by_id.values())
        rows.sort(key=lambda r: (_parse_epoch(r.get("at")) or 0.0))
        with self._lock:
            self._bounded_put(self._merged_cache, session_id, (csig, rows))
        return [dict(r) for r in rows]


def match_traces_to_history(
    traces: list[dict[str, Any]],
    entries: list[tuple[str, float | None]],
) -> dict[int, dict[str, Any]]:
    """把运行轨迹映射到全量历史里对应的 assistant 原始下标。

    entries 为 [(role, utc_epoch)]，与底层 store 全量顺序一一对应。
    优先使用新轨迹记录的 user_index 定位提问；老轨迹用结束时间向前找最近 user。
    同一提问下的 assistant（含已隐藏的报错行）中，选不晚于 run 结束 +15s 且未被占用的那条。
    """
    n = len(entries)
    user_positions = [i for i, (role, _) in enumerate(entries) if role == "user"]
    # 预建索引（各只扫一遍 entries）：消除「每条轨迹都全表扫 user/assistant」的 O(T×N) 退化
    next_user_arr = [n] * (n + 1)
    nxt = n
    for i in range(n - 1, -1, -1):
        next_user_arr[i] = nxt
        if entries[i][0] == "user":
            nxt = i
    seg_assistants: dict[int, list[int]] = {}
    all_assistants: list[int] = []
    for k, up in enumerate(user_positions):
        end = user_positions[k + 1] if k + 1 < len(user_positions) else n
        seg_assistants[up] = [i for i in range(up + 1, end) if entries[i][0] == "assistant"]
    for i, (role, _) in enumerate(entries):
        if role == "assistant":
            all_assistants.append(i)

    # user 时间戳若非降序（正常时序），用二分找最后一个 <= tr_ep+3 的 user；乱序则回退原线性筛选
    mono_u_pos: list[int] = []
    mono_u_ep: list[float] = []
    mono_ok = True
    prev_ep: float | None = None
    for up in user_positions:
        ep = entries[up][1]
        if ep is None:
            continue
        if prev_ep is not None and ep < prev_ep:
            mono_ok = False
            break
        prev_ep = ep
        mono_u_pos.append(up)
        mono_u_ep.append(ep)

    used_assistant: set[int] = set()
    out: dict[int, dict[str, Any]] = {}
    for tr in traces:
        tr_ep = _parse_epoch(tr.get("at"))
        u_idx: int | None = None
        ui = tr.get("user_index")
        if ui is not None:
            try:
                ui_i = int(ui)
                if 0 <= ui_i < n and entries[ui_i][0] == "user":
                    u_idx = ui_i
            except (TypeError, ValueError):
                pass
        if u_idx is None:
            if tr_ep is not None and mono_ok:
                j = bisect_right(mono_u_ep, tr_ep + 3) - 1
                if j >= 0:
                    u_idx = mono_u_pos[j]
            else:
                candidates = [
                    i for i in user_positions
                    if tr_ep is not None and entries[i][1] is not None and entries[i][1] <= tr_ep + 3
                ]
                if candidates:
                    u_idx = candidates[-1]
            if u_idx is None and user_positions:
                u_idx = user_positions[0]
        if u_idx is None:
            continue
        # 严格限定在本提问到下一条提问之间，避免跨轮抢占后续 assistant
        seg_all = seg_assistants.get(u_idx, [])
        after_turn = [i for i in seg_all if i not in used_assistant]
        if after_turn:
            within = [
                i for i in after_turn
                if tr_ep is not None and entries[i][1] is not None and entries[i][1] <= tr_ep + 15
            ]
            a_idx = (within[-1] if within else after_turn[-1])
        else:
            start = bisect_right(all_assistants, u_idx)
            a_idx = -1
            for j in range(start, len(all_assistants)):
                cand = all_assistants[j]
                if cand not in used_assistant:
                    a_idx = cand
                    break
            if a_idx < 0:
                continue
        used_assistant.add(a_idx)
        out[a_idx] = tr
    return out
