"""runtime_connectors.py IPC 分发与凭据管理测试（隔离临时目录，mock 网络不触外网）。"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))
sys.path.insert(0, str(REPO_ROOT / "apps" / "desktop-tauri" / "runtime"))

import runtime_connectors  # noqa: E402
from runtime_connectors import RuntimeConnectorMixin  # noqa: E402
from runtime_handle import RuntimeHandleMixin  # noqa: E402
from yoai.connectors import ConnectorError, ConnectorStore  # noqa: E402


class FakeHost(RuntimeHandleMixin, RuntimeConnectorMixin):
    def __init__(self):
        self.sent: list[dict] = []

    async def send(self, msg):
        self.sent.append(msg)


async def _pump(cond, timeout: float = 5.0):
    end = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < end:
        if cond():
            return True
        await asyncio.sleep(0.05)
    return bool(cond())


def test_connectors_ipc_flow(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(runtime_connectors, "runtime_data_dir", lambda: tmp_path)
    ConnectorStore._shared.clear() if hasattr(ConnectorStore, "_shared") else None

    fake_res = {"ok": True, "detail": "GitHub 连接正常：测试用户 (@octocat)", "login": "octocat",
                "scopes": "repo, read:user", "rate_remaining": 4999}

    from yoai.connectors_github import GitHubConnector
    monkeypatch.setattr(GitHubConnector, "test_connection",
                        lambda self, token, http: fake_res if token == "ghp_goodtoken1234" else (_ for _ in ()).throw(ConnectorError("GitHub Token 无效或已过期（HTTP 401）。", code="auth", status=401)))

    host = FakeHost()

    async def req(ticket: str, op: str, args: dict | None = None) -> dict:
        before = len(host.sent)
        ok = await RuntimeHandleMixin.handle(host, {"type": "connectors.request", "ticket": ticket, "op": op, "args": args or {}})
        assert ok is True
        assert await _pump(lambda: len(host.sent) >= before + 1)
        msg = host.sent[-1]
        assert msg["type"] == "connectors.reply" and msg["ticket"] == ticket
        return msg

    async def _scenario():
        # 初始未配置
        r = await req("t0", "list")
        assert r["ok"] is True
        gh = next(c for c in r["data"]["connectors"] if c["service"] == "github")
        assert gh["configured"] is False

        # 无效 token 保存失败，且绝不落盘
        r = await req("t1", "save_token", {"token": "ghp_bad"})
        assert r["ok"] is False and "401" in r["error"]
        assert "ghp_bad" not in json.dumps(host.sent)

        # 有效 token 验证通过后保存，回包只含掩码不含明文
        r = await req("t2", "save_token", {"token": "ghp_goodtoken1234"})
        assert r["ok"] is True
        assert r["data"]["info"]["configured"] is True
        assert r["data"]["info"]["token_masked"].endswith("1234")
        raw_disk = (tmp_path / "connectors.json").read_bytes()
        assert b"ghp_goodtoken1234" not in raw_disk
        assert "ghp_goodtoken1234" not in json.dumps(r)

        # 测试已保存连接
        r = await req("t3", "test")
        assert r["ok"] is True and r["data"]["test"]["login"] == "octocat"

        # 停用与启用
        r = await req("t4", "disable")
        assert next(c for c in r["data"]["connectors"] if c["service"] == "github")["enabled"] is False
        r = await req("t5", "enable")
        assert next(c for c in r["data"]["connectors"] if c["service"] == "github")["enabled"] is True

        # 清除
        r = await req("t6", "clear")
        assert r["data"]["info"]["configured"] is False
        assert b"dpapi:" not in (tmp_path / "connectors.json").read_bytes()

        # 非本域命令不处理
        assert await host._handle_connector_commands({"type": "chat.send"}, "chat.send", "", "") is None

    asyncio.run(_scenario())
