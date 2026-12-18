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


def test_windows_tray_icon_keeps_handle_and_sets_icon():
    lib_rs = (
        ROOT / "apps" / "desktop-tauri" / "src-tauri" / "src" / "lib.rs"
    ).read_text(encoding="utf-8")
    # TrayIcon 是引用计数的，build 返回的句柄必须交由 Tauri 状态持有；
    # 未设置图标时 Windows 托盘区域不会显示可见图标。
    assert "app.manage(tray)" in lib_rs
    assert "builder.icon(icon.clone())" in lib_rs
    assert "let _ = TrayIconBuilder" not in lib_rs
    assert ".show_menu_on_left_click(false)" in lib_rs


def test_windows_nsis_hook_restores_shortcuts_on_update():
    cfg = json.loads(
        (ROOT / "apps" / "desktop-tauri" / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8")
    )
    nsis = cfg["bundle"]["windows"]["nsis"]
    hook = nsis["installerHooks"]
    hook_path = ROOT / "apps" / "desktop-tauri" / "src-tauri" / hook
    assert hook_path.exists(), f"NSIS hook 不存在：{hook_path}"
    content = hook_path.read_text(encoding="utf-8")
    # 自动更新用 /P /UPDATE 静默安装时，Tauri 模板默认跳过快捷方式创建；
    # 必须在 POSTINSTALL 主动补齐桌面和开始菜单快捷方式。
    assert "NSIS_HOOK_POSTINSTALL" in content
    assert "$DESKTOP" in content
    assert "$SMPROGRAMS" in content


def test_release_bundle_syncs_computer_control_dependencies():
    script = (
        ROOT / "apps" / "desktop-tauri" / "scripts" / "build-release.ps1"
    ).read_text(encoding="utf-8")
    assert "Sync-BundledRuntimeDeps" in script
    for token in ("PIL", "uiautomation", "comtypes"):
        assert token in script