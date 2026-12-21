"""YAI Agent Core 版本锁测试（2026-12-21）。"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import core_lock  # noqa: E402


def _fake_core(tmp_path: Path, version: str = "0.62.7", content: str = "x = 1\n") -> Path:
    root = tmp_path / "core"
    pkg = root / "src" / "yai_core"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text(f'__version__ = "{version}"\n', encoding="utf-8")
    (pkg / "kernel.py").write_text(content, encoding="utf-8")
    return root


def test_repo_lock_file_is_valid():
    lock = core_lock.load_lock(ROOT / "core.lock.json")
    assert lock["name"] == "yai-agent-core"
    assert lock["version"]
    assert len(lock["commit"]) == 40
    assert len(lock["tree_sha256"]) == 64
    assert lock["source"].startswith("https://github.com/")


def test_version_and_tree_hash(tmp_path):
    root = _fake_core(tmp_path)
    assert core_lock.read_version(root) == "0.62.7"
    h1 = core_lock.tree_sha256(root)
    assert len(h1) == 64
    assert core_lock.tree_sha256(root) == h1
    (root / "src" / "yai_core" / "kernel.py").write_text("x = 2\n", encoding="utf-8")
    assert core_lock.tree_sha256(root) != h1


def test_check_source_detects_mismatch_dirty_and_missing_git(tmp_path, monkeypatch):
    root = _fake_core(tmp_path)
    commit = "a" * 40
    lock = {"version": "0.62.7", "commit": commit,
            "tree_sha256": core_lock.tree_sha256(root)}
    monkeypatch.setattr(core_lock, "git_head", lambda _r: commit)
    monkeypatch.setattr(core_lock, "git_dirty_tracked", lambda _r: [])
    assert core_lock.check_source(root, lock) == []

    monkeypatch.setattr(core_lock, "git_dirty_tracked", lambda _r: [" M src/yai_core/kernel.py"])
    assert any("未提交改动" in e for e in core_lock.check_source(root, lock))

    monkeypatch.setattr(core_lock, "git_dirty_tracked", lambda _r: [])
    monkeypatch.setattr(core_lock, "git_head", lambda _r: "")
    assert any("无法读取" in e for e in core_lock.check_source(root, lock))

    monkeypatch.setattr(core_lock, "git_head", lambda _r: "b" * 40)
    assert any("commit 不一致" in e for e in core_lock.check_source(root, lock))

    bad_version = dict(lock, version="0.1.0")
    assert any("版本不一致" in e for e in core_lock.check_source(root, bad_version))

    bad_tree = dict(lock, tree_sha256="0" * 64)
    assert any("文件指纹不一致" in e for e in core_lock.check_source(root, bad_tree))


def test_check_installed_verifies_copy(tmp_path):
    root = _fake_core(tmp_path)
    installed = tmp_path / "site-packages" / "yai_core"
    shutil.copytree(root / "src" / "yai_core", installed)
    lock = {"version": "0.62.7", "tree_sha256": core_lock.tree_sha256(root)}
    assert core_lock.check_installed(installed, lock) == []
    (installed / "kernel.py").write_text("tampered", encoding="utf-8")
    errors = core_lock.check_installed(installed, lock)
    assert any("文件指纹不一致" in e for e in errors)
    bad_version = dict(lock, version="9.9.9")
    assert any("版本不一致" in e for e in core_lock.check_installed(installed, bad_version))


def test_build_lock_refuses_dirty_core(tmp_path, monkeypatch):
    root = _fake_core(tmp_path)
    monkeypatch.setattr(core_lock, "git_head", lambda _r: "a" * 40)
    monkeypatch.setattr(core_lock, "git_dirty_tracked", lambda _r: [" M x.py"])
    try:
        core_lock.build_lock(root)
    except RuntimeError as exc:
        assert "未提交改动" in str(exc)
    else:
        raise AssertionError("dirty core 应该被拒绝")