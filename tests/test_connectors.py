"""外部服务连接器底座与 GitHub 样板测试（纯本地 mock / 回环，不依赖外网）。"""
from __future__ import annotations

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from yoai.connectors import ConnectorError, ConnectorStore, HttpClient, get_connector
from yoai.tools_connectors import _action_impl, _connector_gate, _query_impl, connector_tool_specs
from yoai.tools_office import OfficeBrowserAllowlistPolicy


class FakeHttp:
    def __init__(self):
        self.calls = []
        self.routes = {}  # (method, path_prefix) -> data 或 callable

    def add(self, method: str, path: str, data):
        self.routes[(method, path)] = data
        return self

    def request(self, method: str, url: str, *, token: str = "", params=None, body=None, headers=None, timeout=None):
        path = url.replace("https://api.github.com", "")
        self.calls.append({"method": method, "path": path, "token": token, "params": params, "body": body})
        key = (method.upper(), path)
        if key in self.routes:
            val = self.routes[key]
            if isinstance(val, Exception):
                raise val
            return type("R", (), {"status": 200, "headers": {"x-oauth-scopes": "repo, read:org"}, "data": val})()
        raise AssertionError(f"未 mock 的请求：{method} {path}")


def test_store_encrypts_token_on_disk(tmp_path):
    st = ConnectorStore(tmp_path)
    raw = "ghp_supersecret1234567890"
    info = st.save_token("github", raw)
    assert info["configured"] is True and info["enabled"] is True
    assert info["token_masked"] == "****7890"
    on_disk = (tmp_path / "connectors.json").read_text(encoding="utf-8")
    assert raw not in on_disk  # 明文绝不落盘
    assert "token_enc" in on_disk
    assert st.get_token("github") == raw  # 能正确解密还原
    # 停用后 get_token 返回空，status 仍保留掩码
    st.set_enabled("github", False)
    assert st.get_token("github") == ""
    assert st.get_token_info("github")["configured"] is False
    st.set_enabled("github", True)
    assert st.get_token("github") == raw
    # 清除
    st.clear_token("github")
    assert st.get_token("github") == ""
    assert st.get_token_info("github")["token_masked"] == ""


def test_store_rejects_bad_token(tmp_path):
    st = ConnectorStore(tmp_path)
    for bad in ("", "   ", "abc def\n", "x" * 600):
        with pytest.raises(ConnectorError):
            st.save_token("github", bad)
    with pytest.raises(ConnectorError):
        st.save_token("unknown_service", "tok123")


def test_github_list_issues_filters_pull_requests():
    c = get_connector("github")
    http = FakeHttp().add("GET", "/repos/Gi-Tuu/YoAi/issues", [
        {"number": 1, "title": "真 Issue", "state": "open", "labels": [{"name": "bug"}], "user": {"login": "u1"}},
        {"number": 2, "title": "其实是PR", "state": "open", "pull_request": {"url": "..."}, "user": {"login": "u2"}},
        {"number": 3, "title": "Issue3", "state": "open"},
    ])
    out = c.query("list_issues", {"repo": "Gi-Tuu/YoAi", "limit": 20}, "", http)
    assert out["count"] == 2
    assert [x["number"] for x in out["issues"]] == [1, 3]
    assert all(not x["is_pr"] for x in out["issues"])


def test_github_read_file_decodes_base64_and_dir():
    import base64
    c = get_connector("github")
    content = "你好 YoAi\nprint('hi')\n"
    b64 = base64.b64encode(content.encode("utf-8")).decode()
    http = FakeHttp().add("GET", "/repos/a/b/contents/README.md", {
        "path": "README.md", "sha": "abc", "size": 30, "encoding": "base64", "content": b64,
    }).add("GET", "/repos/a/b/contents/src", [
        {"name": "main.py", "type": "file", "path": "src/main.py"},
    ])
    out = c.query("read_file", {"repo": "a/b", "path": "README.md"}, "", http)
    assert out["content"] == content
    d = c.query("read_file", {"repo": "a/b", "path": "src"}, "", http)
    assert d["type"] == "dir" and d["entries"][0]["path"] == "src/main.py"


def test_github_write_file_and_require_token():
    c = get_connector("github")
    with pytest.raises(ConnectorError) as ei:
        c.action("create_issue", {"repo": "a/b", "title": "x"}, "", FakeHttp())
    assert ei.value.code == "config"

    import base64
    http = FakeHttp()
    http.add("GET", "/repos/a/b", {"default_branch": "main"})
    http.add("GET", "/repos/a/b/contents/src/new.py", ConnectorError("404", code="not_found", status=404))
    http.add("PUT", "/repos/a/b/contents/src/new.py", {"commit": {"sha": "deadbeef1234"}, "content": {"html_url": "u"}})
    out = c.action("write_file", {"repo": "a/b", "path": "src/new.py", "content": "print(1)", "branch": "feat/x"}, "tok", http)
    assert out["ok"] is True and out["updated"] is False
    put_call = [x for x in http.calls if x["method"] == "PUT"][0]
    assert base64.b64decode(put_call["body"]["content"]).decode() == "print(1)"
    assert put_call["body"]["branch"] == "feat/x"
    assert "sha" not in put_call["body"]


def test_query_action_hard_isolation(tmp_path):
    # 写 op 传给 query 硬拒绝
    r1 = json.loads(_query_impl(tmp_path, op="create_issue", repo="a/b"))
    assert r1["ok"] is False and "connector_action" in r1["error"]
    # 只读 op 传给 action 提示改用 query
    r2 = json.loads(_action_impl(tmp_path, op="get_issue", repo="a/b", target="1"))
    assert r2["ok"] is False and "connector_query" in r2["error"]
    # status 不依赖外网直接返回掩码列表
    st = ConnectorStore(tmp_path)
    st.save_token("github", "ghp_localtoken9999")
    r3 = json.loads(_query_impl(tmp_path, op="status"))
    assert r3["ok"] is True and "ghp_localtoken9999" not in json.dumps(r3, ensure_ascii=False)


def test_specs_schema_and_wrappers(tmp_path):
    specs = connector_tool_specs(tmp_path)
    assert [s.name for s in specs] == ["connector_query", "connector_action"]
    qp = specs[0].input_schema["properties"]
    ap = specs[1].input_schema["properties"]
    assert "data_dir" not in qp and "data_dir" not in ap
    assert specs[0].input_schema.get("required") == []
    assert specs[1].input_schema.get("required") == ["op", "repo"]
    # 包装器实际调用不炸（status 纯本地）
    out = specs[0].handler(op="status")
    assert json.loads(out)["ok"] is True


@pytest.mark.parametrize("mode,allowed,op,args,expected_policy,expect_gate_ask", [
    ("deny_all", {"connector_query"}, "create_issue", {"repo": "a/b", "title": "t"}, "DENY", False),
    ("deny_all", {"connector_query"}, "merge_pull", {"repo": "a/b", "number": 1}, "DENY", True),  # DENY 优先于 gate
    ("auto", {"connector_query"}, "create_issue", {"repo": "a/b", "title": "t"}, "ALLOW", False),
    ("auto", {"connector_query"}, "merge_pull", {"repo": "a/b", "number": 1}, "ASK", True),
    ("auto", {"connector_query"}, "write_file", {"repo": "a/b", "path": "x.py", "content": "1", "branch": "main"}, "ASK", True),
    ("auto", {"connector_query"}, "write_file", {"repo": "a/b", "path": "x.py", "content": "1", "branch": "feat"}, "ALLOW", False),
    ("auto", set(), "create_issue", {"repo": "a/b", "title": "t"}, "ASK", False),  # manual 档事事确认
    ("allow_all", set(), "create_issue", {"repo": "a/b", "title": "t"}, "ALLOW", False),  # full 档普通写放行
    ("allow_all", set(), "merge_pull", {"repo": "a/b", "number": 1}, "ALLOW", True),  # full 档 gate 仍强确认合并
    ("allow_all", set(), "update_issue", {"repo": "a/b", "number": 1, "state": "closed"}, "ALLOW", True),
])
def test_permission_matrix(mode, allowed, op, args, expected_policy, expect_gate_ask):
    policy = OfficeBrowserAllowlistPolicy(mode=mode, allowed=allowed)
    dec = asyncio.run(policy.check("connector_action", {"op": op, **args}))
    assert dec.value.upper() == expected_policy
    g = _connector_gate({"op": op, **args})
    assert bool(g.require_approval) is expect_gate_ask
    assert not g.reject


def test_policy_connector_query():
    for mode, allowed, exp in [("deny_all", set(), "ALLOW"), ("allow_all", set(), "ALLOW"),
                               ("auto", {"connector_query"}, "ALLOW"), ("auto", set(), "ASK")]:
        p = OfficeBrowserAllowlistPolicy(mode=mode, allowed=allowed)
        assert asyncio.run(p.check("connector_query", {"op": "status"})).value.upper() == exp


def test_gate_param_precheck_rejects_missing_args():
    for bad in (
        {"op": "create_issue", "title": "t"},  # 缺 repo
        {"op": "create_issue", "repo": "a/b"},  # 缺 title
        {"op": "comment_issue", "repo": "a/b", "target": "5"},  # 缺 body
        {"op": "merge_pull", "repo": "a/b"},  # 缺编号
        {"op": "write_file", "repo": "a/b", "path": "x.py"},  # 缺 content
    ):
        g = _connector_gate(bad)
        assert g.reject and not g.require_approval  # 参数错误直接 reject，不弹审批窗


def test_tool_router_preloads_connectors():
    from yoai.tool_router import _RULES
    groups = {r[0]: r for r in _RULES}
    assert "connectors" in groups
    assert set(groups["connectors"][2]) == {"connector_query", "connector_action"}


def test_http_client_against_local_server():
    seen = []

    class H(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            seen.append((self.path, self.headers.get("Authorization")))
            if self.path.startswith("/ok"):
                body = json.dumps({"hello": "world"}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path.startswith("/auth"):
                self.send_response(401); self.end_headers()
            else:
                body = json.dumps({"message": "Not Found"}).encode()
                self.send_response(404)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    base = f"http://127.0.0.1:{srv.server_port}"
    http = HttpClient(default_timeout=5)
    try:
        r = http.request("GET", base + "/ok", token="tok123", params={"a": 1, "b": "x y"})
        assert r.status == 200 and r.data == {"hello": "world"}
        assert seen[-1][0] == "/ok?a=1&b=x+y" and seen[-1][1] == "Bearer tok123"

        with pytest.raises(ConnectorError) as e1:
            http.request("GET", base + "/auth", token="tok123")
        assert e1.value.code == "auth" and "tok123" not in str(e1.value)

        with pytest.raises(ConnectorError) as e2:
            http.request("GET", base + "/missing", token="tok123")
        assert e2.value.code == "not_found" and e2.value.status == 404
    finally:
        srv.shutdown()
        srv.server_close()

