"""代码版本（yoai/code_version.py）：直接读 .git、源码摘要；拿不到也不报错。"""

from __future__ import annotations

from yoai.code_version import current_code_version, read_commit, source_digest

SHA = "9cb7f82" + "a" * 33


def _git(tmp_path, head):
    git = tmp_path / ".git"
    (git / "refs" / "heads").mkdir(parents=True)
    (git / "HEAD").write_text(head, encoding="utf-8")
    return git


def test_read_commit_branch_ref(tmp_path):
    git = _git(tmp_path, "ref: refs/heads/master\n")
    (git / "refs" / "heads" / "master").write_text(SHA + "\n", encoding="utf-8")
    assert read_commit(tmp_path) == SHA


def test_read_commit_packed_refs(tmp_path):
    git = _git(tmp_path, "ref: refs/heads/feature/x\n")
    (git / "packed-refs").write_text(
        "# pack-refs with: peeled fully-peeled sorted\n" f"{SHA} refs/heads/feature/x\n", encoding="utf-8")
    assert read_commit(tmp_path) == SHA


def test_read_commit_detached_and_worktree(tmp_path):
    _git(tmp_path, SHA + "\n")
    assert read_commit(tmp_path) == SHA

    real = tmp_path / "real_git"
    (real / "refs" / "heads").mkdir(parents=True)
    (real / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (real / "refs" / "heads" / "main").write_text(SHA, encoding="utf-8")
    wt = tmp_path / "wt"
    wt.mkdir()
    (wt / ".git").write_text(f"gitdir: {real}\n", encoding="utf-8")
    assert read_commit(wt) == SHA


def test_read_commit_without_git(tmp_path):
    assert read_commit(tmp_path) == ""


def test_source_digest_tracks_content_not_line_endings(tmp_path):
    pkg = tmp_path / "pkg"
    (pkg / "__pycache__").mkdir(parents=True)
    (pkg / "a.py").write_bytes(b"x = 1\n")
    (pkg / "__pycache__" / "a.cpython-312.py").write_bytes(b"ignored")
    first = source_digest(pkg)
    assert len(first) == 12
    (pkg / "a.py").write_bytes(b"x = 1\r\n")
    assert source_digest(pkg) == first                 # 只是换行风格不同
    (pkg / "a.py").write_bytes(b"x = 2\n")
    assert source_digest(pkg) != first                 # 真的改了代码


def test_current_code_version_shape():
    version = current_code_version()
    assert set(version) == {"commit", "src", "core"}
    assert len(version["src"]) == 12                   # 本仓库源码一定读得到
    assert current_code_version() is version           # 进程内缓存
