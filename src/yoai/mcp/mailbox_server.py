"""YoAi 信箱 MCP 服务（stdio，标准 JSON-RPC 2.0，一行一条消息）。

由外部应用（Trae CN / Qoder 等）的 MCP 配置拉起：
    <python> -m yoai.mcp.mailbox_server --root <data_dir>/bridge --mailbox <agent_id>

只暴露两个工具：
    yoai_mailbox_pull  —— 取走来自 YoAi 的新信（返回信件 id / 正文）
    yoai_mailbox_reply —— 针对某封信回信（letter_id + text）

stdout 只写协议帧；诊断信息一律走 stderr。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

# 允许以脚本方式直接运行（例如 python path/to/mailbox_server.py）
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from yoai.bridge import Mailbox, MailboxError  # noqa: E402

SERVER_NAME = "yoai-mailbox"
SERVER_VERSION = "0.2.0"
DEFAULT_PROTOCOL = "2024-11-05"

TOOLS: list[dict[str, Any]] = [
    {
        "name": "yoai_mailbox_pull",
        "description": (
            "从 YoAi 的信箱取走尚未阅读的新信。返回每封信的 letter_id、正文与附件本地路径；"
            "读完后请用 yoai_mailbox_reply 针对同一 letter_id 回复。"
        ),
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "yoai_mailbox_reply",
        "description": (
            "回复一封来自 YoAi 的信件。letter_id 来自 yoai_mailbox_pull，text 为回信正文；"
            "如生成了文件，可在 files 中附带本机文件的绝对路径，YoAi 会把它们复制为任务产物。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "letter_id": {"type": "string", "description": "要回复的信件编号"},
                "text": {"type": "string", "description": "回信正文"},
                "files": {
                    "type": "array",
                    "description": "可选：回传文件的本地绝对路径（最多 10 个）",
                    "items": {
                        "anyOf": [
                            {"type": "string"},
                            {"type": "object", "properties": {
                                "path": {"type": "string"}, "name": {"type": "string"}},
                                "required": ["path"]},
                        ],
                    },
                },
            },
            "required": ["letter_id", "text"],
            "additionalProperties": False,
        },
    },
]


def _format_letters(letters: list[dict[str, Any]]) -> str:
    if not letters:
        return "信箱里没有新信。"
    lines = [f"你有一封来自 YoAi 的新信（共 {len(letters)} 封）。请阅读后使用 yoai_mailbox_reply 回复，并带上对应的 letter_id。"]
    for idx, item in enumerate(letters, 1):
        lines.append("")
        lines.append(f"--- 信件 {idx} · letter_id={item['id']} · 来自 {item.get('sender') or 'YoAi'} · {item.get('created_at', '')} ---")
        lines.append(str(item.get("text") or ""))
        files = item.get("files") or []
        if files:
            lines.append("附件（本地路径）：")
            for file in files:
                if isinstance(file, dict):
                    lines.append(f"- {file.get('path')}（{file.get('name') or file.get('path')}）")
                else:
                    lines.append(f"- {file}")
    lines.append("")
    lines.append("如有产出文件，请在 yoai_mailbox_reply 时通过 files 字段附带本机绝对路径。")
    return "\n".join(lines)


class MailboxMcpServer:
    """同步 stdio 处理循环（可注入 in/out 便于单测）。"""

    def __init__(self, mailbox: Mailbox, agent_id: str) -> None:
        self.mailbox = mailbox
        self.agent_id = agent_id

    # ---- 工具实现 ----
    def _call_tool(self, name: str, arguments: dict[str, Any]) -> tuple[str, bool]:
        try:
            if name == "yoai_mailbox_pull":
                return _format_letters(self.mailbox.pull(self.agent_id)), False
            if name == "yoai_mailbox_reply":
                letter_id = str(arguments.get("letter_id") or "")
                text = str(arguments.get("text") or "")
                if not letter_id:
                    return "缺少 letter_id", True
                raw_files = arguments.get("files")
                files = raw_files if isinstance(raw_files, list) else None
                rec = self.mailbox.reply(self.agent_id, letter_id, text, files=files)
                n_files = len(rec.get("reply_files") or [])
                suffix = f"，附带 {n_files} 个文件" if n_files else ""
                return f"已回信（letter_id={letter_id}{suffix}），YoAi 会收到这条回复。", False
            return f"未知工具：{name}", True
        except MailboxError as exc:
            return str(exc), True
        except Exception as exc:  # noqa: BLE001 - 工具失败要返回给客户端而不是崩进程
            return f"{type(exc).__name__}: {exc}", True

    # ---- JSON-RPC 分发 ----
    def handle(self, message: dict[str, Any]) -> dict[str, Any] | None:
        method = str(message.get("method") or "")
        req_id = message.get("id")
        is_notification = "id" not in message
        params = message.get("params") if isinstance(message.get("params"), dict) else {}

        if method.startswith("notifications/"):
            return None
        if method == "initialize":
            result: dict[str, Any] = {
                "protocolVersion": str(params.get("protocolVersion") or DEFAULT_PROTOCOL),
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            }
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": TOOLS}
        elif method == "tools/call":
            text, is_error = self._call_tool(
                str(params.get("name") or ""),
                params.get("arguments") if isinstance(params.get("arguments"), dict) else {},
            )
            result = {"content": [{"type": "text", "text": text}], "isError": is_error}
        elif method in ("resources/list", "prompts/list"):
            result = {"resources": []} if method == "resources/list" else {"prompts": []}
        else:
            if is_notification:
                return None
            return {"jsonrpc": "2.0", "id": req_id,
                    "error": {"code": -32601, "message": f"Method not found: {method}"}}
        if is_notification:
            return None
        return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _serve(server: MailboxMcpServer) -> int:
    stdin = sys.stdin
    stdout = sys.stdout
    try:
        stdin.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
        stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    except (AttributeError, ValueError):
        pass
    for raw in stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
            if not isinstance(message, dict):
                raise ValueError("message must be an object")
        except (json.JSONDecodeError, ValueError) as exc:
            reply: dict[str, Any] | None = {
                "jsonrpc": "2.0", "id": None,
                "error": {"code": -32700, "message": f"Parse error: {exc}"},
            }
        else:
            reply = server.handle(message)
        if reply is not None:
            stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
            stdout.flush()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="yoai-mailbox", description="YoAi 信箱 MCP 服务（stdio）")
    parser.add_argument("--root", required=True, help="信箱根目录（YoAi 数据目录下的 bridge）")
    parser.add_argument("--mailbox", required=True, help="要绑定到哪个外部智能体的信箱编号")
    args = parser.parse_args(argv)
    try:
        mailbox = Mailbox(args.root)
        agent_id = args.mailbox
        mailbox.agent_dir(agent_id).mkdir(parents=True, exist_ok=True)
    except (MailboxError, OSError) as exc:
        sys.stderr.write(f"yoai-mailbox: 初始化失败：{exc}\n")
        return 1
    return _serve(MailboxMcpServer(mailbox, agent_id))


if __name__ == "__main__":
    raise SystemExit(main())