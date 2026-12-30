"""Gitee 流量接入离线回归：7 天窗拼接、配置/缓存/快照隔离、令牌安全与工具路由。"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from yoai.tools_workbench import workbench_action, workbench_query, workbench_tool_specs, set_workbench_store_provider
from yoai.workbench_api import WorkbenchApi
from yoai.workbench_store import WorkbenchStore
from yoai.workbench_traffic import DEFAULT_REPOS, WorkbenchTraffic


def _bucket_for(day_str: str) -> str:
    dt = datetime.fromisoformat(day_str).replace(tzinfo=timezone.utc)
    return str(int(dt.timestamp()))


def _make_wt(tmp_path: Path, **kw: Any) -> WorkbenchTraffic:
    wt = WorkbenchTraffic(
        tmp_path / "data",
        config_path=tmp_path / "cfg.json",
        snapshot_path=tmp_path / "snaps.json",
        **kw,
    )
    wt.refresh_async = lambda notify=True, platform="github": False  # type: ignore[method-assign]
    return wt


def _fake_gitee_http(calls: list[dict]):
    today = date.today()
    by_day: dict[str, dict] = {}
    start_min = today - timedelta(days=29)
    for i in range(30):
        d = (start_min + timedelta(days=i)).isoformat()
        by_day[d] = {"ip": i % 5, "pull": i % 3, "push": i % 4, "download_zip": (1 if i == 29 else 0)}

    def fake(method: str, path: str, token: str, params=None, form=None):
        calls.append({"method": method, "path": path, "token": token, "params": params, "form": form})
        assert token in ("gitee-secret-token", "manual_gitee_tok")
        if path.endswith("/traffic-data"):
            sd, ed = form["start_day"], form["end_day"]
            # 模拟 Gitee 官方行为：超 7 天只返回末尾 7 天
            s = date.fromisoformat(sd)
            e = date.fromisoformat(ed)
            if (e - s).days > 6:
                s = e - timedelta(days=6)
            counts = []
            cur = s
            while cur <= e:
                ds = cur.isoformat()
                counts.append({"bucket": _bucket_for(ds), **by_day[ds]})
                cur += timedelta(days=1)
            return {"counts": counts, "summary": {k: sum(c[k] for c in counts) for k in ("ip", "pull", "push", "download_zip")}}
        if path.startswith("/repos/") and path.endswith("/releases"):
            return [{"tag_name": "v0.1.0", "name": "首个版本", "created_at": "2026-12-01T10:00:00+08:00",
                     "assets": [{"name": "setup.exe", "download_count": 7}]}]
        if path.endswith("/stargazers"):
            return [{"login": "octo", "avatar_url": "https://foruda.gitee.com/avatars/a.png", "html_url": "https://gitee.com/octo"},
                    {"user": {"login": "momo", "avatar_url": "https://gitee.com/uploads/avatars/b.png", "html_url": "https://gitee.com/momo"}}]
        if method == "GET" and path.startswith("/repos/"):
            full = path[len("/repos/"):]
            return {
                "full_name": full, "private": True, "stargazers_count": 2, "watchers_count": 3, "forks_count": 1,
                "html_url": f"https://gitee.com/{full}.git", "description": "demo",
            }
        raise AssertionError(f"unexpected path {path}")

    return fake, by_day


def test_gitee_30d_window_stitching_and_metrics(tmp_path: Path) -> None:
    wt = _make_wt(tmp_path)
    wt.gitee_token_resolver = lambda: "gitee-secret-token"
    calls: list[dict] = []
    fake, by_day = _fake_gitee_http(calls)
    wt._gitee_request = staticmethod(fake)  # type: ignore[method-assign]

    data = wt._build_gitee_payload()
    assert data["platform"] == "gitee" and data["token_source"] == "keystore"
    r = data["repos"][0]
    assert r["status"] == "ok" and r["name"] == "Gi-Tuu/YoAi" and r["private"] is True
    assert r["url"] == "https://gitee.com/Gi-Tuu/YoAi"  # 去掉 .git 后缀
    assert r["watchers"] == 3 and r["stars"] == 2
    assert len(r["ip"]["daily"]) == 30
    assert r["ip"]["total"] == sum(v["ip"] for v in by_day.values())
    assert r["pull"]["total"] == sum(v["pull"] for v in by_day.values())
    assert r["zip"]["total"] == 1 and r["zip"]["today"] == 1
    assert r["ip"]["daily"][0]["uniques"] is None
    # 5 个窗口均为 <=7 天且互不重叠覆盖 30 天
    t_windows = [c["form"] for c in calls if c["form"] and "start_day" in c["form"]]
    assert len(t_windows) == 5
    spans = [(date.fromisoformat(w["end_day"]) - date.fromisoformat(w["start_day"])).days + 1 for w in t_windows]
    assert max(spans) <= 7 and sum(spans) == 30
    assert r["snapshots"]["count"] == 1  # 首次自动落一条今日快照


def test_gitee_config_cache_snapshot_and_token_isolation(tmp_path: Path) -> None:
    wt = _make_wt(tmp_path)
    # 预先写入 GitHub 配置与快照，验证 Gitee 操作绝不污染
    wt.save_config(repos=["Gi-Tuu/AMBRACE"], token="ghp_keep_me", refresh=180)
    gh_cfg_before = wt.load_config()
    wt._save_snapshots({"Gi-Tuu/AMBRACE": [{"date": "2026-12-01", "views_total": 10}]})

    wt.gitee_token_resolver = lambda: "gitee-secret-token"
    calls: list[dict] = []
    fake, _ = _fake_gitee_http(calls)
    wt._gitee_request = staticmethod(fake)  # type: ignore[method-assign]

    cv = wt.config_view(platform="gitee")
    assert cv["token_source"] == "keystore" and cv["token"] == ""  # 不把钥匙库明文写进配置视图回填框
    assert cv["has_token"] is True

    wt.save_config(repos="https://gitee.com/Gi-Tuu/YoAi\nGi-Tuu/OtherRepo.git", refresh=240, platform="gitee")
    cfg_after = wt.load_config()
    assert cfg_after["repos"] == ["Gi-Tuu/AMBRACE"] and cfg_after["token"] == "ghp_keep_me"
    assert wt.config_view(platform="gitee")["repos"] == ["Gi-Tuu/YoAi", "Gi-Tuu/OtherRepo"]
    assert wt.config_view(platform="gitee")["refresh"] == 240
    assert wt.config_view()["refresh"] == 180

    # 手动覆盖 Gitee token 存到 platform 子树，再清空恢复钥匙库
    wt.save_config(token="manual_gitee_tok", platform="gitee")
    assert wt.config_view(platform="gitee")["token_source"] == "config"
    assert wt.load_config()["token"] == "ghp_keep_me"
    wt.save_config(token="", platform="gitee")
    assert wt.config_view(platform="gitee")["token_source"] == "keystore"

    # 快照隔离：Gitee 快照用 gitee: 前缀命名空间，不动 GitHub 键
    snap_res = wt.snapshot_now(repo="Gi-Tuu/YoAi", platform="gitee")
    assert snap_res["ok"] is True
    snaps = wt.load_snapshots()
    assert snaps["Gi-Tuu/AMBRACE"][0]["views_total"] == 10
    assert len(snaps["gitee:Gi-Tuu/YoAi"]) == 1
    again = wt.snapshot_now(repo="Gi-Tuu/YoAi", platform="gitee")
    assert again["results"][0]["status"] == "uptodate"

    # Gitee 星标解析兼容两种元素结构
    stars = wt.stars_payload("Gi-Tuu/YoAi", platform="gitee")
    assert stars["count"] == 2 and [s["login"] for s in stars["stars"]] == ["octo", "momo"]

    # 头像代理白名单：放行 Gitee 域名，拒绝其他域名（含伪装子串）
    for bad in ("https://evil.com/avatars.githubusercontent.com/a", "http://gitee.com/a", "https://gitee.com.evil.com/a"):
        with pytest.raises(ValueError):
            wt.avatar_bytes(bad)

    # 缓存隔离：写 Gitee 磁盘缓存不碰 GitHub traffic-cache.json
    gdata = wt._gitee_cached(force=True)
    assert gdata["platform"] == "gitee"
    assert wt.gitee_disk_cache_path.exists() and not wt.disk_cache_path.exists()
    assert wt.cached(platform="gitee")["platform"] == "gitee"


@pytest.fixture()
def wb_gitee(tmp_path: Path, monkeypatch):
    st = WorkbenchStore(
        data_dir=tmp_path / "data",
        app_data_dir=tmp_path / "appdata",
        notes_flag=tmp_path / "notes.on",
        notes_dir=tmp_path / "wechat",
        traffic_config_path=tmp_path / "cfg.json",
        traffic_snapshot_path=tmp_path / "snaps.json",
    )
    st.traffic.refresh_async = lambda notify=True, platform="github": False  # type: ignore[method-assign]
    st.traffic.gitee_token_resolver = lambda: "gitee-secret-token"
    calls: list[dict] = []
    fake, _ = _fake_gitee_http(calls)
    st.traffic._gitee_request = staticmethod(fake)  # type: ignore[method-assign]
    set_workbench_store_provider(lambda: st)
    api = WorkbenchApi(st)
    yield st, api, calls
    set_workbench_store_provider(None)


def test_gitee_api_and_agent_tools_routing(wb_gitee) -> None:
    st, api, _ = wb_gitee

    resp = api.handle("GET", "/api/traffic?platform=gitee&force=1")
    assert resp["status"] == 200
    data = resp["data"]
    assert data["platform"] == "gitee" and data["repos"][0]["ip"]["total"] is not None

    cfg = api.handle("GET", "/api/traffic/config?platform=gitee")["data"]
    assert cfg["token"] == "" and cfg["token_source"] == "keystore"  # 钥匙库明文不出现在接口里

    saved = api.handle("POST", "/api/traffic/config", {"platform": "gitee", "repos": "Gi-Tuu/YoAi,Gi-Tuu/Repo2", "refresh": 300})["data"]
    assert saved["ok"] and saved["repos"] == ["Gi-Tuu/YoAi", "Gi-Tuu/Repo2"]
    assert "Gi-Tuu/Repo2" not in (st.traffic.load_config().get("repos") or DEFAULT_REPOS)

    snap = api.handle("POST", "/api/traffic/snapshot", {"platform": "gitee", "repo": "Gi-Tuu/YoAi"})["data"]
    assert snap["ok"] is True

    stars = api.handle("GET", "/api/traffic/stars?repo=Gi-Tuu%2FYoAi&platform=gitee")["data"]
    assert stars["count"] == 2

    # 智能体工具：platform 参数与 gitee: 前缀两种写法都路由到 Gitee，且不污染 GitHub 监控列表
    q = json.loads(workbench_query(scope="traffic", query="gitee:Gi-Tuu/YoAi"))
    assert q["ok"] and q["platform"] == "gitee" and q["repos"][0]["pull_30d"] is not None
    q2 = json.loads(workbench_query(scope="traffic", platform="gitee"))
    assert q2["ok"] and q2["repos"][0]["visits_ip_30d"] is not None

    r_add = json.loads(workbench_action(action="traffic_save_repo", target="gitee:Gi-Tuu/AgentAdded", content="add"))
    assert r_add["ok"] and "Gi-Tuu/AgentAdded" in r_add["repos"]
    assert "Gi-Tuu/AgentAdded" not in (st.traffic.load_config().get("repos") or DEFAULT_REPOS)

    specs = {s.name: s.input_schema for s in workbench_tool_specs()}
    assert "platform" in specs["workbench_query"]["properties"]
    assert "platform" in specs["workbench_action"]["properties"]
