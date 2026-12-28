"""原版工作台本地 API 分发器（WorkbenchApi）测试：全程隔离临时目录，不触碰用户真实数据。"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from yoai.workbench_api import WorkbenchApi, get_workbench_api
from yoai.workbench_store import WorkbenchStore


class FakeTraffic:
    def __init__(self) -> None:
        self._cfg = {"repos": ["Gi-Tuu/YoAi"], "token": "ghp_secret_token_123", "refresh": 300}
        self.last_force: bool | None = None
        self.saved_args: dict[str, Any] | None = None

    def cached(self, force: bool = False) -> dict[str, Any]:
        self.last_force = force
        return {"at": "12:00:00", "refresh": self._cfg["refresh"], "repos": [{"name": "Gi-Tuu/YoAi", "stars": 5, "views": {"total": 10, "uniques": 3, "daily": []}}]}

    def load_config(self) -> dict[str, Any]:
        return dict(self._cfg)

    def save_config(self, repos=None, token=None, refresh=None):
        self.saved_args = {"repos": repos, "token": token, "refresh": refresh}
        if repos is not None:
            self._cfg["repos"] = [r.strip() for r in str(repos).splitlines() if r.strip()]
        if token:
            self._cfg["token"] = token
        if refresh:
            self._cfg["refresh"] = int(refresh)
        return {"repos": self._cfg["repos"], "refresh": self._cfg["refresh"]}

    def snapshot_now(self, repo: str = "") -> dict[str, Any]:
        return {"ok": True, "results": [{"repo": repo or "Gi-Tuu/YoAi", "ok": True, "status": "ok", "count": 12, "last": "2026-12-29"}]}

    def stars_payload(self, repo: str, force: bool = False) -> dict[str, Any]:
        return {"repo": repo, "count": 1, "stars": [{"login": "octocat", "avatar": "https://avatars.githubusercontent.com/u/1?v=4"}], "cached": False}

    def avatar_bytes(self, url: str) -> tuple[str, bytes]:
        assert url.startswith("https://avatars.githubusercontent.com/")
        return "image/png", b"\x89PNGfake"


@pytest.fixture()
def wb(tmp_path: Path) -> tuple[WorkbenchApi, WorkbenchStore, FakeTraffic, list[str]]:
    data_dir = tmp_path / "workbench-data"
    flag = tmp_path / "notes.enabled"
    store = WorkbenchStore(
        data_dir=data_dir,
        app_data_dir=tmp_path / "appdata",
        notes_flag=flag,
        notes_dir=tmp_path / "wechat-notice",
        traffic_snapshot_path=tmp_path / "snaps.json",
    )
    ft = FakeTraffic()
    store.traffic = ft  # type: ignore[assignment]
    scopes: list[str] = []
    store.add_listener(lambda s: scopes.append(s))
    api = WorkbenchApi(store)
    return api, store, ft, scopes


def unwrap(resp: dict[str, Any]) -> tuple[int, Any]:
    return resp["status"], resp.get("data")


def test_keys_crud_follows_legacy_contract(wb) -> None:
    api, store, _, scopes = wb
    st, body = unwrap(api.handle("GET", "/api/keys"))
    assert st == 200 and body == {"ok": True, "items": []}

    # 新建插入列表头部
    st, r1 = unwrap(api.handle("POST", "/api/keys/save", json.dumps({"name": "Dots", "service": "模型", "key": "sk-aaa", "note": "n1"})))
    assert st == 200 and r1["ok"] and r1["id"]
    st, r2 = unwrap(api.handle("POST", "/api/keys/save", {"name": "DeepSeek", "service": "", "key": "sk-bbb"}))
    assert st == 200 and r2["ok"] and r2["id"] != r1["id"]

    _, listing = unwrap(api.handle("GET", "/api/keys"))
    items = listing["items"]
    assert len(items) == 2
    assert items[0]["name"] == "DeepSeek"
    assert items[0]["service"] == "未分组"
    assert items[0]["key"] == "sk-bbb"  # 本地界面拿明文用于眼睛按钮显示，智能体走 tools_workbench 拿脱敏
    assert items[1]["name"] == "Dots"

    # 按 id 更新
    st, rupd = unwrap(api.handle("POST", "/api/keys/save", {"id": r1["id"], "name": "Dots改", "service": "模型", "key": "sk-ccc", "note": "n2"}))
    assert st == 200 and rupd["ok"]
    _, listing = unwrap(api.handle("GET", "/api/keys"))
    assert [x["name"] for x in listing["items"]] == ["DeepSeek", "Dots改"]
    assert listing["items"][1]["key"] == "sk-ccc"

    # 移动
    st, mv = unwrap(api.handle("POST", "/api/keys/move", {"id": r1["id"], "before": r2["id"]}))
    assert st == 200 and mv["ok"]
    assert mv["ids"] == [r1["id"], r2["id"]]

    # 删除幂等
    _, dl = unwrap(api.handle("POST", "/api/keys/delete", {"id": r1["id"]}))
    assert dl["ok"]
    _, listing = unwrap(api.handle("GET", "/api/keys"))
    assert len(listing["items"]) == 1
    assert "keys" in scopes

    # 校验错误返回 400 和 error 文案供原版 #kfErr 展示
    st, err = unwrap(api.handle("POST", "/api/keys/save", {"name": "", "key": "x"}))
    assert st == 400 and err["ok"] is False and err["error"]


def test_memos_save_pin_delete_and_import(wb, tmp_path: Path) -> None:
    api, store, _, scopes = wb
    _, saved = unwrap(api.handle("POST", "/api/memo/save", {"title": "实验安排", "body": "周五交报告", "tags": "课程,作业"}))
    assert saved["ok"] and saved["title"] == "实验安排"
    mid = saved["id"]

    _, saved2 = unwrap(api.handle("POST", "/api/memo/save", {"title": "第二篇", "body": "正文二"}))
    mid2 = saved2["id"]

    _, pin = unwrap(api.handle("POST", "/api/memo/pin", {"id": mid2, "pinned": True}))
    assert pin["ok"] and pin["pinned"] is True

    _, lst = unwrap(api.handle("GET", "/api/memos"))
    assert lst["ok"] and len(lst["items"]) == 2
    assert lst["items"][0]["id"] == mid2  # 置顶在最前
    assert lst["dir"] == str(store._memos_dir())

    _, lst_bodies = unwrap(api.handle("GET", "/api/memos"))
    assert all("body" in x for x in lst_bodies["items"])

    # 删除已存在与不存在的 id 均幂等成功
    assert unwrap(api.handle("POST", "/api/memo/delete", {"id": mid}))[1]["ok"]
    assert unwrap(api.handle("POST", "/api/memo/delete", {"id": "m9999999999999"}))[1]["ok"]
    assert len(unwrap(api.handle("GET", "/api/memos"))[1]["items"]) == 1

    # 导入外部 md 文件（临时目录）
    src = tmp_path / "notes_src"
    src.mkdir()
    (src / "导入示例.md").write_text("# 我的标题\n正文内容", encoding="utf-8")
    (src / "忽略.pdf").write_bytes(b"%PDF")
    _, imp = unwrap(api.handle("POST", "/api/memo/import", {"dir": str(src), "files": ["导入示例.md"]}))
    assert imp["ok"] and imp["count"] == 1
    assert imp["made"][0]["title"] == "我的标题"
    assert "memos" in scopes


def test_traffic_endpoints_match_legacy_shapes(wb) -> None:
    api, _, ft, scopes = wb
    st, data = unwrap(api.handle("GET", "/api/traffic?force=1"))
    assert st == 200 and data["at"] == "12:00:00" and ft.last_force is True

    _, cfg = unwrap(api.handle("GET", "/api/traffic/config"))
    assert cfg["token"] == "ghp_secret_token_123"  # 本地界面密码框回填专用
    assert cfg["repos"] == ["Gi-Tuu/YoAi"] and cfg["refresh"] == 300

    _, saved = unwrap(api.handle("POST", "/api/traffic/config", {"repos": "a/b\nc/d", "token": "ghp_new", "refresh": 120}))
    assert saved["ok"] and saved["repos"] == ["a/b", "c/d"] and saved["refresh"] == 120
    assert ft.saved_args["token"] == "ghp_new"
    assert "traffic" in scopes

    _, snap = unwrap(api.handle("POST", "/api/traffic/snapshot", {"repo": "Gi-Tuu/YoAi"}))
    assert snap["ok"] is True and snap["count"] == 12 and snap["status"] == "ok" and snap["last"] == "2026-12-29"

    _, stars = unwrap(api.handle("GET", "/api/traffic/stars?repo=Gi-Tuu%2FYoAi"))
    assert stars["count"] == 1 and stars["stars"][0]["login"] == "octocat"

    avatar = api.handle("GET", "/api/avatar?u=https%3A%2F%2Favatars.githubusercontent.com%2Fu%2F1%3Fv%3D4")
    assert avatar["status"] == 200 and avatar["ctype"] == "image/png" and avatar["b64"]


def test_notes_disabled_returns_403_and_enabled_dispatches_memory_handler(wb, monkeypatch) -> None:
    api, store, _, scopes = wb
    st, err = unwrap(api.handle("GET", "/api/posts?dismissed=1"))
    assert st == 403 and "停用" in err["error"]

    # 开启临时 flag 文件，仅用于本次隔离测试
    store.notes_flag_path.write_text("1", encoding="utf-8")
    assert store.notes_enabled()

    called: list[tuple[str, str, dict]] = []

    def fake_call(method: str, path: str, payload: dict) -> tuple[int, str, bytes]:
        called.append((method, path, payload))
        return 200, "application/json; charset=utf-8", json.dumps({"ok": True, "echo": path}).encode("utf-8")

    monkeypatch.setattr(api, "_notes_call", fake_call)
    st, data = unwrap(api.handle("GET", "/api/posts?dismissed=1"))
    assert st == 200 and data["echo"] == "/api/posts?dismissed=1"
    assert scopes.count("notes") == 0  # GET 只读不广播写变更

    st, data2 = unwrap(api.handle("POST", "/api/post-status", {"id": "p1", "status": "done"}))
    assert st == 200 and data2["ok"]
    assert called[-1] == ("POST", "/api/post-status", {"id": "p1", "status": "done"})
    assert scopes.count("notes") == 1


def test_real_wn_memory_handler_readonly_smoke(tmp_path: Path) -> None:
    """集成烟测：真实 wn 包内存 Handler 只读接口可用（只发 GET，绝不写库、不扫描）。"""
    real_dir = Path(r"D:\Codex-Projects\wechat-notice")
    if not (real_dir / "wn").is_dir():
        pytest.skip("本机未安装 wn 便利贴源码目录")

    store = WorkbenchStore(
        data_dir=tmp_path / "wb",
        app_data_dir=tmp_path / "app",
        notes_flag=tmp_path / "notes.on",
        notes_dir=real_dir,
        traffic_snapshot_path=tmp_path / "snap.json",
    )
    store.notes_flag_path.write_text("1", encoding="utf-8")
    api = WorkbenchApi(store)

    st, posts = unwrap(api.handle("GET", "/api/posts?dismissed=1"))
    assert st == 200 and isinstance(posts, list) and len(posts) > 0
    assert isinstance(posts[0], dict) and "id" in posts[0] and "status" in posts[0]

    st, cats = unwrap(api.handle("GET", "/api/categories"))
    assert st == 200 and "categories" in cats

    st, stats = unwrap(api.handle("GET", "/api/stats"))
    assert st == 200 and "total" in stats and "todo" in stats
