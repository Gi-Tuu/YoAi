"""证据基线（evidence/baseline.py）：修复前的样本不进看板与 RSI 触发；证据代码版本落盘。"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

from yai_core.types import AgentEvent, EventType

from yoai.evidence import (
    Attribution, EvidenceStore, ExecutionEvidence, ExecutionEvidenceCollector,
    FeedbackStore, SAMPLE_EVOLUTION, build_boundary_report,
)
from yoai.evidence.baseline import (
    after_baseline, counts_overall, load, save, since_for, split,
)
from yoai.evolution import EvolutionArchive, EvolutionReportStore, ExpertSpec, TriggerEngine

ROOT = Path(__file__).resolve().parents[1]
FIX = "2026-11-25T17:11:00+00:00"


def _iso(day, hour=12):
    return f"2026-11-{day:02d}T{hour:02d}:00:00+00:00"


def _ev(tags, created, ok=True, **kw):
    return ExecutionEvidence.create(
        session_id="s", task="t", task_fingerprint="fp", fingerprint_tags=tags,
        status="ok", verification={"status": "verified_success" if ok else "verified_failure"},
        created_at=created, **kw,
    )


# --- 纯函数 ---
def test_since_for_takes_later_of_tag_and_all():
    b = {"files": {"since": FIX}, "*": {"since": _iso(20)}}
    assert since_for(b, "files").isoformat() == FIX
    assert since_for(b, "memory").isoformat() == _iso(20)
    assert since_for({}, "files") is None


def test_after_baseline_and_overall():
    b = {"files": {"since": FIX}}
    old = {"created_at": _iso(24), "fingerprint_tags": ["files", "memory"]}
    new = {"created_at": _iso(26), "fingerprint_tags": ["files"]}
    assert not after_baseline(old, "files", b) and after_baseline(old, "memory", b)
    assert after_baseline(new, "files", b)
    assert not counts_overall(old, b) and counts_overall(new, b)
    assert after_baseline({"created_at": ""}, "files", b)          # 时间读不出：不悄悄丢
    kept, excluded = split([old, new], "files", b)
    assert kept == [new] and excluded == 1


def test_load_save_and_bad_files(tmp_path):
    path = tmp_path / "baselines.json"
    assert load(path) == {}
    save(path, {"files": {"since": FIX, "commit": "9cb7f82", "reason": "已修"}})
    assert load(path)["files"]["commit"] == "9cb7f82"
    path.write_text("{坏了", encoding="utf-8")
    assert load(path) == {}
    path.write_text(json.dumps({"baselines": {"x": {"since": "不是时间"}}}), encoding="utf-8")
    assert load(path) == {}


# --- 看板（只看近 30 天，所以用相对现在的时间） ---
def _now_iso(offset_hours):
    from datetime import datetime, timedelta, timezone
    return (datetime.now(timezone.utc) + timedelta(hours=offset_hours)).isoformat()


def test_boundary_excludes_pre_baseline_per_tag(tmp_path):
    store = EvidenceStore(tmp_path / "evidence" / "evidence.json")
    fb = FeedbackStore(tmp_path)
    for i in range(10):                                   # 修复前：files 全失败（其中一半也带 memory）
        store.add(_ev(("files", "memory") if i < 5 else ("files",), _now_iso(-48 - i), ok=False))
    for i in range(4):                                    # 修复后：files 全成功
        store.add(_ev(("files",), _now_iso(-1 - i), ok=True))
    save(store.baselines_path, {"files": {"since": _now_iso(-24)}})

    report = build_boundary_report(store, fb)
    files = next(r for r in report.rows if r.tag == "files")
    assert (files.total, files.excluded, files.success_rate) == (4, 10, 1.0)
    memory = next(r for r in report.rows if r.tag == "memory")
    assert (memory.total, memory.excluded) == (5, 0)       # 别的标签不受影响
    assert report.total == 4 and report.excluded == 10    # 总览：所有标签都在基线之后才算
    as_dict = report.to_dict()
    assert as_dict["excluded"] == 10
    assert next(r for r in as_dict["rows"] if r["tag"] == "files")["excluded"] == 10


def test_boundary_tag_fully_before_baseline_shows_empty_row(tmp_path):
    store = EvidenceStore(tmp_path / "evidence" / "evidence.json")
    for i in range(3):
        store.add(_ev(("files",), _now_iso(-48 - i), ok=False))
    save(store.baselines_path, {"files": {"since": _now_iso(-24)}})
    row = build_boundary_report(store, FeedbackStore(tmp_path)).rows[0]
    assert (row.tag, row.total, row.excluded, row.status) == ("files", 0, 3, "insufficient")


def test_no_baseline_file_keeps_old_behavior(tmp_path):
    store = EvidenceStore(tmp_path / "e.json")
    store.add(_ev(("files",), _now_iso(-48), ok=False))
    report = build_boundary_report(store, FeedbackStore(tmp_path))
    assert report.total == 1 and report.excluded == 0 and report.rows[0].excluded == 0


# --- RSI 触发 ---
def test_trigger_ignores_pre_baseline_failures(tmp_path):
    ev = EvidenceStore(tmp_path / "evidence" / "evidence.json")
    ar = EvolutionArchive(tmp_path / "evolution" / "evolution.json")
    root = ar.create_root("root", ExpertSpec(tools=("list_facts",), capability_tags=("root",)))
    for i in range(20):                                   # 修复前 20 条失败：本来会触发
        e = _ev(("files",), _now_iso(-72 - i), ok=False, expert_id=root.id,
                tool_calls=("file_list",), usage={"total_tokens": 1000})
        ev.add(e)
        ev.add_attribution(Attribution(evidence_id=e.id, cause="capability",
                                       confidence=0.8, reason="测试"))
    fb = FeedbackStore(tmp_path)
    reports = EvolutionReportStore(tmp_path)
    for i in range(20):                                   # 再来 20 条成功，让总览基线够高
        ev.add(_ev(("memory",), _now_iso(-72 - i), ok=True, expert_id=root.id))
    before = next(r for r in build_boundary_report(ev, fb).rows if r.tag == "files")
    assert before.status == "weak"                        # 没有基线：files 薄弱

    save(ev.baselines_path, {"files": {"since": _now_iso(-24)}})
    report = build_boundary_report(ev, fb)
    files = next(r for r in report.rows if r.tag == "files")
    assert files.total == 0 and files.status == "insufficient"
    decisions = TriggerEngine(ar, ev, reports).evaluate(report, tags=["files"])
    assert not decisions[0].created
    assert ar.list_nodes() == [root]                      # 没长出"修旧 bug"的分支


# --- 证据带代码版本 ---
def test_collector_records_code_version():
    c = ExecutionEvidenceCollector()
    c.observe(AgentEvent(EventType.DONE, {"strategy": "react", "status": "ok", "final_text": "好"}))
    ev = c.finish(session_id="s", task="t", task_fingerprint="k", fingerprint_tags=(),
                  sample_class=SAMPLE_EVOLUTION, expert_id=None, parent_id=None)
    assert len(ev.code_version.get("src", "")) == 12
    pinned = ExecutionEvidenceCollector().finish(
        session_id="s", task="t", task_fingerprint="k", fingerprint_tags=(),
        sample_class=SAMPLE_EVOLUTION, expert_id=None, parent_id=None,
        code_version={"commit": "abc", "src": "def", "core": ""})
    assert pinned.code_version["commit"] == "abc"
    again = ExecutionEvidence.from_dict(pinned.to_dict())
    assert again.code_version == {"commit": "abc", "src": "def", "core": ""}
    assert ExecutionEvidence.from_dict({"task": "t"}).code_version == {}      # 旧数据


# --- 命令行工具 ---
def _tool():
    spec = importlib.util.spec_from_file_location("baseline_tool", ROOT / "tools" / "evidence_baseline.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_cli_commit_lookup(tmp_path):
    tool = _tool()
    logs = tmp_path / ".git" / "logs"
    logs.mkdir(parents=True)
    (logs / "HEAD").write_text(
        "0" * 40 + " " + "9cb7f82" + "a" * 33 + " A <a@b> 1795583460 +0800\tcommit: fix(models): 取消总时长上限\n",
        encoding="utf-8")
    sha, since = tool.commit_time("9cb7f82", tmp_path)
    assert sha.startswith("9cb7f82") and since.startswith("2026-11-25T")
    assert tool.commit_time("deadbee", tmp_path) is None


def test_cli_preview_then_apply_then_clear(tmp_path, capsys):
    tool = _tool()
    (tmp_path / "evidence").mkdir()
    rows = {f"e{i}": {"sample_class": "evolution", "fingerprint_tags": ["files"], "status": "ok",
                      "created_at": _iso(24 if i < 3 else 26),
                      "verification": {"status": "verified_failure" if i < 3 else "verified_success"}}
            for i in range(5)}
    (tmp_path / "evidence" / "evidence.json").write_text(json.dumps({"evidence": rows}), encoding="utf-8")
    path = tmp_path / "evidence" / "baselines.json"
    args = ["--data-dir", str(tmp_path), "set", "files", "--since", FIX, "--reason", "已修"]

    assert tool.main(args) == 0 and not path.exists()
    out = capsys.readouterr().out
    assert "只是预览" in out and "100.0%" in out

    assert tool.main(args + ["--apply"]) == 0
    assert load(path)["files"]["reason"] == "已修"
    assert tool.main(["--data-dir", str(tmp_path), "clear", "files", "--apply"]) == 0
    assert load(path) == {}
