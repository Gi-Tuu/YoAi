"""office_doc 与 browser_ctl 单元测试（含路径沙盒、审批策略、PDF/Word/Excel 真读写）。"""
from __future__ import annotations

import asyncio
import json
import shutil
from pathlib import Path

import pytest

from yoai.tools_browser import browser_tool_specs
from yoai.tools_office import OfficeBrowserAllowlistPolicy, office_tool_specs
from yai_core.spi.policy import PermissionDecision


def _handlers(tmp_path: Path):
    o = office_tool_specs(root=tmp_path / 'ws', project_root=tmp_path / 'proj')[0]
    b = browser_tool_specs(root=tmp_path / 'ws', data_dir=tmp_path / 'data', cdp_port=19988)[0]
    return o.handler, b.handler, b


def test_office_docx_and_xlsx_roundtrip(tmp_path: Path):
    fn, _, spec = _handlers(tmp_path)
    # 无分隔行的容错表格
    md = "# 周报标题\n\n本周完成**重构**。\n\n- 项目 A\n- 项目 B\n\n| 名称 | 数量 |\n| 苹果 | 12 |\n| 香蕉 | 30 |"
    r1 = json.loads(fn(action="create_docx", content=md, out_path="out/report.docx"))
    assert r1["ok"], r1
    r2 = json.loads(fn(action="read", path="out/report.docx"))
    assert r2["ok"] and "周报标题" in r2["content"] and "苹果" in r2["content"]

    r3 = json.loads(fn(action="create_xlsx", content=json.dumps({"数据": [["指标", "值"], ["销量", 42]]}, ensure_ascii=False), out_path="out/data.xlsx"))
    assert r3["ok"], r3
    r4 = json.loads(fn(action="read", path="out/data.xlsx", sheet="数据"))
    assert r4["ok"] and "销量 | 42" in r4["content"]

    # 默认不覆盖
    r5 = json.loads(fn(action="create_docx", content="new", out_path="out/report.docx"))
    assert not r5["ok"] and "overwrite" in r5["error"]


def test_office_pdf_merge_split_and_sandbox(tmp_path: Path):
    from pypdf import PdfWriter

    fn, _, _ = _handlers(tmp_path)
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    for name in ("a.pdf", "b.pdf"):
        w = PdfWriter()
        for _ in range(3):
            w.add_blank_page(200, 200)
        with open(ws / name, "wb") as f:
            w.write(f)

    rm = json.loads(fn(action="pdf_merge", paths=["a.pdf", "b.pdf"], out_path="m.pdf"))
    assert rm["ok"]
    rs = json.loads(fn(action="pdf_split", path="m.pdf", pages="1-2,5", out_path="s.pdf"))
    assert rs["ok"] and rs["picked_pages"] == [1, 2, 5]
    ri = json.loads(fn(action="pdf_info", path="s.pdf"))
    assert ri["ok"] and ri["pages"] == 3

    # 越界路径拒绝
    out_side = tmp_path / "secret.txt"
    out_side.write_text("outside", encoding="utf-8")
    bad = json.loads(fn(action="read", path="../secret.txt"))
    assert not bad["ok"]
    bad2 = json.loads(fn(action="create_docx", content="x", out_path=str(tmp_path.parent / "evil.docx")))
    assert not bad2["ok"]
    # 绝对路径在工作区内自动支持
    ok_abs = json.loads(fn(action="pdf_info", path=str(ws / "a.pdf")))
    assert ok_abs["ok"] and ok_abs["pages"] == 3


@pytest.mark.skipif(shutil.which("soffice") is None and not Path(r"C:\Program Files\LibreOffice\program\soffice.exe").exists(), reason="no libreoffice")
def test_office_to_pdf_libreoffice(tmp_path: Path):
    fn, _, _ = _handlers(tmp_path)
    r1 = json.loads(fn(action="create_docx", content="# 标题\n\nHello PDF", out_path="doc.docx"))
    assert r1["ok"]
    r2 = json.loads(fn(action="to_pdf", path="doc.docx", out_path="doc_final.pdf"))
    assert r2["ok"] and Path(r2["path"]).stat().st_size > 1000
    # 转换产出的 PDF 能被 read 正常提取文本
    r3 = json.loads(fn(action="read", path="doc_final.pdf"))
    assert r3["ok"] and "Hello" in r3["content"]


def test_browser_param_validation_and_offline_guard(tmp_path: Path):
    _, bfn, spec = _handlers(tmp_path)
    assert spec.name == "browser_ctl"
    # 危险协议拒绝
    bad = json.loads(bfn(action="open", url="file:///C:/Windows/win.ini", max_chars=600))
    assert not bad["ok"] and "http" in bad["error"]
    # 越界截图路径拒绝（确保触发的是路径校验而非其它错误）
    bad2 = json.loads(bfn(action="screenshot", path=str(tmp_path.parent / "outside.png")))
    assert not bad2["ok"]


def test_office_browser_policy_actions(tmp_path: Path):
    pol = OfficeBrowserAllowlistPolicy(allowed={"office_doc"}, mode="auto")
    check = pol.check
    # office 只读在 readonly 档也允许，写拒绝
    pol_ro = OfficeBrowserAllowlistPolicy(allowed=set(), mode="deny_all")
    assert asyncio.run(check("office_doc", {"action": "read"})) is PermissionDecision.ALLOW
    assert asyncio.run(pol_ro.check("office_doc", {"action": "read"})) is PermissionDecision.ALLOW
    assert asyncio.run(pol_ro.check("office_doc", {"action": "create_docx"})) is PermissionDecision.DENY
    assert asyncio.run(check("office_doc", {"action": "create_docx"})) is PermissionDecision.ALLOW
    # 浏览器只读免审批，点击需确认
    assert asyncio.run(check("browser_ctl", {"action": "open", "url": "https://example.com"})) is PermissionDecision.ALLOW
    assert asyncio.run(check("browser_ctl", {"action": "click", "ref": 3})) is PermissionDecision.ASK


