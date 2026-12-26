"""受限终端 + 系统浏览器工具（2026-11-24）。

设计原则：
- **终端不是 shell**：shell=False + shlex 分词，没有管道/重定向/命令链；
  工作目录固定在 workspace 根内，超时、输出截断、剔除敏感环境变量。
- **审批是安全边界**：shell_run 不进桌面 auto 白名单，每次调用弹窗确认
  （默认拒绝）；open_url 只允许 http/https，用系统默认浏览器打开。
- 两者都是纯 Python 标准库实现，内核零改动、exe 不增重。

返回 ToolSpec 列表，由 builtin_tool_specs 汇入 YoAiAgent 注册表。
"""
from __future__ import annotations

import os
import re
import shlex
import subprocess
import webbrowser
from pathlib import Path
from typing import Any

from yai_core import build_spec

# 环境变量白名单剔除规则：凭据类变量一律不传给子进程
# （否则模型只要执行 `env` 就能拿到网关 key）
_SENSITIVE_ENV = re.compile(
    r"(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|AUTH|SIGNATURE|COOKIE)",
    re.IGNORECASE,
)

# 常见 shell 语法：本工具默认不经过 shell，出现时给模型明确的可执行替代方案
_SHELL_SYNTAX = re.compile(r"(^|\s)(&&|\|\||\||>|<|;)(\s|$)")
# Windows 下常见 POSIX 别名（PowerShell 别名，不是独立可执行文件）
_WINDOWS_POSIX_ALIASES = {
    "pwd", "ls", "cat", "echo", "cd", "cp", "mv", "rm", "mkdir", "rmdir",
    "which", "env", "grep", "head", "tail", "touch",
}


def _failure_hint(command: str, argv: list[str], output: str = "") -> str:
    """命令失败时给模型一条可直接照做的替代命令，避免误判 shell_run 不可用。"""
    first = argv[0].lower() if argv else ""
    has_shell_syntax = bool(_SHELL_SYNTAX.search(command))
    out_l = str(output or "").lower()
    if "no module named 'openpyxl'" in out_l or 'no module named "openpyxl"' in out_l:
        return (
            "当前 python 解释器未安装 openpyxl，不要反复重试同一 import 或盲目 pip 安装。"
            "可用替代路线：① 纯表格数据读写直接用标准库 csv 模块；② 必须生成/修改 .xlsx 时，"
            "用 LibreOffice 无头转换（soffice --headless --convert-to xlsx，Windows 常见路径 "
            "C:\\Program Files\\LibreOffice\\program\\soffice.exe）或用其自带 python.exe 走 UNO 接口写公式；"
            "③ 简单新表也可用 Python 标准库 zipfile+xml.etree.ElementTree 直接写最小 OOXML。"
        )
    if ("type_e_cantloadlibrary" in out_l or "0x80029c4a" in out_l
            or "error loading type library" in out_l or "-2147319779" in out_l):
        return (
            "本机 Microsoft Office 的 COM 类型库加载失败（环境损坏），重复 CreateObject COM 无效。"
            "请立即改用 LibreOffice UNO 通道（C:\\Program Files\\LibreOffice\\program\\python.exe "
            "连接 headless soffice）或直接操作 OOXML（系统 python 若有 python-docx/python-pptx 可直接用，"
            "或用 zipfile+xml）；若残留了无窗口后台 Office 进程请清理后勿再启动无界面 COM 实例。"
        )
    if os.name == "nt":
        if first in _WINDOWS_POSIX_ALIASES or has_shell_syntax:
            prefix = ("检测到 && / | / > 等 shell 语法，本工具默认不走 shell；"
                      if has_shell_syntax else "")
            return (
                f"{prefix}Windows 下 pwd / ls / cat 等是 PowerShell 别名而不是可执行文件，"
                "裸的 && 也不生效。若只是查看目录或读文件，强烈建议直接改用免审批内置工具 "
                'file_list / file_read（无需审批、速度快）。确需命令行时请用简短写法：'
                'cmd /c "dir /a" 或 powershell -NoProfile -Command "Get-ChildItem -Force"'
                "（单条命令即可，不要拼接多条语句或写复杂脚本块）。"
            )
    elif first in {"cd", "pwd", "echo", "export", "source"} or has_shell_syntax:
        return (
            "本工具默认不经过 shell，管道 / 重定向 / && 不会生效。"
            '请显式调用 sh -c "命令" 或把命令拆成多次 shell_run，'
            "再把 command 改成可执行文件 + 参数。"
        )
    return ""


def _split_command(command: str) -> list[str]:
    """把命令字符串切成 argv（无 shell 解释）。

    Windows 下 shlex(posix=False) 会保留外层引号，手工剥掉；
    POSIX 下按标准 shlex 处理。管道/重定向符号只会变成普通参数，不生效。
    """
    if os.name == "nt":
        parts = shlex.split(command, posix=False)
        return [
            p[1:-1] if len(p) >= 2 and p[0] == p[-1] and p[0] in "\"'" else p
            for p in parts
        ]
    return shlex.split(command, posix=True)


_CD_PATTERNS = (
    re.compile(r"(?:Set-Location|Push-Location|\bcd)\s+(?:-Path\s+|-LiteralPath\s+)?[\"']?([^\"'\s;|&]+)", re.I),
    re.compile(r"os\.chdir\(\s*[\"']([^\"']+)[\"']", re.I),
)


def _cwd_drift_payload(command: str, root_cwd: str) -> dict[str, str]:
    """仅当命令带 cd / Set-Location / os.chdir 时给出实际子进程 cwd 与路径基准提示（平时不增加 token）。"""
    raw_dir = ""
    for pat in _CD_PATTERNS:
        m = pat.search(str(command or ""))
        if m:
            cand = m.group(1).strip()
            if cand and cand not in (".", "-") and "$" not in cand:
                raw_dir = cand
                break
    if not raw_dir:
        return {}
    root_p = Path(root_cwd).resolve()
    target = Path(raw_dir) if Path(raw_dir).is_absolute() else (root_p / raw_dir)
    try:
        target = target.resolve()
        target.relative_to(root_p)
        in_ws = True
    except (ValueError, OSError):
        target = root_p
        in_ws = False
    hint = (
        f"本次命令内部切换了工作目录，脚本里的相对路径是按子进程实际目录 effective_cwd 解析的（不是工作区根）。"
        f"注意：shell_run 每次独立执行、不保留 cd 状态；file_list/file_read/file_create 等文件工具的路径"
        f"始终相对于工作区根 {root_cwd}。后续核对或写入文件请按工作区根拼全相对路径（避免 output/output 这类双重嵌套），"
        f"写脚本时建议直接传绝对路径。"
    )
    if not in_ws:
        hint += "（cd 目标超出工作区根，已忽略目录解析；子进程仍被限制在工作区内执行。）"
    return {"cwd": root_cwd, "effective_cwd": str(target), "path_hint": hint}


def shell_tool_specs(root: str | Path) -> list[Any]:
    """构建受限终端工具 spec。root 固定为命令的工作目录。"""
    cwd = str(Path(root).resolve())

    def shell_run(command: str, timeout: int = 15, max_chars: int = 8000) -> str:
        """执行外部程序/脚本命令并返回输出（受限，不经 shell，shell=False）。

        查看目录里有哪些文件或读文件内容时，请优先直接用免审批内置只读工具
        `file_list` / `file_read`（更快、无需弹审批）；本工具适合跑外部程序、
        脚本、构建或测试，以及明确需要审批确认的命令行操作。

        command 是可执行文件 + 参数（如 `python script.py --flag`），
        **不支持**裸的管道 |、重定向 >、&&、||、; 等 shell 语法——它们不会被解释。
        - Windows：pwd / ls / cat / dir 等是 PowerShell 别名而不是可执行文件。
          确需命令行列目录请用简短形式（单条命令，勿拼接多语句或脚本块）：
          `cmd /c dir` 或 `powershell -NoProfile -Command "Get-ChildItem -Force"`。
        - Linux/macOS：需要 shell 语法时显式调用 `sh -c "命令"`，或拆成多次调用。
    timeout 秒数（1-60，默认15）；max_chars 限制返回长度（500-30000）。

        工作目录固定为 workspace 根（每次调用独立执行，即使命令内部 Set-Location/cd，
        下一次调用仍回到 workspace 根；返回中的 effective_cwd 提示本次脚本内相对路径基准）。
        凭据类环境变量（KEY/TOKEN/SECRET/PASSWORD 等）已从子进程环境中剔除。
        本工具需要审批确认；执行结果如实返回，未执行/失败会写明原因。
        """
        import json


        timeout = max(1, min(60, int(timeout)))
        max_chars = max(500, min(30000, int(max_chars)))
        try:
            argv = _split_command(command)
        except ValueError as exc:
            return json.dumps({"ok": False, "error": f"命令解析失败：{exc}"},
                              ensure_ascii=False)
        if not argv:
            return json.dumps({"ok": False, "error": "命令为空"}, ensure_ascii=False)
        env = {k: v for k, v in os.environ.items() if not _SENSITIVE_ENV.search(k)}
        try:
            proc = subprocess.run(
                argv, cwd=cwd, shell=False, env=env,
                stdin=subprocess.DEVNULL, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            return json.dumps({"ok": False, "error": f"命令超时（{timeout}秒）"},
                              ensure_ascii=False)
        except (OSError, ValueError) as exc:
            hint = _failure_hint(command, argv)
            if isinstance(exc, FileNotFoundError):
                error = f"执行失败：找不到可执行文件 {argv[0]}"
            else:
                error = f"执行失败：{type(exc).__name__}: {exc}"
            payload: dict[str, Any] = {"ok": False, "error": error}
            if hint:
                payload["hint"] = hint
            return json.dumps(payload, ensure_ascii=False)
        out = (proc.stdout or "") + (("\n[stderr]\n" + proc.stderr) if proc.stderr else "")
        truncated = len(out) > max_chars
        payload = {
            "ok": proc.returncode == 0,
            "exit_code": proc.returncode,
            "output": out[:max_chars],
            "truncated": truncated,
        }
        # 非零退出码（参数写错/别名不可执行）同样附一次纠偏提示，帮模型一次改对而非盲目重试
        if proc.returncode != 0:
            hint = _failure_hint(command, argv, output=out)
            if hint:
                payload["hint"] = hint
        drift = _cwd_drift_payload(command, cwd)
        if drift:
            payload.update(drift)
        return json.dumps(payload, ensure_ascii=False)

    spec = build_spec(shell_run)
    short_desc, cmd_desc = _model_visible_shell_texts()
    from dataclasses import replace as _dc_replace
    schema = dict(spec.input_schema)
    props = {k: dict(v) for k, v in (schema.get("properties") or {}).items()}
    if "command" in props:
        props["command"]["description"] = cmd_desc
    schema["properties"] = props
    spec = _dc_replace(spec, description=short_desc, input_schema=schema)
    return [spec]


def _model_visible_shell_texts(is_nt: bool | None = None) -> tuple[str, str]:
    """返回模型真正可见的顶层 description 与 command 参数 description。

    注意 `build_spec` 只取 docstring 第一段且默认不写参数 description，因此把 OS
    命令语言规则与示例直接放进这两个字段，保证模型生成命令前就能看到。
    """
    nt = (os.name == "nt") if is_nt is None else bool(is_nt)
    if nt:
        return (
            "执行外部程序命令与系统文件操作（Windows 非 shell 直跑：不能用 ls/dir/pwd 别名，不支持裸管道|/重定向>/&&）。"
            "可删除/移动/复制文件、打开程序或运行脚本；列目录/读文件优先用免审批 file_list/file_read。"
            "cwd 为默认工作区，处理指定位置文件请写完整绝对路径。",
            "可执行文件+参数。示例：'cmd /c dir'、'powershell -NoProfile -Command \"Get-ChildItem\"'、'python a.py'；"
            "删文件：'cmd /c del /f \"绝对路径\"'；移动：'cmd /c move /y \"源\" \"目标\"'。"
            "指定位置写绝对路径；列目录/读文件优先 file_list/file_read。",
        )
    return (
        "执行外部程序命令（非 shell 直跑 argv，不支持裸管道|/重定向>/&&）。"
        "列目录/读文件优先用免审批 file_list/file_read；需 shell 语法用 'sh -c ...'。"
        "访问指定位置文件请写完整绝对路径。",
        "可执行文件+参数。示例：'python3 script.py' 或 'sh -c \"ls -la\"'（注意引号配对）。"
        "列目录/读文件优先改用 file_list/file_read。",
    )


_LOCAL_PREVIEW_EXTS = {
    ".svg", ".html", ".htm", ".png", ".jpg", ".jpeg", ".webp", ".gif",
    ".bmp", ".pdf", ".txt", ".md",
}


def _resolve_local_preview(raw: str) -> tuple[str | None, str | None]:
    """若输入是本地文件路径或 file:// URI，校验存在性与预览后缀，返回 file:// URI。"""
    from pathlib import Path
    from urllib.parse import unquote, urlparse

    s = str(raw or "").strip().strip('"')
    low = s.lower()
    if low.startswith("file://"):
        parsed = urlparse(s)
        path_part = unquote(parsed.path or "")
        if path_part.startswith("/") and len(path_part) >= 3 and path_part[2] == ":":
            path_part = path_part[1:]
        p = Path(path_part)
    elif "://" not in s and len(s) >= 3 and s[1] == ":" or low.startswith("\\\\"):
        p = Path(s)
    else:
        return None, None
    if not p.is_file():
        return None, f"本地文件不存在：{p}"
    if p.suffix.lower() not in _LOCAL_PREVIEW_EXTS:
        return None, "仅支持 http/https 或本地预览文件（svg/html/图片/pdf/txt/md），不支持该后缀：" + (p.suffix or "无")
    return p.resolve().as_uri(), None


def open_url(url: str) -> str:
    """用系统默认浏览器打开网页或预览本地文件（支持 http/https 及本地 svg/html/图片/pdf 路径）。

    适合让用户亲自查看网页或预览生成的 SVG/HTML/图片效果；本地文件直接传盘符绝对路径或 file:// 即可。
    """
    lower = url.strip().lower()
    if not (lower.startswith("http://") or lower.startswith("https://")):
        uri, err = _resolve_local_preview(url)
        if err:
            return err
        if not uri:
            return "仅支持 http/https 或本地预览文件（svg/html/图片/pdf/txt/md，需传存在的绝对路径）"
        url = uri
    try:
        ok = webbrowser.open(url, new=2)
    except Exception as exc:  # noqa: BLE001
        return f"打开失败：{type(exc).__name__}: {exc}"
    return (f"已请求系统默认浏览器打开：{url}" if ok
            else "系统未能打开浏览器（可改用 web_fetch 读取正文）")


def browser_tool_specs() -> list[Any]:
    """构建系统浏览器工具 spec。"""
    return [build_spec(open_url)]
