"""Office / PDF 深度处理工具（合并为单工具 `office_doc`，action 驱动，2026-12-26）。

设计目标：
- 单工具多动作：read / create_docx / create_xlsx / pdf_info / pdf_merge / pdf_split / to_pdf，
  控制常驻工具数量，同时让模型不必为处理文档绕 shell_run 反复弹审批。
- 零脆弱编译依赖：PDF 用 pypdf（纯 Python），Excel 用 openpyxl（纯 Python），Word 读写用标准库
  zipfile + xml.etree.ElementTree 直接构造合法 OOXML（无需 lxml/python-docx），Office 转 PDF 调
  本机 LibreOffice headless（子进程带 CREATE_NO_WINDOW 不弹黑窗）。
- 路径沙盒：允许工作区与项目根内读写（相对路径基于工作区解析；绝对路径必须落在允许根内），
  默认不覆盖已有文件（overwrite=True 才覆盖），拒绝可执行后缀写入。
"""
from __future__ import annotations

import json
import re
import subprocess
import zipfile
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

from yai_core import build_spec
from yai_core.policy import AllowlistPolicy
from yai_core.spi.policy import PermissionDecision

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_FORBID_EXT = {".exe", ".bat", ".cmd", ".ps1", ".dll", ".msi", ".sh", ".lnk", ".com"}
_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


class OfficeBrowserAllowlistPolicy(AllowlistPolicy):
    """默认 smart/auto 档下按 action 粒度控制 Office 与浏览器工具审批：

    - office_doc：只读与沙盒内写入均自动放行（写落点严格限制在 workspace/project_root，无 shell 注入）；
      manual 档尊重用户「事事确认」设置（只读 action 仍免审批），readonly 档只允许只读 action。
    - browser_ctl：open/snapshot/tabs/screenshot/scroll 免审批（与 web_fetch/open_url 同级）；
      click/type/press 等可能触发网页真实副作用（发消息、提交表单、发帖）的动作保留 ASK 确认（allow_all 档除外）。
    """

    _OFFICE_READ = {"read", "pdf_info"}
    _BROWSER_READONLY = {"open", "snapshot", "tabs", "screenshot", "scroll", "switch"}

    async def check(self, tool_name: str, arguments: dict) -> PermissionDecision:
        args = arguments or {}
        act = str(args.get("action") or "").strip().lower()
        if tool_name == "office_doc":
            if act in self._OFFICE_READ:
                return PermissionDecision.ALLOW
            if self.mode == "allow_all" or (self.mode == "auto" and "office_doc" in self.allowed):
                return PermissionDecision.ALLOW
            return await super().check(tool_name, arguments)
        if tool_name == "browser_ctl":
            if self.mode == "allow_all" or tool_name in self.allowed:
                return PermissionDecision.ALLOW
            if act in self._BROWSER_READONLY and self.mode != "deny_all":
                return PermissionDecision.ALLOW
            return await super().check(tool_name, arguments)
        if tool_name == "workbench_query":
            # 纯只读查询：full / smart / readonly 档均免审批；manual 档尊重用户事事确认设置
            if self.mode == "allow_all" or self.mode == "deny_all" or "workbench_query" in self.allowed:
                return PermissionDecision.ALLOW
            return await super().check(tool_name, arguments)
        if tool_name == "workbench_action":
            # 只读档拒绝一切写；manual 档事事确认；smart 档放行日常轻写、确认批量/删除类；
            # full 档放行常规写，敏感动作（删钥匙/删备忘/改模型钥匙/带钥匙跑命令）由 gate 抬为强制审批。
            if self.mode == "deny_all":
                return PermissionDecision.DENY
            if self.mode == "auto" and not self.allowed:
                return PermissionDecision.ASK
            if self.mode == "auto":
                smart_ask = (
                    (act == "traffic_save_repo" and str(args.get("content") or "").strip().lower() in ("remove", "del", "delete"))
                    or act == "traffic_set_repos"
                    or (act == "note_sync" and bool(args.get("refresh_db")))
                    or act in ("memo_delete", "note_delete_comment", "key_delete", "key_exec", "key_to_model")
                )
                return PermissionDecision.ASK if smart_ask else PermissionDecision.ALLOW
            return PermissionDecision.ALLOW
        if tool_name == "connector_query":
            # 外部连接器纯只读查询：只读档/智能档/完全访问均免审批（Token 不返回明文），手动档事事确认
            if self.mode == "allow_all" or self.mode == "deny_all" or "connector_query" in self.allowed:
                return PermissionDecision.ALLOW
            return await super().check(tool_name, arguments)
        if tool_name == "connector_action":
            # 只读档一律拒绝写；manual 档事事确认；smart 档放行普通轻写（建 issue/评论/标签/建 PR），
            # merge_pull / close_pull / 关 issue / 直写默认分支确认（另由 gate 保证全档位强确认不降级）。
            op = str(args.get("op") or "").strip().lower()
            if self.mode == "deny_all":
                return PermissionDecision.DENY
            if self.mode == "auto" and not self.allowed:
                return PermissionDecision.ASK
            if self.mode == "auto":
                smart_ask = (
                    op in ("merge_pull", "close_pull")
                    or (op == "update_issue" and str(args.get("state") or "").strip().lower() in ("close", "closed"))
                    or (op == "write_file" and str(args.get("branch") or "").strip().lower() in ("", "main", "master"))
                    or op in ("trigger_deploy", "restart_service", "suspend_service", "resume_service", "delete_object")
                )
                return PermissionDecision.ASK if smart_ask else PermissionDecision.ALLOW
            return PermissionDecision.ALLOW
        return await super().check(tool_name, arguments)


# ---------------------------------------------------------------------
# 路径安全
# ---------------------------------------------------------------------

def _resolve_path(raw: str, roots: list[Path], must_exist: bool = False) -> Path:
    s = str(raw or "").strip()
    if not s:
        raise ValueError("path 不能为空")
    p = Path(s)
    if p.is_absolute():
        rp = p.resolve()
        if not any(_inside(rp, r) for r in roots):
            raise ValueError(f"绝对路径 {s} 不在允许的工作目录内（允许：{[str(r) for r in roots]}）")
    else:
        # 相对路径优先在第一个根目录下找；若只读文件在其它根存在也可读
        cand = (roots[0] / p).resolve()
        if must_exist and not cand.exists():
            for r in roots[1:]:
                alt = (r / p).resolve()
                if alt.exists() and _inside(alt, r):
                    cand = alt
                    break
        rp = cand
        if not any(_inside(rp, r) for r in roots):
            raise ValueError(f"相对路径 {s} 解析后越出工作目录：{rp}")
    if rp.suffix.lower() in _FORBID_EXT:
        raise ValueError(f"office_doc 不支持写入可执行/脚本后缀 {rp.suffix}")
    if must_exist and not rp.exists():
        raise FileNotFoundError(f"文件不存在：{rp}")
    return rp


def _inside(child: Path, root: Path) -> bool:
    try:
        child.relative_to(root)
        return True
    except ValueError:
        return False


def _check_out(out: Path, overwrite: bool) -> None:
    if out.exists() and not overwrite:
        raise FileExistsError(f"目标文件已存在：{out}（如需覆盖请传 overwrite=True，或换一个新文件名）")
    out.parent.mkdir(parents=True, exist_ok=True)


# ---------------------------------------------------------------------
# Word (.docx) 标准库读写
# ---------------------------------------------------------------------

def _docx_paragraphs_xml(md_text: str) -> str:
    """把简洁 Markdown 转成 Word w:body 内的段落与表格 XML。"""
    lines = md_text.replace("\r\n", "\n").split("\n")
    body_parts: list[str] = []
    i = 0
    ns = _W_NS

    def runs(text: str, bold_default: bool = False) -> str:
        # 支持 **bold** 行内加粗
        segs = re.split(r"(\*\*.+?\*\*)", text)
        out = []
        for seg in segs:
            if not seg:
                continue
            b = bold_default
            if seg.startswith("**") and seg.endswith("**") and len(seg) >= 4:
                seg = seg[2:-2]
                b = True
            rpr = "<w:rPr><w:b/></w:rPr>" if b else ""
            out.append(f'<w:r>{rpr}<w:t xml:space="preserve">{escape(seg)}</w:t></w:r>')
        return "".join(out) or '<w:r><w:t xml:space="preserve"></w:t></w:r>'

    def para(text: str, style: str = "", list_bullet: bool = False, bold: bool = False) -> str:
        ppr_inner = ""
        if style:
            ppr_inner += f'<w:pStyle w:val="{style}"/>'
        if list_bullet:
            ppr_inner += '<w:ind w:left="420" w:hanging="210"/>'
        ppr = f"<w:pPr>{ppr_inner}</w:pPr>" if ppr_inner else ""
        prefix = "• " if list_bullet else ""
        return f"<w:p>{ppr}{runs(prefix + text, bold_default=bold)}</w:p>"

    def table(rows: list[list[str]]) -> str:
        if not rows:
            return ""
        ncols = max(len(r) for r in rows)
        tbl_pr = (
            "<w:tblPr><w:tblW w:w=\"0\" w:type=\"auto\"/>"
            "<w:tblBorders>"
            "<w:top w:val=\"single\" w:sz=\"4\" w:color=\"999999\"/>"
            "<w:left w:val=\"single\" w:sz=\"4\" w:color=\"999999\"/>"
            "<w:bottom w:val=\"single\" w:sz=\"4\" w:color=\"999999\"/>"
            "<w:right w:val=\"single\" w:sz=\"4\" w:color=\"999999\"/>"
            "<w:insideH w:val=\"single\" w:sz=\"4\" w:color=\"999999\"/>"
            "<w:insideV w:val=\"single\" w:sz=\"4\" w:color=\"999999\"/>"
            "</w:tblBorders></w:tblPr>"
        )
        grid = "<w:tblGrid>" + "".join('<w:gridCol w:w="2000"/>' for _ in range(ncols)) + "</w:tblGrid>"
        trs = []
        for ridx, r in enumerate(rows):
            cells = []
            for c in r + [""] * (ncols - len(r)):
                cells.append(f"<w:tc><w:tcPr><w:tcW w:w=\"2000\" w:type=\"dxa\"/></w:tcPr>{para(c, bold=(ridx == 0))}</w:tc>")
            trs.append("<w:tr>" + "".join(cells) + "</w:tr>")
        return f"<w:tbl>{tbl_pr}{grid}{''.join(trs)}</w:tbl>{para('')}"

    while i < len(lines):
        ln = lines[i].rstrip()
        s = ln.strip()
        if not s:
            i += 1
            continue
        # markdown 表格块（容错：允许模型省略 |---| 分隔行）
        if s.startswith("|") and "|" in s[1:] and i + 1 < len(lines) and lines[i + 1].strip().startswith("|") and "|" in lines[i + 1].strip()[1:]:
            rows = []
            if not re.match(r"^\s*\|[\s:\-|]+\|\s*$", s):
                rows.append([c.strip() for c in s.strip("|").split("|")])
            i += 1
            if i < len(lines) and re.match(r"^\s*\|[\s:\-|]+\|\s*$", lines[i]):
                i += 1  # 跳过对齐分隔行
            while i < len(lines) and lines[i].strip().startswith("|") and "|" in lines[i].strip()[1:]:
                if not re.match(r"^\s*\|[\s:\-|]+\|\s*$", lines[i]):
                    rows.append([c.strip() for c in lines[i].strip().strip("|").split("|")])
                i += 1
            body_parts.append(table(rows))
            continue
        m_h = re.match(r"^(#{1,4})\s+(.*)$", s)
        if m_h:
            lvl = len(m_h.group(1))
            body_parts.append(para(m_h.group(2), style=f"Heading{min(lvl, 3)}"))
        elif re.match(r"^[-*•]\s+", s):
            body_parts.append(para(re.sub(r"^[-*•]\s+", "", s), list_bullet=True))
        elif re.match(r"^\d+[.)]\s+", s):
            body_parts.append(para(s))
        else:
            body_parts.append(para(s))
        i += 1
    return "".join(body_parts)


def _write_docx(out: Path, md_text: str) -> None:
    ns = _W_NS
    body = _docx_paragraphs_xml(md_text)
    sect = '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440"/></w:sectPr>'
    doc_xml = f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document xmlns:w="{ns}"><w:body>{body}{sect}</w:body></w:document>'
    styles_xml = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:styles xmlns:w="{ns}">'
        f'<w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:eastAsia="Microsoft YaHei"/><w:sz w:val="22"/></w:rPr></w:rPrDefault></w:docDefaults>'
        '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>'
        '<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:basedOn w:val="Normal"/><w:pPr><w:spacing w:before="240" w:after="120"/></w:pPr><w:rPr><w:b/><w:sz w:val="32"/></w:rPr></w:style>'
        '<w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/><w:basedOn w:val="Normal"/><w:pPr><w:spacing w:before="200" w:after="100"/></w:pPr><w:rPr><w:b/><w:sz w:val="28"/></w:rPr></w:style>'
        '<w:style w:type="paragraph" w:styleId="Heading3"><w:name w:val="heading 3"/><w:basedOn w:val="Normal"/><w:pPr><w:spacing w:before="160" w:after="80"/></w:pPr><w:rPr><w:b/><w:sz w:val="24"/></w:rPr></w:style>'
        '</w:styles>'
    )
    ct_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
        '</Types>'
    )
    rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
        '</Relationships>'
    )
    doc_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        '</Relationships>'
    )
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", ct_xml)
        zf.writestr("_rels/.rels", rels_xml)
        zf.writestr("word/document.xml", doc_xml)
        zf.writestr("word/styles.xml", styles_xml)
        zf.writestr("word/_rels/document.xml.rels", doc_rels)


def _read_docx(path: Path) -> str:
    with zipfile.ZipFile(path) as zf:
        xml_bytes = zf.read("word/document.xml")
    root = ET.fromstring(xml_bytes)
    out_lines: list[str] = []

    def node_text(el: ET.Element) -> str:
        return "".join(t.text or "" for t in el.iter(f"{{{_W_NS}}}t")).strip()

    body = root.find(f"{{{_W_NS}}}body")
    children = list(body) if body is not None else list(root)
    for child in children:
        tag = child.tag.split("}")[-1]
        if tag == "p":
            txt = node_text(child)
            if not txt:
                continue
            style_el = child.find(f".//{{{_W_NS}}}pStyle")
            style_val = style_el.get(f"{{{_W_NS}}}val", "") if style_el is not None else ""
            if style_val.lower().startswith("heading"):
                out_lines.append(f"[标题 {style_val}] {txt}")
            else:
                out_lines.append(txt)
        elif tag == "tbl":
            out_lines.append("[表格开始]")
            for tr in child.findall(f".//{{{_W_NS}}}tr"):
                cells = [node_text(tc) for tc in tr.findall(f"./{{{_W_NS}}}tc")]
                out_lines.append(" | ".join(cells))
            out_lines.append("[表格结束]")
    return "\n".join(out_lines)


# ---------------------------------------------------------------------
# LibreOffice headless 转换
# ---------------------------------------------------------------------

def _find_soffice() -> str | None:
    import shutil
    exe = shutil.which("soffice")
    if exe:
        return exe
    for cand in (
        r"C:\Program Files\LibreOffice\program\soffice.exe",
        r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
    ):
        if Path(cand).exists():
            return cand
    return None


def _libreoffice_convert_to_pdf(src: Path, out_dir: Path, timeout_s: int = 90) -> Path:
    soffice = _find_soffice()
    if not soffice:
        raise RuntimeError("未找到 LibreOffice（soffice），无法执行 Office 转 PDF；请安装 LibreOffice 或直接使用 create_docx 交付 Word 文件")
    out_dir.mkdir(parents=True, exist_ok=True)
    # 隔离用户配置目录避免占用正在运行的 LibreOffice 窗口 profile
    import tempfile
    prof_dir = Path(tempfile.mkdtemp(prefix="yoai-lo-profile-")).as_uri()
    cmd = [
        soffice, f"-env:UserInstallation={prof_dir}", "--headless", "--norestore",
        "--convert-to", "pdf", "--outdir", str(out_dir), str(src),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s, creationflags=_NO_WINDOW)
    expected = (out_dir / (src.stem + ".pdf")).resolve()
    if not expected.exists():
        raise RuntimeError(f"LibreOffice 转换未产出 PDF（exit={res.returncode}）：{(res.stderr or res.stdout)[:300]}")
    return expected


# ---------------------------------------------------------------------
# 主工具
# ---------------------------------------------------------------------

def office_tool_specs(root: str | Path | None = None, data_dir: Any = None,
                      project_root: str | Path | None = None) -> list[Any]:
    base_root = Path(root or Path.cwd()).resolve()
    base_root.mkdir(parents=True, exist_ok=True)
    roots = [base_root]
    if project_root:
        pr = Path(project_root).resolve()
        if pr.exists() and pr not in roots:
            roots.append(pr)

    def office_doc(
        action: str,
        path: str = "",
        out_path: str = "",
        content: str = "",
        paths: list[str] | None = None,
        pages: str = "",
        sheet: str = "",
        overwrite: bool = False,
        max_chars: int = 20000,
    ) -> str:
        """Office 与 PDF 深度处理（单工具多动作，免写 shell 命令）。

        action 取值与参数：
        - read：读取 .docx/.xlsx/.pdf/.csv/.txt 内容（用 path，max_chars 控制最大字符；Excel 可传 sheet 指定工作表名）
        - create_docx：用 Markdown（标题#/列表-/表格|a|b|/加粗**）生成 Word，内容传 content，保存到 out_path（或 path）
        - create_xlsx：生成 Excel，content 传 JSON 二维数组如 [["姓名","分数"],["张三",90]] 或多表 {"Sheet1":[[...]]}，保存到 out_path（或 path）
        - pdf_info：查看 PDF 页数与基本信息（用 path）
        - pdf_merge：按顺序合并多个 PDF，文件列表传 paths，输出传 out_path
        - pdf_split：按页码提取部分 PDF 页面，path 为源文件，pages 形如 "1-3,5"（从 1 开始），输出传 out_path
        - to_pdf：把 Word/Excel/CSV 转成 PDF（调 LibreOffice），输入 path，可选指定输出 out_path
        默认不覆盖已有文件（overwrite=True 可覆盖）。
        """
        try:
            act = (action or "").strip().lower()
            if act == "read":
                p = _resolve_path(path, roots, must_exist=True)
                ext = p.suffix.lower()
                cap = max(1000, min(int(max_chars or 20000), 60000))
                meta: dict[str, Any] = {}
                if ext == ".docx":
                    text = _read_docx(p)
                    kind = "docx"
                elif ext == ".xlsx":
                    from openpyxl import load_workbook
                    wb = load_workbook(p, read_only=True, data_only=False)
                    names = list(wb.sheetnames)
                    meta["sheets"] = names
                    if sheet and sheet in names:
                        use_sheets = [sheet]
                    else:
                        use_sheets = names
                    parts = []
                    for sn in use_sheets:
                        ws = wb[sn]
                        parts.append(f"[Sheet: {sn}]")
                        for r_idx, row in enumerate(ws.iter_rows(values_only=True)):
                            if r_idx >= 200:
                                parts.append("...(该表超过 200 行，已截断显示)")
                                break
                            if any(v is not None for v in row):
                                vals = ["" if v is None else str(v) for v in row]
                                parts.append(" | ".join(vals).rstrip(" |"))
                    wb.close()
                    text = "\n".join(parts)
                    kind = "xlsx"
                elif ext == ".pdf":
                    from pypdf import PdfReader
                    reader = PdfReader(str(p))
                    meta["pages"] = len(reader.pages)
                    if reader.is_encrypted:
                        try:
                            reader.decrypt("")
                        except Exception:
                            pass
                    parts = []
                    for idx, pg in enumerate(reader.pages[:200]):
                        t = pg.extract_text() or ""
                        parts.append(f"--- Page {idx + 1} ---\n{t}")
                    text = "\n".join(parts)
                    kind = "pdf"
                elif ext in (".csv", ".txt", ".md", ".json", ".xml", ".html", ".htm"):
                    text = p.read_text(encoding="utf-8", errors="replace")
                    kind = ext.lstrip(".")
                else:
                    return json.dumps({"ok": False, "error": f"read 不支持后缀 {ext}，支持 .docx/.xlsx/.pdf/.csv/.txt"}, ensure_ascii=False)
                truncated = len(text) > cap
                if truncated:
                    text = text[:cap]
                meta.update({"ok": True, "action": "read", "path": str(p), "type": kind,
                             "chars": len(text), "truncated": truncated, "content": text})
                return json.dumps(meta, ensure_ascii=False)

            if act == "create_docx":
                out = _resolve_path(out_path or path, roots)
                _check_out(out, overwrite)
                if not out.suffix.lower() == ".docx":
                    out = out.with_suffix(".docx")
                _write_docx(out, content or "")
                # 校验生成 zip 可读
                with zipfile.ZipFile(out) as zf:
                    zf.testzip()
                return json.dumps({"ok": True, "action": act, "path": str(out), "bytes": out.stat().st_size,
                                   "hint": "Word 已生成；如需 PDF 可再调用 action='to_pdf'"}, ensure_ascii=False)

            if act == "create_xlsx":
                from openpyxl import Workbook
                from openpyxl.styles import Font
                out = _resolve_path(out_path or path, roots)
                _check_out(out, overwrite)
                if out.suffix.lower() != ".xlsx":
                    out = out.with_suffix(".xlsx")
                try:
                    data = json.loads(content or "[]")
                except json.JSONDecodeError as exc:
                    return json.dumps({"ok": False, "error": f"create_xlsx 的 content 必须是合法 JSON：{exc}"}, ensure_ascii=False)
                wb = Workbook()
                wb.remove(wb.active)
                if isinstance(data, dict):
                    sheets_map = data
                elif isinstance(data, list):
                    sheets_map = {"Sheet1": data}
                else:
                    return json.dumps({"ok": False, "error": "content JSON 应为二维数组或多工作表对象"}, ensure_ascii=False)
                for name, rows in list(sheets_map.items())[:20]:
                    safe_name = str(name)[:31].replace("/", "_") or "Sheet"
                    ws = wb.create_sheet(title=safe_name)
                    if not isinstance(rows, list):
                        continue
                    for r in rows[:10000]:
                        if isinstance(r, list):
                            ws.append(r)
                        else:
                            ws.append([r])
                    if ws.max_row >= 1:
                        for cell in ws[1]:
                            cell.font = Font(bold=True)
                        ws.freeze_panes = "A2"
                    for col in ws.columns:
                        try:
                            letter = col[0].column_letter
                            width = max((len(str(c.value or "")) for c in col[:200]), default=8)
                            ws.column_dimensions[letter].width = min(50, max(10, width * 1.6))
                        except Exception:
                            pass
                if not wb.sheetnames:
                    wb.create_sheet("Sheet1")
                out.parent.mkdir(parents=True, exist_ok=True)
                wb.save(out)
                return json.dumps({"ok": True, "action": act, "path": str(out), "sheets": wb.sheetnames,
                                   "bytes": out.stat().st_size}, ensure_ascii=False)

            if act == "pdf_info":
                from pypdf import PdfReader
                p = _resolve_path(path, roots, must_exist=True)
                reader = PdfReader(str(p))
                encrypted = reader.is_encrypted
                return json.dumps({
                    "ok": True, "action": act, "path": str(p), "pages": len(reader.pages),
                    "bytes": p.stat().st_size, "encrypted": encrypted,
                    "metadata": {str(k): str(v) for k, v in (reader.metadata or {}).items()} if not encrypted else {},
                }, ensure_ascii=False)

            if act == "pdf_merge":
                from pypdf import PdfReader, PdfWriter
                if not paths or len(paths) < 2:
                    return json.dumps({"ok": False, "error": "pdf_merge 需要 paths 列表至少给出 2 个 PDF 文件"}, ensure_ascii=False)
                srcs = [_resolve_path(x, roots, must_exist=True) for x in paths]
                out = _resolve_path(out_path, roots)
                _check_out(out, overwrite)
                writer = PdfWriter()
                for s in srcs:
                    if s.suffix.lower() != ".pdf":
                        raise ValueError(f"合并输入必须是 PDF，收到 {s.name}")
                    writer.append(str(s))
                writer.write(str(out))
                writer.close()
                return json.dumps({"ok": True, "action": act, "path": str(out), "inputs": len(srcs), "bytes": out.stat().st_size}, ensure_ascii=False)

            if act == "pdf_split":
                from pypdf import PdfReader, PdfWriter
                p = _resolve_path(path, roots, must_exist=True)
                out = _resolve_path(out_path, roots)
                _check_out(out, overwrite)
                reader = PdfReader(str(p))
                total = len(reader.pages)
                idx_set: list[int] = []
                for seg in re.split(r"[,，\s]+", (pages or "").strip()):
                    if not seg:
                        continue
                    if "-" in seg or "~" in seg:
                        a, b = re.split(r"[-~]", seg)[:2]
                        start, end = int(a), int(b)
                        for n in range(min(start, end), max(start, end) + 1):
                            if 1 <= n <= total and (n - 1) not in idx_set:
                                idx_set.append(n - 1)
                    else:
                        n = int(seg)
                        if 1 <= n <= total and (n - 1) not in idx_set:
                            idx_set.append(n - 1)
                if not idx_set:
                    return json.dumps({"ok": False, "error": f"pages 解析为空或超出页数范围（该 PDF 共 {total} 页），请传形如 1-3,5 的页码"}, ensure_ascii=False)
                writer = PdfWriter()
                for i in idx_set:
                    writer.add_page(reader.pages[i])
                writer.write(str(out))
                writer.close()
                return json.dumps({"ok": True, "action": act, "path": str(out), "picked_pages": [i + 1 for i in idx_set],
                                   "total_pages": total}, ensure_ascii=False)

            if act == "to_pdf":
                src = _resolve_path(path, roots, must_exist=True)
                if out_path:
                    out_target = _resolve_path(out_path, roots)
                    _check_out(out_target, overwrite)
                    target_dir = out_target.parent
                else:
                    target_dir = src.parent
                produced = _libreoffice_convert_to_pdf(src, target_dir)
                if out_path and produced.resolve() != out_target.resolve():
                    if out_target.exists() and not overwrite:
                        raise FileExistsError(f"目标 PDF 已存在：{out_target}")
                    produced.replace(out_target)
                    produced = out_target
                return json.dumps({"ok": True, "action": act, "path": str(produced), "bytes": produced.stat().st_size}, ensure_ascii=False)

            return json.dumps({
                "ok": False,
                "error": f"未知 action={action!r}。支持：read / create_docx / create_xlsx / pdf_info / pdf_merge / pdf_split / to_pdf",
            }, ensure_ascii=False)
        except Exception as exc:  # noqa: BLE001
            hint = "检查 path 是否在工作目录内、页码是否超出 PDF 总页数、目标文件是否已存在（可加 overwrite=True）。"
            return json.dumps({"ok": False, "action": action, "error": f"{type(exc).__name__}: {exc}", "hint": hint}, ensure_ascii=False)

    spec = build_spec(office_doc)
    from dataclasses import replace as _dc_replace
    schema = dict(spec.input_schema)
    props = {k: dict(v) for k, v in (schema.get("properties") or {}).items()}
    param_hints = {
        "action": "操作：read(读文档) / create_docx(Markdown生成Word) / create_xlsx(JSON生成Excel) / pdf_info(页数信息) / pdf_merge(合并PDF,paths+out_path) / pdf_split(拆页,pages如1-3,5) / to_pdf(Office转PDF)",
        "path": "源文件路径（read/pdf_info/pdf_split/to_pdf 用，或 create_* 的输出路径）",
        "out_path": "输出文件保存路径（create_*/pdf_merge/pdf_split/to_pdf 用）",
        "content": "create_docx 传 Markdown（#标题/-列表/|表格|/**加粗**）；create_xlsx 传 JSON 二维数组或多表 JSON 对象",
        "paths": "pdf_merge 的多个输入 PDF 路径列表（按顺序合并）",
        "pages": "pdf_split 要提取的页码，形如 '1-3,5'（从 1 开始）",
        "sheet": "read 读取 Excel 时指定工作表名（可选）",
        "overwrite": "目标已存在时是否覆盖，默认 False（不覆盖并报错）",
        "max_chars": "read 最大返回字符数，默认 20000",
    }
    for k, txt in param_hints.items():
        if k in props:
            props[k]["description"] = txt
    schema["properties"] = props
    return [_dc_replace(
        spec,
        description=(
            "Office 与 PDF 深度处理（单工具多动作，免写 shell 命令）。"
            "支持读 docx/xlsx/pdf/csv、Markdown 生成 Word、JSON 生成 Excel、PDF 合并/拆页/查页数、Office 转 PDF。"
        ),
        input_schema=schema,
    )]
