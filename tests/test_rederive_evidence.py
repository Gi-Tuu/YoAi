"""tools/rederive_evidence.py：三条规则只改能确定的记录，默认只预览，写入前备份，可重复运行。"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _tool():
    spec = importlib.util.spec_from_file_location("rederive_tool", ROOT / "tools" / "rederive_evidence.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _receipt(ok):
    return {"kind": "receipt", "ok": ok, "summary": "x", "detail": {}}


def _ev(task, created, *, session="s1", tags=(), tools=(), verification=None, final="好的", errors=()):
    return {"status": "ok", "sample_class": "evolution", "session_id": session, "task": task,
            "created_at": created, "fingerprint_tags": list(tags), "tool_calls": list(tools),
            "verification": verification, "final_text_preview": final, "errors": list(errors)}


def _data():
    reason = "部分验收器确认达成、部分未确认"
    return {"evidence": {
        "a": _ev("记住我偏好深色主题", "2026-11-24T01", tags=["memory"], tools=["remember_fact"],
                 verification={"status": "partial", "reason": reason, "evidence": [_receipt(True)]}),
        "b": _ev("再试一次", "2026-11-24T02", tools=["file_list"],
                 verification={"status": "partial", "reason": reason,
                               "evidence": [_receipt(True), _receipt(None)]}),       # 有未知收据：不改
        "c": _ev("？", "2026-11-24T03",                                              # 接话：继承 b
                 verification={"status": "not_verifiable", "reason": "所有验收器均不可判定", "evidence": []}),
        "d": _ev("那看看这个：X:\\sample\\dir", "2026-11-24T04",
                 final="[模型网关错误] HTTP 400：tool_use ids were found without tool_result"),
        "e": _ev("我刚刚上完课，有点累，想随便聊聊天气和周末安排", "2026-11-24T05"),  # 长句：不继承
        "f": _ev("？", "2026-11-24T06", session="s2"),                                # 别的会话、前面没有：不继承
        "g": _ev("解释一下", "2026-11-24T07", final="正文里提到 [模型网关错误] 这几个字"),  # 非开头：不算网关错误
    }, "attributions": {}, "reports": {}}


def test_rules_change_only_what_they_can_prove():
    tool = _tool()
    _, tags_mod, fp_mod = tool.load_rules()
    data = _data()
    assert tool.rederive_verification(data, "now") == ["a"]
    assert data["evidence"]["b"]["verification"]["status"] == "partial"

    assert tool.rederive_gateway(data, tags_mod) == ["d"]
    gw = data["evidence"]["d"]["errors"][0]
    assert gw["stage"] == "gateway" and gw["rederived"] is True
    assert data["evidence"]["g"]["errors"] == []

    changed = set(tool.rederive_tags(data, tags_mod, fp_mod))
    ev = data["evidence"]
    assert ev["a"]["fingerprint_tags"] == ["memory"]
    assert ev["b"]["fingerprint_tags"] == ["files"] and ev["b"]["tag_sources"] == {"files": "tool"}
    assert ev["c"]["fingerprint_tags"] == ["files"] and ev["c"]["tag_sources"] == {"files": "inherited"}
    assert ev["d"]["fingerprint_tags"] == ["files"] and ev["d"]["tag_sources"] == {"files": "text"}  # 盘符路径
    assert "files" not in ev["e"]["fingerprint_tags"]                     # 长句不继承上一条的 files
    assert ev["f"]["fingerprint_tags"] == []
    assert {"b", "c", "d"} <= changed

    # 可重复运行：第二遍什么都不改
    assert tool.rederive_verification(data, "later") == []
    assert tool.rederive_gateway(data, tags_mod) == []
    assert tool.rederive_tags(data, tags_mod, fp_mod) == []


def _receipt_unknown(tool):
    return {"kind": "receipt", "ok": None, "summary": f"{tool}: unknown",
            "detail": {"tool": tool, "status": "unknown"}}


def test_readonly_unknown_rederived_as_failure():
    tool = _tool()
    data = {"evidence": {
        # 只读工具 unknown：改判失败（与 ReceiptVerifier 新口径一致）
        "h": _ev("看看这个文件夹", "2026-12-12T01",
                 verification={"status": "unknown", "reason": "验收器无法确认结果",
                               "evidence": [_receipt_unknown("file_list")]}),
        # partial 且混着成功收据：同样改判，reason 带上只读计数
        "i": _ev("看看里面有什么", "2026-12-12T02",
                 verification={"status": "partial", "reason": "部分验收器确认达成、部分未确认",
                               "evidence": [_receipt(True), _receipt_unknown("file_read")]}),
        # 写工具 unknown：副作用未知，保持无法判定
        "j": _ev("写一下", "2026-12-12T03",
                 verification={"status": "unknown", "reason": "验收器无法确认结果",
                               "evidence": [_receipt_unknown("file_write")]}),
        # 已经是明确失败：不重复处理
        "k": _ev("看看", "2026-12-12T04",
                 verification={"status": "verified_failure", "reason": "存在失败的工具收据：x",
                               "evidence": [_receipt_unknown("file_list")]}),
        # 没有 detail 的收据（旧数据）：不误伤
        "l": _ev("看看", "2026-12-12T05",
                 verification={"status": "unknown", "reason": "验收器无法确认结果",
                               "evidence": [_receipt(None)]}),
    }}
    assert tool.rederive_readonly_unknown(data, "now") == ["h", "i"]
    ev = data["evidence"]
    for eid, frm in (("h", "unknown"), ("i", "partial")):
        v = ev[eid]["verification"]
        assert v["status"] == "verified_failure" and v["confidence"] == 0.9
        assert "只读工具 unknown 按失败计：1 次" in v["reason"]
        assert v["rederived"]["rule"] == "readonly_unknown_is_failure"
        assert v["rederived"]["from_status"] == frm
    assert ev["j"]["verification"]["status"] == "unknown"
    assert ev["k"]["verification"]["status"] == "verified_failure" and "rederived" not in ev["k"]["verification"]
    assert ev["l"]["verification"]["status"] == "unknown"
    # 可重复运行
    assert tool.rederive_readonly_unknown(data, "later") == []


def test_readonly_tools_match_bootstrap():
    """照抄名单与单一事实来源对齐（漂移守护）。"""
    from yoai.bootstrap import READONLY_ALLOWED
    assert _tool().READONLY_TOOLS == READONLY_ALLOWED


def test_dry_run_does_not_write_and_apply_backs_up(tmp_path, capsys):
    tool = _tool()
    path = tmp_path / "evidence" / "evidence.json"
    path.parent.mkdir()
    path.write_text(json.dumps(_data(), ensure_ascii=False), encoding="utf-8")
    original = path.read_text(encoding="utf-8")

    assert tool.main(["--data-dir", str(tmp_path)]) == 0
    assert path.read_text(encoding="utf-8") == original
    assert "只是预览" in capsys.readouterr().out

    assert tool.main(["--data-dir", str(tmp_path), "--apply"]) == 0
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["evidence"]["a"]["verification"]["status"] == "verified_success"
    assert saved["evidence"]["c"]["tag_sources"] == {"files": "inherited"}
    backups = list(path.parent.glob("evidence.json.bak-rederive-*"))
    assert len(backups) == 1 and backups[0].read_text(encoding="utf-8") == original
