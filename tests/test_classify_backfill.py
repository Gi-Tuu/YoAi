"""tools/classify_untagged_evidence.py：预览不写、apply 备份后写回、无网关拒写。"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]


def _tool():
    spec = importlib.util.spec_from_file_location(
        "classify_backfill_tool", ROOT / "tools" / "classify_untagged_evidence.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _data():
    return {"evidence": {
        "a": {"task": "嗯，这个情况之后再慢慢研究看看。", "sample_class": "evolution",
              "fingerprint_tags": [], "tag_sources": {}, "created_at": "2026-11-24T01"},
        "b": {"task": "？", "sample_class": "evolution",
              "fingerprint_tags": [], "tag_sources": {}, "created_at": "2026-11-24T02"},
        "c": {"task": "看看这个文件夹", "sample_class": "evolution",
              "fingerprint_tags": ["files"], "tag_sources": {"files": "text"},
              "created_at": "2026-11-24T03"},
    }, "attributions": {}, "reports": {}}


def _write(tmp_path, data=None):
    path = tmp_path / "evidence" / "evidence.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(data or _data(), ensure_ascii=False), encoding="utf-8")
    return path


def test_find_candidates_skips_short_and_tagged():
    tool = _tool()
    assert [eid for eid, _ in tool.find_candidates(_data())] == ["a"]


def test_dry_run_does_not_write(tmp_path, capsys):
    tool = _tool()
    path = _write(tmp_path)
    original = path.read_text(encoding="utf-8")
    assert tool.main(["--data-dir", str(tmp_path)]) == 0
    assert path.read_text(encoding="utf-8") == original
    assert "只是预览" in capsys.readouterr().out


def test_apply_backs_up_and_writes_model_tags(tmp_path, monkeypatch):
    tool = _tool()
    path = _write(tmp_path)
    original = path.read_text(encoding="utf-8")

    class FakeModel:
        async def achat(self, messages, tools=None, *, tier="standard"):
            return SimpleNamespace(content="planning, memory")

    monkeypatch.setattr("yoai.bootstrap.build_main_model",
                        lambda data_dir=None, **kw: (FakeModel(), None))
    assert tool.main(["--data-dir", str(tmp_path), "--apply"]) == 0
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["evidence"]["a"]["fingerprint_tags"] == ["planning", "memory"]
    assert saved["evidence"]["a"]["tag_sources"] == {"planning": "model", "memory": "model"}
    assert saved["evidence"]["b"]["fingerprint_tags"] == []
    backups = list(path.parent.glob("evidence.json.bak-classify-*"))
    assert len(backups) == 1 and backups[0].read_text(encoding="utf-8") == original


def test_apply_refuses_demo_model(tmp_path, monkeypatch):
    tool = _tool()
    path = _write(tmp_path)
    original = path.read_text(encoding="utf-8")

    class DemoModel:
        async def achat(self, messages, tools=None, *, tier="standard"):
            return SimpleNamespace(content="planning")

    monkeypatch.setattr("yoai.bootstrap.build_main_model",
                        lambda data_dir=None, **kw: (DemoModel(), None))
    assert tool.main(["--data-dir", str(tmp_path), "--apply"]) == 1
    assert path.read_text(encoding="utf-8") == original
