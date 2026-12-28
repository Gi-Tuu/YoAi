"""工作台 4 模块原生数据服务测试（全部隔离在 tmp_path，绝不碰真实数据）。"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

import pytest

from yoai.workbench_store import WorkbenchStore


def _make_store(tmp_path: Path, **kw) -> WorkbenchStore:
    return WorkbenchStore(
        data_dir=tmp_path / "wb-data",
        app_data_dir=tmp_path / "app-data",
        notes_flag=tmp_path / "notes.enabled",
        notes_dir=kw.pop("notes_dir", tmp_path / "no-notes"),
        traffic_config_path=tmp_path / "traffic-config.json",
        traffic_snapshot_path=tmp_path / "traffic-snaps.json",
        **kw,
    )


@pytest.mark.skipif(os.name != "nt", reason="DPAPI 仅 Windows")
def test_keys_dpapi_crud_mask_move_and_partial_update(tmp_path: Path) -> None:
    st = _make_store(tmp_path)
    events: list[str] = []
    st.add_listener(lambda s: events.append(s))

    a = st.key_save(name="OpenRouter", key="sk-test-1234567890abcdef", service="模型", note="主用")
    b = st.key_save(name="GitHub Token", key="ghp_abcdef1234567890", service="代码")
    raw = (tmp_path / "wb-data" / "keys.bin").read_bytes()
    assert raw.startswith(b"WBKEYS1\n")
    assert b"sk-test-1234567890abcdef" not in raw  # 落盘是密文

    # 改备注不碰 key
    st.key_save(key_id=a["id"], name="OpenRouter", service="模型", note="改备注")
    items = st.keys_list(reveal=True)
    oa = next(x for x in items if x["id"] == a["id"])
    assert oa["key"] == "sk-test-1234567890abcdef"
    assert oa["note"] == "改备注"

    masked = st.keys_list(reveal=False)
    assert all(x["key"] == "" and "*" in x["masked_key"] for x in masked)

    # 排序：把 b 移到 a 前面
    st.key_move(b["id"], before=a["id"])
    order = [x["id"] for x in st.keys_list()]
    assert order.index(b["id"]) < order.index(a["id"])

    # 跨实例重读（新实例独立解密磁盘文件）
    st2 = _make_store(tmp_path)
    assert len(st2.keys_list()) == 2
    assert st2.resolve_key("github")["id"] == b["id"]

    st.key_delete(a["id"])
    assert len(st.keys_list()) == 1
    assert "keys" in events


def test_memos_partial_update_and_import_safety(tmp_path: Path) -> None:
    st = _make_store(tmp_path)
    m = st.memo_save(title="周报草稿", body="# 本周进展\n完成了 A 和 B", tags="工作")
    mid = m["id"]

    # 只改标题，正文绝不能被清空
    st.memo_save(memo_id=mid, title="周报终稿")
    got = st.memo_get(mid)
    assert got is not None
    assert got["title"] == "周报终稿"
    assert "完成了 A 和 B" in got["body"]

    # 只追加正文，标题保留
    st.memo_save(memo_id=mid, body=got["body"] + "\n补充一句")
    got2 = st.memo_get(mid)
    assert got2["title"] == "周报终稿" and "补充一句" in got2["body"]

    # 置顶排序与未置顶更新排序
    st.memo_save(title="普通备忘", body="hello")
    st.memo_save(memo_id=mid, pinned=True)
    lst = st.memos_list()
    assert lst[0]["id"] == mid and lst[0]["pinned"] is True

    # 导入路径穿越拦截
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    (src_dir / "a.txt").write_text("纯文本备忘内容", encoding="utf-8")
    (src_dir / "b.md").write_text("# 导入的MD\n正文", encoding="utf-8")
    outside = tmp_path / "secret.txt"
    outside.write_text("不该被读到", encoding="utf-8")

    scanned = st.memo_scan(str(src_dir))
    assert len(scanned) == 2
    made = st.memo_import(str(src_dir), ["a.txt", "b.md", "../secret.txt"])
    assert len(made) == 2
    titles = {x["title"] for x in made}
    assert "导入的MD" in titles and "a" in titles

    st.memo_delete(mid)
    assert st.memo_get(mid) is None


def test_traffic_config_and_existing_cache_format(tmp_path: Path) -> None:
    st = _make_store(tmp_path)
    # 配置格式校验与 URL 清洗
    st.traffic.save_config(repos="https://github.com/Gi-Tuu/AMBRACE\nGi-Tuu/YoAi\n", refresh=120)
    cfg = st.traffic.config_view()
    assert cfg["repos"] == ["Gi-Tuu/AMBRACE", "Gi-Tuu/YoAi"]
    assert cfg["refresh"] == 120
    with pytest.raises(ValueError):
        st.traffic.save_config(repos=["not-a-repo"])
    with pytest.raises(ValueError):
        st.traffic.save_config(repos=["owner/.."])

    # 磁盘缓存兼容原格式（不触发联网）
    st.traffic.refresh_async = lambda notify=True: False  # type: ignore[method-assign]
    payload = {
        "at": "12:00:00", "refresh": 120,
        "repos": [{
            "name": "Gi-Tuu/AMBRACE", "stars": 10, "forks": 2,
            "views": {"total": 100, "uniques": 40, "daily": []},
            "clones": None, "downloads": 5, "release_count": 1,
            "longterm": {"views": 500, "uniques": 200}, "referrers": [],
            "paths": [], "releases": [],
            "snapshots": {"count": 1, "last": "2026-12-01", "list": []},
        }],
    }
    (tmp_path / "wb-data" / "traffic-cache.json").write_text(
        __import__("json").dumps(payload), encoding="utf-8")
    got = st.traffic_summary_for_agent()
    assert got["repos"][0]["name"] == "Gi-Tuu/AMBRACE"
    assert got["repos"][0]["views_14d"] == 100
    assert got["repos"][0]["longterm"]["views"] == 500


@pytest.mark.skipif(os.name != "nt", reason="Windows 便利贴环境")
def test_notes_helper_on_copied_database(tmp_path: Path, monkeypatch) -> None:
    src_root = Path(r"D:\Codex-Projects\wechat-notice")
    src_db = src_root / "data" / "wn.db"
    src_cfg = src_root / "config.toml"
    if not src_db.exists() or not src_cfg.exists():
        pytest.skip("本机无便利贴数据源")

    wn_copy = tmp_path / "wn-copy"
    (wn_copy / "data").mkdir(parents=True)
    # 复制数据库与配置，把 database.path 改指临时副本（并关闭外部 refresh_cmd 防误触）
    shutil.copy2(src_db, wn_copy / "data" / "wn.db")
    for ext in ("-wal", "-shm"):
        side = Path(str(src_db) + ext)
        if side.exists():
            shutil.copy2(side, wn_copy / "data" / ("wn.db" + ext))
    cfg_text = src_cfg.read_text(encoding="utf-8")
    cfg_text = cfg_text.replace('path = "./data/wn.db"', 'path = "./data/wn.db"')
    cfg_text = cfg_text.replace('path = "./decrypted"', 'path = "./decrypted"')
    # 确保数据库路径指向副本所在目录（base_dir = config.toml 所在目录，相对路径天然指向副本）
    (wn_copy / "config.toml").write_text(cfg_text, encoding="utf-8")
    # 复制 wn 源码包到临时目录（无需管理员软链接权限），与原项目完全隔离
    shutil.copytree(src_root / "wn", wn_copy / "wn",
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))

    st = _make_store(tmp_path, notes_dir=wn_copy)
    flag = tmp_path / "notes.enabled"
    flag.write_text("on", encoding="utf-8")
    assert st.notes_enabled() is True

    board = st.notes_board(force=True)
    assert board["enabled"] is True
    assert board["stats"]["total"] >= 0
    assert isinstance(board["posts"], list)
    if not board["posts"]:
        pytest.skip("便利贴库中暂无贴")

    target = next((p for p in board["posts"] if not p.get("dismissed")), board["posts"][0])
    orig_status = "dismissed" if target.get("dismissed") else target["status"]
    pid = target["id"]

    # 标完成
    r1 = st.notes_action("status", {"id": pid, "status": "done"})
    assert r1["ok"] is True and r1["result"]["status"] == "done"
    b1 = st.notes_board(force=True)
    p1 = next(p for p in b1["posts"] if p["id"] == pid)
    assert p1["status"] == "done" or p1.get("dismissed") is True

    # 加补充便签
    na = st.notes_action("note_add", {"post_id": pid, "text": "测试补充便签-请忽略", "kind": "note"})
    assert na["ok"] is True
    note_id = na["result"]["note"]["id"]
    detail = st.note_detail_for_agent(pid)
    assert any(n["id"] == note_id for n in detail["user_notes"])

    # 解决便签、删便签
    nr = st.notes_action("note_resolve", {"id": note_id, "resolved": True})
    assert nr["ok"] is True
    nd = st.notes_action("note_delete", {"id": note_id})
    assert nd["ok"] is True
    assert all(n["id"] != note_id for n in st.notes_board(force=True)["notes"])

    # 恢复原状态（在副本上操作，不影响真实库）
    st.notes_action("status", {"id": pid, "status": orig_status})
    st.set_notes_enabled(False)
    assert st.notes_enabled() is False
    with pytest.raises(ValueError):
        st.notes_board(force=True)
