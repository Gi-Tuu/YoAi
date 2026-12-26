"""按会话独立「放开写入」开关：默认关闭拒绝越界盘符写，开启后直通宿主机绝对路径且不影响其它实例。"""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from yoai.agent import YoAiAgent
from yoai.tools_builtin import builtin_tool_specs
from yoai.user_config import UserConfig
from yai_core.spi.resources import ResourceConflictError, ResourceNotFoundError


def _spec_map(root: Path, host_write: bool) -> dict:
    return {s.name: s for s in builtin_tool_specs(root=root, host_write=host_write)}


def test_host_write_off_rejects_outside_absolute_path(tmp_path):
    sandbox = tmp_path / "ws"
    outside_file = tmp_path / "outside" / "pelican-bike.svg"
    specs = _spec_map(sandbox, host_write=False)
    gate = specs["file_create"].governance.gate
    decision = gate({"path": str(outside_file)})
    assert decision.reject  # 非空即拒绝
    assert not outside_file.exists()


def test_host_write_on_full_lifecycle_outside_sandbox(tmp_path):
    sandbox = tmp_path / "ws"
    target = tmp_path / "outside" / "sub" / "pelican-bike.svg"
    specs = _spec_map(sandbox, host_write=True)

    async def run():
        # 1. 绝对路径写到沙盒外（自动创建父目录）
        c1 = await specs["file_create"].handler(path=str(target), content="<svg>1</svg>")
        assert c1["created"] is True and target.exists()

        # 2. 重复 create 不覆盖已有文件
        with pytest.raises(ResourceConflictError):
            await specs["file_create"].handler(path=str(target), content="<svg>2</svg>")
        assert target.read_text(encoding="utf-8") == "<svg>1</svg>"

        # 3. 绝对路径 read 拿 sha256
        r1 = await specs["file_read"].handler(path=str(target))
        assert r1["content"] == "<svg>1</svg>"

        # 4. 错误 sha256 不能硬写，正确 sha256 才允许 patch
        with pytest.raises(ResourceConflictError):
            await specs["file_patch"].handler(path=str(target), content="bad", expected_sha256="wrong")
        r2 = await specs["file_patch"].handler(path=str(target), content="<svg>3</svg>", expected_sha256=r1["sha256"])
        assert r2["updated"] is True and target.read_text(encoding="utf-8") == "<svg>3</svg>"

        # 5. file_list 绝对路径可列出
        lst = await specs["file_list"].handler(path=str(target.parent))
        assert any(e["name"] == target.name for e in lst["entries"])

        # 6. 相对路径仍写沙盒根，不乱跑
        await specs["file_create"].handler(path="inside.txt", content="ok")
        assert (sandbox / "inside.txt").read_text(encoding="utf-8") == "ok"

    asyncio.run(run())


def test_host_write_gate_passes_abs_but_keeps_sandbox_gate_for_relative(tmp_path):
    sandbox = tmp_path / "ws"
    specs = _spec_map(sandbox, host_write=True)
    gate = specs["file_create"].governance.gate
    assert not gate({"path": str(tmp_path / "outside" / "a.txt")}).reject
    assert not gate({"path": "relative/a.txt"}).reject
    assert gate({"path": "../escape.txt"}).reject


def test_agent_switch_is_per_instance_and_restorable(tmp_path):
    outside = tmp_path / "outside" / "a.svg"
    a1 = YoAiAgent(data_dir=tmp_path / "d1", workspace_root=tmp_path / "ws1", temporal_memory=False, builtin_tools=True)
    a2 = YoAiAgent(data_dir=tmp_path / "d2", workspace_root=tmp_path / "ws2", temporal_memory=False, builtin_tools=True)

    assert a1.host_write_enabled is False and a2.host_write_enabled is False
    # 若按需装载器把 file_create 装进 registry，开关应原地覆盖它
    fc1 = next(s for s in a1._all_tool_specs if s.name == "file_create")
    a1.core.registry._tools["file_create"] = fc1
    a1.set_host_write_enabled(True)
    assert a1.host_write_enabled is True and a2.host_write_enabled is False
    assert "放开写入已开启" in a1.core.registry.get("file_create").description
    assert "放开写入已开启" in next(s for s in a1._all_tool_specs if s.name == "file_create").description
    assert "放开写入已开启" not in next(s for s in a2._all_tool_specs if s.name == "file_create").description

    a2_fc = next(s for s in a2._all_tool_specs if s.name == "file_create")
    async def run():
        await a1.core.registry.get("file_create").handler(path=str(outside), content="hi")
        # a2 没开开关，handler 依然不允许跨沙盒绝对路径
        with pytest.raises(Exception):
            await a2_fc.handler(path=str(tmp_path / "outside" / "b.svg"), content="no")

    asyncio.run(run())
    assert outside.read_text(encoding="utf-8") == "hi"
    assert not (tmp_path / "outside" / "b.svg").exists()

    # 关闭后恢复原沙盒边界，_all_tool_specs 与 registry 同步恢复
    a1.set_host_write_enabled(False)
    assert a1.host_write_enabled is False
    assert "放开写入已开启" not in a1.core.registry.get("file_create").description
    all_map = {s.name: s for s in a1._all_tool_specs}
    assert "放开写入已开启" not in all_map["file_create"].description
    with pytest.raises(Exception):
        asyncio.run(all_map["file_read"].handler(path=str(outside)))


def test_user_config_host_write_per_session(tmp_path):
    cfg = UserConfig(tmp_path)
    assert cfg.host_write_enabled("s1") is False
    assert cfg.set_host_write("s1", True) is True
    assert cfg.set_host_write("s2", False) is True
    assert cfg.set_host_write("", True) is False

    reloaded = UserConfig(tmp_path)
    assert reloaded.host_write_enabled("s1") is True
    assert reloaded.host_write_enabled("s2") is False
    assert reloaded.host_write_enabled("") is False
