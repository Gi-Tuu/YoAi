"""工具错误先诊断再回传：给模型高密度短摘要，原文存句柄按需回读。

设计目标（不降低回复质量红线）：
- 短错误（<=260 字符且非大段堆栈/多层 JSON 包装）尽量保留原文，不画蛇添足；
- 长报错（traceback 全文、网关 HTML/多层 JSON 包装、命令长 stderr）先由程序本地归类：
  区分 429 IP 限速 vs 配额/频率限速、401/403 认证、模型维护 503、超时、参数校验、
  路径不存在、权限拒绝、Python 代码异常（提取关键文件行号+最后一行异常）；
- 原文完整写入 tool_output_store 句柄，模型需要细节时用现成的只读工具
  ``read_tool_output(handle=...)`` 按需读取，不新增常驻工具 schema；
- UI / 审计事件流里的原始报错不动，仍展示完整错误详情。
"""
from __future__ import annotations

import html
import json
import re
from pathlib import Path
from typing import Any

_HTML_TAG_RE = re.compile(r"<[^>]{1,200}>")
_WS_RE = re.compile(r"\s+")
_HTTP_CODE_RE = re.compile(
    r"(?:HTTP\s*|http_status[\"'\s:=]+|status[\"'\s:=]+|状态码[：:\s]*|错误[码\s]*[（(]?|（)(\d{3})(?:\)|）|\b)?",
    re.IGNORECASE,
)
_BIZ_CODE_RE = re.compile(r'"?code"?\s*[:=]\s*"?([a-zA-Z][a-zA-Z0-9_]{2,60})"?')
_FILE_LINE_RE = re.compile(r'File\s+"([^"]+)",\s+line\s+(\d+)')
_PY_EXC_LINE_RE = re.compile(
    r"^([A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception|Warning|Exit|Interrupt)|"
    r"KeyboardInterrupt|SystemExit|TimeoutError)\s*:\s*(.*)$"
)
_PARAM_NAME_RE = re.compile(r"'([a-zA-Z_][a-zA-Z0-9_]*)'")


def _unwrap_message(text: str, depth: int = 0) -> tuple[str, str]:
    """剥掉多层 JSON / {'message': ...} 包装壳，返回 (核心 message, 业务 code)。"""
    s = str(text or "").strip()
    code = ""
    if depth >= 4 or len(s) < 2:
        return s, code
    # 带前缀的网关包装，例如：网关服务错误（503）：{"error":{...}}
    brace = s.find("{")
    if 0 < brace <= 90 and s.endswith("}"):
        prefix = s[:brace].strip()
        inner, c0 = _unwrap_message(s[brace:], depth + 1)
        m_code = _BIZ_CODE_RE.search(s[brace:])
        code = c0 or (m_code.group(1) if m_code else "")
        return f"{prefix} {inner}".strip(), code
    # Python repr 风格 {'message': '...', 'code': '...'}
    if s.startswith("{") and s.endswith("}"):
        obj: Any = None
        try:
            obj = json.loads(s)
        except Exception:  # noqa: BLE001
            # 容错提取 "code": "xxx" 与 "message": "..."
            m_code = _BIZ_CODE_RE.search(s)
            if m_code:
                code = m_code.group(1)
            m_msg = re.search(r'"message"\s*:\s*"((?:[^"\\]|\\.)*)"', s)
            if m_msg:
                try:
                    msg = json.loads('"' + m_msg.group(1) + '"')
                except Exception:  # noqa: BLE001
                    msg = m_msg.group(1)
                inner, c2 = _unwrap_message(msg, depth + 1)
                return inner, (code or c2)
            return s, code
        if isinstance(obj, dict):
            c = obj.get("code") or obj.get("error_code")
            if isinstance(c, str) and c and not c.isdigit():
                code = c
            elif isinstance(obj.get("error"), dict):
                c2 = obj["error"].get("code")
                if isinstance(c2, str) and c2:
                    code = c2
            for key in ("message", "detail", "error", "msg"):
                val = obj.get(key)
                if isinstance(val, str) and val.strip():
                    inner, c3 = _unwrap_message(val, depth + 1)
                    return inner, (code or c3)
                if isinstance(val, dict):
                    inner, c3 = _unwrap_message(json.dumps(val, ensure_ascii=False), depth + 1)
                    return inner, (code or c3)
    return s, code


def _clean_cause(raw: str, limit: int = 130) -> str:
    s = re.sub(r"网关服务错误[（(](\d{3})[)）]\s*[：:]\s*", r"HTTP \1: ", raw or "")
    s = _HTML_TAG_RE.sub(" ", s)
    s = html.unescape(s)
    s = _WS_RE.sub(" ", s).strip()
    if len(s) > limit:
        s = s[: limit - 1].rstrip() + "…"
    return s


def _extract_http_status(text: str) -> int | None:
    m = _HTTP_CODE_RE.search(text)
    if m:
        n = int(m.group(1))
        if 100 <= n <= 599:
            return n
    # 裸 429/503 常见写法兜底
    for code in (401, 403, 404, 408, 429, 500, 502, 503, 504):
        if re.search(rf"(?<!\d){code}(?!\d)", text):
            return code
    return None


def _extract_python_failure(text: str) -> tuple[str, str] | None:
    if "Traceback (most recent call last)" not in text and not _PY_EXC_LINE_RE.search(text.strip()):
        return None
    files = _FILE_LINE_RE.findall(text)
    loc = ""
    if files:
        fname, line_no = files[-1]
        short = fname.replace("\\", "/").split("/")[-1]
        loc = f"{short}:{line_no}"
    exc_msg = ""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    for ln in reversed(lines):
        if ln.startswith("File ") or ln.startswith("^"):
            continue
        m = _PY_EXC_LINE_RE.match(ln)
        if m:
            exc_msg = f"{m.group(1)}: {m.group(2)}".strip()
            break
    if not exc_msg:
        # 最后一行非栈帧文本兜底
        for ln in reversed(lines):
            if not ln.startswith(("File ", "|", "^", "Traceback")):
                exc_msg = ln[:120]
                break
    if not exc_msg and not loc:
        return None
    cause = (f"{exc_msg}" + (f"（出错位置 {loc}）" if loc else "")).strip()
    return cause, "检查该行的参数类型/变量值与调用契约，修正后再重试；不要盲目原样重跑。"


def _unquote_json_string(s: str) -> str:
    """Core 会把 handler 返回的字符串再 json.dumps 一次（外层多一层引号和转义），这里剥掉。"""
    cur = str(s or "").strip()
    for _ in range(2):
        if len(cur) >= 2 and cur.startswith('"') and cur.endswith('"'):
            try:
                val = json.loads(cur)
            except ValueError:
                break
            if isinstance(val, str):
                cur = val.strip()
                continue
        break
    return cur


def compact_error_text(
    tool_name: str,
    text: str,
    *,
    session_id: str | None = None,
    data_dir: Path | None = None,
    force: bool = False,
) -> str:
    """把工具失败返回压缩成「类别 + 根因 + 下一步建议 (+ 原文句柄)」的短文本。"""
    raw = _unquote_json_string(str(text or ""))
    stripped = raw.strip()
    if not stripped:
        return f"[{tool_name}] 工具返回空失败结果，未产生可用输出｜建议：检查工具输入与目标状态后再试。"
    has_traceback = "Traceback (most recent call last)" in raw
    # 短且干净（非多层 JSON 壳、非 traceback）的失败信息直接保留（不破坏简短明确的权限/确认提示）
    wrapped_json = ('"message"' in stripped or "'message'" in stripped) and "{" in stripped
    if not force and len(stripped) <= 260 and not has_traceback and stripped.count("\n") <= 3 and not wrapped_json:
        return raw

    category = "执行失败"
    cause = ""
    action = ""

    core, biz_code = _unwrap_message(stripped[:6000])
    biz_low = biz_code.lower()
    status = _extract_http_status(core) or _extract_http_status(raw[:1500])

    if biz_low == "ip_rate_limit_exceeded" or "ip_rate_limit" in raw.lower():
        category = "429 IP 级限流"
        cause = _clean_cause(core) or "当前出口 IP 被上游限流（与 API key 无关）"
        action = "换 key 无效；优先切换其他可用源/通道，或稍后重试。"
    elif biz_low in ("model_maintenance", "model_overloaded", "model_unavailable"):
        category = f"上游模型维护/不可用（{biz_code}）"
        cause = _clean_cause(core)
        action = "稍后自动重试一次或切换备用模型；不要连续高频重刷。"
    elif status == 429 or "rate limit" in biz_low or "rate_limit" in biz_low or "too many requests" in raw.lower():
        category = "429 频率/额度限制"
        cause = _clean_cause(core)
        action = "降低并发或等待退避后重试，或改用备用通道。"
    elif status in (401, 403) or "invalid_api_key" in biz_low or "unauthorized" in raw.lower()[:200]:
        category = f"HTTP {status or 401}/403 认证或权限拒绝"
        cause = _clean_cause(core)
        action = "检查 API key/鉴权配置或账号额度权限，不要原样重试。"
    elif status in (500, 502, 503, 504) or re.search(r"model_maintenance|bad gateway|service unavailable", raw[:600], re.I):
        category = f"HTTP {status or 503} 上游服务异常"
        cause = _clean_cause(core)
        action = "属临时上游故障，可稍后重试或换备用通道；连续失败如实报告。"
    elif re.search(r"timed?\s*out|timeout|read timeout|deadline exceeded|连接超时|超时", raw[:1200], re.I):
        category = "超时"
        cause = _clean_cause(core, 120)
        action = "缩小处理范围/分页或延长超时后再试一次；仍超时改走备用方式。"
    elif re.search(r"connection\s+(?:reset|refused|aborted|closed)|dns|getaddrinfo|ssl|connection error|network is unreachable", raw[:1200], re.I):
        category = "网络连接失败"
        cause = _clean_cause(core, 120)
        action = "确认网络/代理与目标地址可达，或换备用源重试。"
    else:
        py_fail = _extract_python_failure(raw)
        if py_fail is not None:
            category = "代码运行异常"
            cause, action = py_fail
            cause = _clean_cause(cause, 180)
        elif re.search(r"unexpected keyword|missing.*required|required positional|invalid.*argument|validation error|参数.*(?:缺失|必填|错误)|参数不合法|input_schema", raw, re.I):
            category = "参数校验失败"
            params = list(dict.fromkeys(_PARAM_NAME_RE.findall(raw)))[:5]
            detail = _clean_cause(core, 130)
            cause = detail or f"涉及参数：{', '.join(params)}"
            action = "对照该工具参数名/必填项与类型修正后调用，不要重复相同参数。"
        elif re.search(r"FileNotFoundError|No such file or directory|ENOENT|路径不存在|文件不存在", raw, re.I):
            category = "路径/文件不存在"
            m_path = re.search(r"(?:FileNotFoundError[^\n]*:.*|No such file or directory[^\n]*|ENOENT[^\n]*)", raw)
            cause = _clean_cause(m_path.group(0) if m_path else core, 150)
            action = "先用 file_list / glob_files 确认真实路径或文件名再访问。"
        elif re.search(r"PermissionError|Permission denied|Access is denied|EACCES|权限.*拒绝|操作被拒绝", raw, re.I):
            category = "系统权限不足"
            cause = _clean_cause(core, 140)
            action = "换有权限的目标路径或请用户授权，不要反复硬闯。"

    if not cause:
        category = "工具返回错误"
        cause = _clean_cause(core, 170)
    if not action:
        action = "根据上述原因调整后重试；需要完整报错原文时用句柄回读。"

    # 尝试把完整原文存入会话句柄供按需回读（失败也不影响摘要返回）
    handle = ""
    try:
        from yoai.tool_output_store import save_tool_output
        handle = save_tool_output(raw, session_id, data_dir=data_dir)
    except Exception:  # noqa: BLE001
        handle = ""

    digest = f"[{category}] {cause}｜建议：{action}"
    if handle:
        digest += f'｜原文: read_tool_output(handle="{handle}")'
    return digest
