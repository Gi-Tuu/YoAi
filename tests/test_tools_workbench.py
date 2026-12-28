"""workbench_query / workbench_action 工具链与权限审批测试（全部使用临时目录隔离）。"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import pytest

from yai_core.policy.authorize import authorize_tool_call
from yoai.model_config import ModelConfig
from yoai.tools_office import OfficeBrowserAllowlistPolicy
from yoai.tools_workbench import (
    set_workbench_store_provider,
    workbench_action,
    workbench_query,
    workbench_tool_specs,
)
from yoai.workbench_store import WorkbenchStore


@pytest.fixture()
def iso_store(tmp_path: Path, monkeypatch):
    st = WorkbenchStore(
        data_dir=tmp_path / "wb-data",
        app_data_dir=tmp_path / "app-data",
        notes_flag=tmp_path / "notes.enabled",
        notes_dir=tmp_path / "no-notes",
        traffic_config_path=tmp_path / "traffic-config.json",
        traffic_snapshot_path=tmp_path / "traffic-snaps.json",
    )
    st.traffic.refresh_async = lambda notify=True: False  # type: ignore[method-assign]
    set_workbench_store_provider(lambda: st)
    yield st
    set_workbench_store_provider(None)


class FakeChannel:
    yai_approval_context_aware = True

    def __init__(self, approve: bool = True):
        self.approve = approve
        self.asked: list[tuple[str, dict]] = []

    async def confirm(self, name, arguments, *args, **kwargs):
        self.asked.append((name, dict(arguments or {})))
        return self.approve


def test_specs_and_key_never_leaks(iso_store: WorkbenchStore) -> None:
    specs = workbench_tool_specs()
    assert [s.name for s in specs] == ["workbench_query", "workbench_action"]
    assert specs[1].governance.sensitive == ("content",)

    secret = "sk-verysecret-abcdef1234567890"
    r = json.loads(workbench_action(action="key_save", name="测试模型Key", content=secret, tags="模型", note="测试用"))
    assert r["ok"] is True

    q = workbench_query(scope="keys")
    assert secret not in q
    assert "***" in q and "测试模型Key" in q

    # key_exec：通过环境变量 WB_KEY 用钥匙，输出中的钥匙被替换为 ***，命令本身也不含明文
    out = json.loads(workbench_action(
        action="key_exec", target="测试模型Key",
        command='Write-Output ("len=" + $env:WB_KEY.Length + " val=" + $env:WB_KEY)', timeout=20,
    ))
    assert out["exit_code"] == 0
    assert "val=***" in out["stdout"]
    assert secret not in json.dumps(out, ensure_ascii=False)
    assert f"len={len(secret)}" in out["stdout"]

    # 模型误把明文写进命令：自动替换为 $env:WB_KEY，明文不进结果
    out2 = json.loads(workbench_action(
        action="key_exec", target="测试模型Key",
        command=f'Write-Output "direct:{secret}"', timeout=20,
    ))
    assert secret not in json.dumps(out2, ensure_ascii=False)

    # key_to_model 写入隔离的 model_config.json
    r3 = json.loads(workbench_action(
        action="key_to_model", target="测试模型Key", path="https://api.example.com/v1", model="test-model"))
    assert r3["ok"] is True
    mc = ModelConfig(iso_store.app_data_dir).load()
    assert mc["api_key"] == secret
    assert mc["base_url"] == "https://api.example.com/v1"
    assert mc["model"] == "test-model"


def test_memo_tools_append_and_partial_update(iso_store: WorkbenchStore) -> None:
    r1 = json.loads(workbench_action(action="memo_save", name="购物清单", content="牛奶、鸡蛋"))
    assert r1["ok"] is True
    mid = r1["id"]

    # 只改标题不动正文
    workbench_action(action="memo_save", target=mid, name="周末购物清单")
    q = json.loads(workbench_query(scope="memos", query=mid, detail=True))
    assert q["memo"]["title"] == "周末购物清单" and "牛奶、鸡蛋" in q["memo"]["body"]

    # 追加正文
    workbench_action(action="memo_save", target=mid, content="+、面包")
    q2 = json.loads(workbench_query(scope="memos", query=mid, detail=True))
    assert "牛奶、鸡蛋" in q2["memo"]["body"] and "、面包" in q2["memo"]["body"]

    # 删除
    workbench_action(action="memo_delete", target=mid)
    q3 = json.loads(workbench_query(scope="memos", query=mid, detail=True))
    assert q3["ok"] is False


@pytest.mark.skipif(os.name != "nt", reason="钥匙/策略测试在 Windows 环境")
def test_four_permission_modes(iso_store: WorkbenchStore) -> None:
    save_args = {"action": "memo_save", "name": "权限测试备忘", "content": "正文内容"}

    # 1) readonly 只读档：拒写不弹窗，查询放行
    pol_ro = OfficeBrowserAllowlistPolicy(mode="deny_all", allowed={"workbench_query"})
    ch = FakeChannel(True)
    dec = asyncio.run(pol_ro.check("workbench_action", save_args))
    assert dec == "deny"
    assert asyncio.run(pol_ro.check("workbench_query", {"scope": "memos"})) == "allow"
    assert ch.asked == []

    # 2) smart 档：日常写免审批；删除备忘弹窗（policy ASK 或 gate require_approval 抬升）
    pol_sm = OfficeBrowserAllowlistPolicy(mode="auto", allowed={"workbench_query"})
    assert asyncio.run(pol_sm.check("workbench_action", save_args)) == "allow"
    gd = workbench_tool_specs()[1].governance.gate(save_args)
    assert gd.require_approval is False

    del_args = {"action": "memo_delete", "target": "权限测试备忘"}
    assert asyncio.run(pol_sm.check("workbench_action", del_args)) == "ask"
    assert workbench_tool_specs()[1].governance.gate(del_args).require_approval is True

    # 3) full 档：memo_save 不弹窗，但 key_exec / memo_delete / key_delete / key_to_model 强制弹窗
    pol_full = OfficeBrowserAllowlistPolicy(mode="allow_all")
    assert asyncio.run(pol_full.check("workbench_action", save_args)) == "allow"
    for sensitive_act in ("memo_delete", "key_delete", "key_to_model"):
        gd_s = workbench_tool_specs()[1].governance.gate({"action": sensitive_act, "target": "x"})
        assert gd_s.require_approval is True

    # 4) manual 档：memo_save 与查询都走 ASK
    pol_man = OfficeBrowserAllowlistPolicy(mode="auto", allowed=set())
    assert asyncio.run(pol_man.check("workbench_action", save_args)) == "ask"
    assert asyncio.run(pol_man.check("workbench_query", {"scope": "memos"})) == "ask"


@pytest.mark.skipif(os.name != "nt", reason="DPAPI 在 Windows")
def test_authorize_redacts_content_but_executes_real_value(iso_store: WorkbenchStore) -> None:
    secret = "sk-redact-me-1234567890"
    # 先存一把钥匙
    workbench_action(action="key_save", name="覆盖测试", content="sk-old-00000000", tags="模型")
    args = {"action": "key_save", "name": "覆盖测试", "target": "覆盖测试", "content": secret, "tags": "模型"}
    gd = workbench_tool_specs()[1].governance.gate(args)
    assert gd.require_approval is True  # 覆盖已有明文需审批

    pol = OfficeBrowserAllowlistPolicy(mode="allow_all")
    ch = FakeChannel(approve=True)
    events, allowed, reason = asyncio.run(authorize_tool_call(
        pol, ch, "workbench_action", args, sensitive_paths=("content",),
        require_approval=gd.require_approval, approval_reason=gd.reason, approval_prompt=gd.prompt,
    ))
    assert allowed is True
    assert len(ch.asked) == 1
    # 审批副本里 content 已脱敏，不出现真实明文
    assert ch.asked[0][1].get("content") != secret
    assert secret not in json.dumps([e.payload for e in events if hasattr(e, "payload")], ensure_ascii=False, default=str)


def test_router_and_bootstrap_integration() -> None:
    from types import SimpleNamespace
    from yoai.tool_router import route_tool_names

    def _agent():
        return SimpleNamespace(
            _all_tool_specs=[
                SimpleNamespace(name="workbench_query"),
                SimpleNamespace(name="workbench_action"),
                SimpleNamespace(name="web_search"),
                SimpleNamespace(name="file_read"),
            ],
            _is_subagent=False, _subagent_depth=0,
        )

    # 新会话首轮提到钥匙库/便利贴 → 预载工作台工具
    a1 = _agent()
    names = route_tool_names(a1, "帮我查一下钥匙库里有哪些模型 key，再看看便利贴待办")
    assert "workbench_query" in names and "workbench_action" in names

    # 新会话首轮纯闲聊 → 不预载工作台工具（不撑首轮 schema）
    casual = route_tool_names(_agent(), "今天天气真不错，给我讲个笑话吧")
    assert "workbench_action" not in casual and "workbench_query" not in casual

    # 同一会话第二轮闲聊：按既有「会话内只增不删」保持工具可见，支持连续追问
    follow = route_tool_names(a1, "再帮我看看")
    assert "workbench_query" in follow


def test_traffic_and_key_save_group_preserved(iso_store: WorkbenchStore) -> None:
    # key_save 只改密钥不带 tags 时保留原分组
    r1 = json.loads(workbench_action(action="key_save", name="分组钥匙", content="sk-1111111111aaaa", tags="GitHub"))
    assert r1["ok"] is True
    r2 = json.loads(workbench_action(action="key_save", name="分组钥匙", content="sk-2222222222bbbb"))
    assert r2["ok"] is True and r2["service"] == "GitHub"

    # traffic_query 摘要与仓库增删（隔离临时配置文件，禁止联网刷新）
    iso_store.traffic.save_config(repos=["Gi-Tuu/AMBRACE"])
    q = json.loads(workbench_query(scope="traffic"))
    assert q.get("ok") is not False  # 无缓存数据时也应优雅返回结构

    r_add = json.loads(workbench_action(action="traffic_save_repo", target="Gi-Tuu/YoAi", content="add"))
    assert r_add["ok"] is True and "Gi-Tuu/YoAi" in r_add["repos"] and "Gi-Tuu/AMBRACE" in r_add["repos"]
    # 返回值不得泄露 token 字段
    assert "token" not in r_add

    r_del = json.loads(workbench_action(action="traffic_save_repo", target="Gi-Tuu/YoAi", content="remove"))
    assert r_del["ok"] is True and "Gi-Tuu/YoAi" not in r_del["repos"]

    r_bad = json.loads(workbench_action(action="traffic_set_repos", content="not-a-valid-repo!!!"))
    assert r_bad["ok"] is False

    # 参数不全时不弹审批直接 reject
    from yoai.tools_workbench import _workbench_gate
    gd = _workbench_gate({"action": "note_delete_comment", "target": ""})
    assert gd.reject


def test_notes_action_mapping(iso_store: WorkbenchStore, monkeypatch) -> None:
    calls: list[tuple[str, dict]] = []

    fake_board = {"posts": [{"id": "p1", "title": "明天交作业", "summary": "记得交"}], "notes": []}

    def fake_notes_action(action: str, args: dict) -> dict:
        calls.append((action, args))
        if action == "status":
            return {"ok": True, "result": {"id": args["id"], "title": "明天交作业"}}
        if action == "note_add":
            return {"ok": True, "result": {"note": {"id": "n99"}}}
        return {"ok": True, "result": {}, "board": fake_board}

    monkeypatch.setattr(iso_store, "notes_board", lambda force=False: fake_board)
    monkeypatch.setattr(iso_store, "notes_action", fake_notes_action)

    r = json.loads(workbench_action(action="note_status", target="明天交作业", content="done"))
    assert r["ok"] is True and calls[-1] == ("status", {"id": "p1", "status": "done"})

    r = json.loads(workbench_action(action="note_add_comment", target="p1", content="已写完"))
    assert r["ok"] is True and calls[-1] == ("note_add", {"post_id": "p1", "text": "已写完"})

    r = json.loads(workbench_action(action="note_resolve_comment", target="n99", content="true"))
    assert r["ok"] is True and calls[-1] == ("note_resolve", {"id": "n99", "resolved": True})

