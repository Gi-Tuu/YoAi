"""Tauri 配置守护：关闭内置拖放处理，否则 Windows WebView2 不派发 HTML5 drag/drop 事件。"""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_main_window_disables_builtin_drag_drop_handler():
    cfg = json.loads(
        (ROOT / "apps" / "desktop-tauri" / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8")
    )
    main_window = cfg["app"]["windows"][0]
    # 对话文本拖入输入框依赖 HTML5 dragstart/dragover/drop；Tauri 在 Windows 默认
    # 替换 WebView2 的拖放处理器，必须显式关掉（仅影响文件拖放事件，未使用）。
    assert main_window.get("dragDropEnabled") is False