"""Gitee / Render / Cloudflare R2 连接器与多服务泛化单测（全部 mock HttpClient，不触外网）。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import yoai.connectors  # noqa: F401
import yoai.connectors_github  # noqa: F401
import yoai.connectors_gitee  # noqa: F401
import yoai.connectors_render  # noqa: F401
import yoai.connectors_r2  # noqa: F401
from yoai.connectors import ConnectorError, ConnectorStore, HttpResponse, get_connector
from yoai.tools_connectors import _connector_gate, connector_tool_specs


class FakeHttp:
    def __init__(self, routes=None):
        self.routes = routes or {}
        self.calls = []

    def request(self, method, url, **kw):
        self.calls.append((method, url, kw))
        for (m, sub), resp in self.routes.items():
            if m == method and sub in url:
                if isinstance(resp, Exception):
                    raise resp
                return HttpResponse(status=200, data=resp() if callable(resp) else resp)
        raise AssertionError(f"Unexpected request: {method} {url}")


def test_all_four_connectors_registered_and_schema_enum(tmp_path: Path):
    specs = connector_tool_specs(tmp_path)
    q, a = specs
    sids = q.input_schema["properties"]["service"]["enum"]
    for expected in ("github", "gitee", "render", "r2"):
        assert expected in sids
        assert get_connector(expected) is not None
    assert a.input_schema["required"] == ["op"]
    for k in ("bucket", "key", "resource"):
        assert k in q.input_schema["properties"] and k in a.input_schema["properties"]
    # status_view 带 fields 供前端渲染
    st = ConnectorStore.shared(tmp_path).status_view()
    r2_row = next(r for r in st if r["service"] == "r2")
    assert len(r2_row["fields"]) == 3


def test_gitee_query_and_string_issue_number(tmp_path: Path):
    g = get_connector("gitee")
    http = FakeHttp({
        ("GET", "/user"): {"login": "Gi-Tuu"},
        ("GET", "/repos/Gi-Tuu/yai-agent-core/issues/IABC12/comments"): [{"user": {"login": "bob"}, "body": "hi"}],
        ("GET", "/repos/Gi-Tuu/yai-agent-core/issues/IABC12"): {"number": "IABC12", "title": "bug", "state": "open", "body": "正文", "labels": []},
    })
    # 只传仓库名（不带 owner/）也能自动补 owner
    out = g.query("get_issue", {"repo": "yai-agent-core", "target": "IABC12"}, "tok", http)
    assert out["number"] == "IABC12" and out["comment_list"][0]["body"] == "hi"

    # 创建 Issue 走 POST /repos/{owner}/issues 且 form 带 repo=name
    http2 = FakeHttp({("POST", "/repos/Gi-Tuu/issues"): {"number": "I999", "html_url": "https://gitee.com/x"}})
    res = g.action("create_issue", {"repo": "Gi-Tuu/yai-agent-core", "title": "t", "body": "b"}, "tok", http2)
    assert res["ok"] and res["number"] == "I999"
    assert http2.calls[0][2]["form"]["repo"] == "yai-agent-core"
    assert http2.calls[0][2]["headers"]["Authorization"] == "token tok"


def test_render_service_name_resolve_and_logs_filter():
    r = get_connector("render")
    services = [{"service": {"id": "srv-1", "name": "yai-agent-core", "type": "web_service", "serviceDetails": {"url": "https://a.onrender.com"}}}]
    owners = [{"owner": {"id": "tea-1"}}]
    logs = {"hasMore": False, "logs": [
        {"timestamp": "2026-12-29T01:00:01Z", "message": "INFO: GET /health 200", "labels": [{"name": "level", "value": "info"}]},
        {"timestamp": "2026-12-29T01:00:02Z", "message": "ERROR: boom Traceback", "labels": [{"name": "level", "value": "error"}]},
    ]}
    http = FakeHttp({
        ("GET", "/v1/services"): services,
        ("GET", "/v1/owners"): owners,
        ("GET", "/v1/logs"): logs,
    })
    ls = r.query("list_services", {}, "rnd_x", http)
    assert ls["count"] == 1 and ls["services"][0]["url"] == "https://a.onrender.com"
    out = r.query("logs", {"resource": "yai-agent-core", "query": "error", "limit": 10}, "rnd_x", http)
    assert out["count"] == 1 and "boom" in out["logs"][0]["message"]
    # 服务名解析在日志请求 URL 参数里使用解析后的 srv-1
    log_calls = [c for c in http.calls if c[0] == "GET" and "/v1/logs" in c[1]]
    assert log_calls[0][2]["params"]["resource"] == "srv-1"
    assert log_calls[0][2]["params"]["ownerId"] == "tea-1"


def test_r2_credential_encode_decode_and_key_candidates(tmp_path: Path):
    r = get_connector("r2")
    cred = r.encode_credential({"endpoint": "abc123def456", "access_key_id": "AK1234", "secret_access_key": "SK5678"})
    assert cred == "https://abc123def456.r2.cloudflarestorage.com|AK1234|SK5678"
    assert " " not in cred and len(cred) < 512

    items = [
        {"name": "R2-account id", "service": "拥爱·世界", "key": "https://acc.r2.cloudflarestorage.com"},
        {"name": "R2-access key id", "service": "拥爱·世界", "key": "AK999"},
        {"name": "R2-secret access key", "service": "拥爱·世界", "key": "SK999"},
    ]
    cands = r.candidates_from_keys(items)
    assert cands == ["https://acc.r2.cloudflarestorage.com|AK999|SK999"]

    # 加密落盘无凭据明文，掩码使用自定义 hint
    st = ConnectorStore.shared(tmp_path)
    st.save_token("r2", cred, meta={"token_hint": "AK ****1234", "login": "R2"})
    raw = (tmp_path / "connectors.json").read_bytes()
    assert b"SK5678" not in raw
    assert st.get_token("r2") == cred
    assert st.get_token_info("r2")["token_masked"] == "AK ****1234"


def test_r2_presign_and_sigv4_structure():
    r = get_connector("r2")
    tok = "https://acc.r2.cloudflarestorage.com|AK1234|SK5678"
    url = r.presign_get(tok, "mybucket", "dir/hello world.txt", expires=600)
    assert url.startswith("https://acc.r2.cloudflarestorage.com/mybucket/dir/hello%20world.txt?")
    assert "X-Amz-Signature=" in url and "X-Amz-Expires=600" in url
    assert "SK5678" not in url  # Secret 绝不进入 URL


def test_multi_service_gate_boundaries():
    # Render 暂停服务强制审批，参数缺失直接 reject
    g1 = _connector_gate({"service": "render", "op": "suspend_service", "resource": "yai-agent-core"})
    assert g1.require_approval and not g1.reject
    g2 = _connector_gate({"service": "render", "op": "restart_service", "resource": ""})
    assert bool(g2.reject)
    # R2 删除强制审批、缺 bucket reject、put_object 正常放行策略
    assert _connector_gate({"service": "r2", "op": "delete_object", "bucket": "b", "key": "a.txt"}).require_approval
    assert bool(_connector_gate({"service": "r2", "op": "delete_object", "bucket": "", "key": "a.txt"}).reject)
    p_ok = _connector_gate({"service": "r2", "op": "put_object", "bucket": "b", "key": "a.txt", "content": "hi"})
    assert not p_ok.reject and not p_ok.require_approval
    # Gitee 字母编号 Issue 不被误判缺编号
    gi = _connector_gate({"service": "gitee", "op": "comment_issue", "repo": "Gi-Tuu/x", "target": "I1A2B3", "body": "ok"})
    assert not gi.reject
