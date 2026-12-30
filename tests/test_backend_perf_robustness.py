"""后端性能与健壮性优化的回归测试（纯后端内部，不改前端契约）。

覆盖：
- ContextGovernor 增量预算记账与原语义一致、不改入参；
- RunTraceStore / ThinkingStore 的 mtime+size 缓存外部改动自动失效、返回副本不污染缓存、原子裁剪；
- match_traces_to_history 在乱序/None 时间戳/越界 user_index 下与原参考实现逐条一致；
- FileChangeStore 未超上限增量追加、超上限裁剪、外部写入失效、撤销过滤；
- SessionManager.history_timestamps 缓存与 SQLite 增量写入一致、history_len 精确；
- ChatStore 多线程并发写入不丢消息、id 索引与首条匹配语义一致。
"""
from __future__ import annotations

import asyncio
import json
import random
import threading
from pathlib import Path

from yai_core.memory import SqliteStore
from yai_core.types import ChatMessage

from yoai.chat.models import Message
from yoai.chat.store import ChatStore
from yoai.context_governor import ContextGovernor
from yoai.file_changes import FileChangeStore
from yoai.run_trace_store import MAX_RUN_RECORDS, RunTraceStore, match_traces_to_history
from yoai.session import SessionManager
from yoai.thinking_store import MAX_RECORDS as THINK_MAX_RECORDS
from yoai.thinking_store import ThinkingStore


def test_governor_tight_budget_exact_and_input_untouched(tmp_path):
    msgs = [{"role": "system", "content": "sys " * 40}]
    for r in range(40):
        msgs.append({"role": "user", "content": f"问题 {r} " + "详细分析 " * 30})
        msgs.append({
            "role": "assistant",
            "content": "旧报告结论。" * 80,
            "tool_calls": [{
                "id": f"c{r}", "type": "function",
                "function": {"name": "shell_run", "arguments": json.dumps({"cmd": "pytest " + "x" * 400})},
            }],
        })
        msgs.append({
            "role": "tool", "tool_call_id": f"c{r}", "name": "shell_run",
            "content": "<tool_output>" + ("line ok passed 正常\n" * 120) + "</tool_output>",
        })
    snapshot_in = json.dumps(msgs, ensure_ascii=False, sort_keys=True)
    gov = ContextGovernor(
        model_name="test", max_tokens=5000, slim_v2=True, artifact_dir=tmp_path,
    )
    out1, st1 = gov.govern(msgs, tools=None)
    out2, st2 = gov.govern(msgs, tools=None)
    assert json.dumps(out1, ensure_ascii=False, sort_keys=True) == json.dumps(out2, ensure_ascii=False, sort_keys=True)
    assert st1 == st2
    assert st1["changed"] is True and st1["over_budget"] is False
    assert st1["final_tokens"] <= 5000 + st1.get("tools_tokens", 0)
    assert json.dumps(msgs, ensure_ascii=False, sort_keys=True) == snapshot_in  # 入参未被修改


def test_run_trace_cache_invalidation_copy_and_atomic_trim(tmp_path):
    store = RunTraceStore(tmp_path)
    for i in range(MAX_RUN_RECORDS + 15):
        store.append(session_id="s1", run_id=f"r{i}", status="done", duration_ms=10,
                     events=[{"seq": 1, "name": "tool_call", "data": {"tool": "x", "i": i}}],
                     user_index=i)
    loaded = store.load("s1")
    assert len(loaded) == MAX_RUN_RECORDS
    assert loaded[0]["run_id"] == "r15" and loaded[-1]["run_id"] == f"r{MAX_RUN_RECORDS + 14}"
    assert not list((tmp_path / "sessions" / "run_traces").glob("*.tmp"))

    # 返回副本：改顶层字段不污染下次读取
    loaded[0]["status"] = "MUTATED"
    assert store.load("s1")[0]["status"] == "done"

    # 外部直接追加（不经 store.append）：文件签名变化后缓存自动失效
    p = tmp_path / "sessions" / "run_traces" / "s1.jsonl"
    with p.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"run_id": "ext_run", "session_id": "s1", "status": "done",
                             "duration_ms": 5, "at": "2026-12-30T23:59:00+08:00", "events": []}) + "\n")
        fh.write("not-json-line\n")
    assert store.load("s1")[-1]["run_id"] == "ext_run"
    assert any(t["run_id"] == "ext_run" for t in store.merged_traces("s1"))


def _reference_match_traces(traces, entries):
    """原版 match_traces_to_history 参考实现（逐行未优化语义）。"""
    from yoai.run_trace_store import _parse_epoch
    user_positions = [i for i, (role, _) in enumerate(entries) if role == "user"]
    used_assistant: set[int] = set()
    out: dict[int, dict] = {}
    for tr in traces:
        tr_ep = _parse_epoch(tr.get("at"))
        u_idx = None
        ui = tr.get("user_index")
        if ui is not None:
            try:
                ui_i = int(ui)
                if 0 <= ui_i < len(entries) and entries[ui_i][0] == "user":
                    u_idx = ui_i
            except (TypeError, ValueError):
                pass
        if u_idx is None:
            candidates = [i for i in user_positions
                          if tr_ep is not None and entries[i][1] is not None and entries[i][1] <= tr_ep + 3]
            if candidates:
                u_idx = candidates[-1]
            elif user_positions:
                u_idx = user_positions[0]
        if u_idx is None:
            continue
        next_u = next((i for i in user_positions if i > u_idx), len(entries))
        after_turn = [i for i in range(u_idx + 1, next_u)
                      if entries[i][0] == "assistant" and i not in used_assistant]
        if after_turn:
            within = [i for i in after_turn
                      if tr_ep is not None and entries[i][1] is not None and entries[i][1] <= tr_ep + 15]
            a_idx = within[-1] if within else after_turn[-1]
        else:
            after = [i for i in range(u_idx + 1, len(entries))
                     if entries[i][0] == "assistant" and i not in used_assistant]
            if not after:
                continue
            a_idx = after[0]
        used_assistant.add(a_idx)
        out[a_idx] = tr
    return out


def test_match_traces_randomized_equivalence():
    rng = random.Random(98765)
    for _ in range(400):
        n = rng.randint(0, 50)
        base_t = 1700000000.0
        entries = []
        for i in range(n):
            role = rng.choice(["user", "assistant", "assistant", "tool"])
            ep = base_t + (i * 7 if rng.random() < 0.8 else rng.randint(-100, 400))
            entries.append((role, ep if rng.random() < 0.92 else None))
        traces = []
        for t in range(rng.randint(0, 35)):
            from datetime import datetime, timezone
            tr = {"run_id": f"r{t}",
                  "at": datetime.fromtimestamp(base_t + rng.randint(-200, 500), tz=timezone.utc).isoformat()
                  if rng.random() < 0.85 else None}
            if rng.random() < 0.6:
                tr["user_index"] = rng.choice([-1, 0, 2, n // 2 if n else 0, n + 3, "bad"])
            traces.append(tr)
        assert match_traces_to_history(traces, entries).keys() == _reference_match_traces(traces, entries).keys()
        m1 = match_traces_to_history(traces, entries)
        m2 = _reference_match_traces(traces, entries)
        for k in m1:
            assert m1[k]["run_id"] == m2[k]["run_id"]


def test_thinking_store_cache_and_trim(tmp_path):
    th = ThinkingStore(tmp_path)
    for i in range(THINK_MAX_RECORDS + 5):
        th.append(session_id="s1", run_id=f"t{i}", text=f"thinking {i} " + "内容" * 30)
    first = th.load("s1")
    assert len(first) == THINK_MAX_RECORDS and first[0]["run_id"] == "t5"
    first[0]["text"] = "HACK"
    assert th.load("s1")[0]["text"].startswith("thinking 5")
    p = tmp_path / "sessions" / "thinking" / "s1.jsonl"
    with p.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"run_id": "external", "session_id": "s1", "text": "外部追加"}) + "\n")
    assert th.load("s1")[-1]["run_id"] == "external"
    assert not list(p.parent.glob("*.tmp"))


def test_file_change_store_append_trim_external_and_revert(tmp_path):
    store = FileChangeStore(tmp_path / "fc", max_records=4)
    for i in range(3):
        store.append(session_id="s1", project_id="p1", path=f"f{i}.py",
                     action="create", before="", after=f"print({i})\n")
    # 未超上限时直接追加：摘要读取与磁盘内容一致
    summ = store.summary(session_id="s1", project_id="p1")
    assert len(summ["artifacts"]) == 3 and len(summ["changes"]) == 0
    # 触发超上限裁剪
    store.append(session_id="s1", project_id="p1", path="f3.py", action="patch",
                 before="print(3)\n", after="print(33)\n")
    store.append(session_id="s1", project_id="p1", path="f4.py", action="patch",
                 before="print(4)\n", after="print(44)\n")
    loaded = store.load(session_id="s1")
    assert len(loaded) == 4 and loaded[0]["path"] == "f4.py"
    lines = (store.path).read_text(encoding="utf-8").splitlines()
    assert len(lines) == 4 and all(isinstance(json.loads(x), dict) for x in lines)

    # 外部写入文件后同实例缓存失效
    store.path.write_text(json.dumps({
        "id": "ext1", "at": "2026-12-30T00:00:00+00:00", "session_id": "s1", "project_id": "p1",
        "run_id": "r", "path": "ext.py", "action": "create", "before": "", "after": "a = 1\n",
        "diff": [{"kind": "add", "text": "a = 1", "new_line": 1}], "reverts": "",
    }) + "\n", encoding="utf-8")
    ext_loaded = store.load(session_id="s1")
    assert len(ext_loaded) == 1 and ext_loaded[0]["id"] == "ext1"
    summ2 = store.summary(session_id="s1", project_id="p1")
    assert [a["id"] for a in summ2["artifacts"]] == ["ext1"]

    # 撤销过滤逻辑不受缓存影响
    target = tmp_path / "ext.py"
    target.write_text("a = 1\n", encoding="utf-8")
    res = store.apply_revert(ext_loaded[0], tmp_path)
    assert res["ok"] is True and store.summary(session_id="s1")["artifacts"] == []


def test_session_timestamps_cache_and_history_len(tmp_path):
    data_dir = tmp_path / "sess"
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "sessions.json").write_text(json.dumps({
        "current_id": "s1",
        "sessions": [{"id": "s1", "name": "s1", "created_at": "2026-12-30", "last_active": "2026-12-30"}],
    }), encoding="utf-8")
    sm = SessionManager(data_dir, model_factory=lambda: None)

    async def _append(text: str) -> None:
        st = SqliteStore(data_dir / "history" / "s1.db", scope="s1")
        try:
            await st.append_history(ChatMessage(role="user", content=text))
        finally:
            st.close()

    asyncio.run(_append("第一条"))
    asyncio.run(_append("第二条"))
    s1 = SqliteStore(data_dir / "history" / "s1.db", scope="s1")
    msgs = list(s1.history())
    s1.close()
    assert sm.history_len("s1") == 2
    ts1 = sm.history_timestamps("s1", msgs)
    ts2 = sm.history_timestamps("s1", msgs)
    assert len(ts1) == 2 and ts1 == ts2 and ts1[0].endswith("Z")

    asyncio.run(_append("第三条"))
    s2 = SqliteStore(data_dir / "history" / "s1.db", scope="s1")
    msgs3 = list(s2.history())
    s2.close()
    assert sm.history_len("s1") == 3
    assert len(sm.history_timestamps("s1", msgs3)) == 3
    # 内容不匹配时与原逻辑一致返回空
    wrong = list(msgs3)
    wrong[0] = ChatMessage(role="user", content="被篡改")
    assert sm.history_timestamps("s1", wrong) == []


def test_chat_store_concurrent_append_and_id_index(tmp_path):
    path = tmp_path / "chat.json"
    store = ChatStore(path)
    errors: list[Exception] = []

    def worker(t: int) -> None:
        try:
            for i in range(30):
                store.append_message(Message.create("u", f"p{t % 4}", f"m-{t}-{i}",
                                                    meta={"task": {"step": 1}}))
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(t,)) for t in range(8)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert not errors
    assert store.count() == 240
    reloaded = ChatStore(path)
    assert reloaded.count() == 240

    # 截断到 max_messages 后索引与首条匹配保持正确
    small = ChatStore(tmp_path / "small.json")
    for i in range(30):
        small.append_message(Message(id=f"id{i % 20}", sender="u", recipient="p", content=f"v{i}"), max_messages=10)
    # 截断后内存里每个 id 取第一条，与线性扫描结果完全一致
    for raw in small._messages:
        got = small.get_message(raw["id"])
        first = next(m for m in small.messages() if m.id == raw["id"])
        assert got.id == first.id and got.content == first.content

    target = small._messages[-1]["id"]
    updated = small.update_message_meta(target, {"task": {"b": 2}})
    assert updated is not None and updated.meta["task"]["b"] == 2
    assert ChatStore(tmp_path / "small.json").get_message(target).meta["task"]["b"] == 2
