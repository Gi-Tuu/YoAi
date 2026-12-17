"""创建 YoAi 桌面快捷方式，图标跟随 EXE。已有快捷方式仅在 --force 时覆盖。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def create_shortcut(lnk: Path, exe: Path, *, force: bool = False) -> str:
    if lnk.exists() and not force:
        return f"已存在，未覆盖：{lnk}"
    import pythoncom
    from win32com.shell import shell
    pythoncom.CoInitialize()
    try:
        link = pythoncom.CoCreateInstance(
            shell.CLSID_ShellLink, None,
            pythoncom.CLSCTX_INPROC_SERVER, shell.IID_IShellLink,
        )
        link.SetPath(str(exe))
        link.SetWorkingDirectory(str(exe.parent))
        link.SetDescription("YoAi · 个人智能体")
        link.SetIconLocation(str(exe), 0)
        link.QueryInterface(pythoncom.IID_IPersistFile).Save(str(lnk), 0)
    finally:
        pythoncom.CoUninitialize()
    return f"已创建：{lnk}"


def main() -> int:
    import os
    exe = ROOT / "dist" / "YoAi.exe"
    desktop = Path(os.environ.get("USERPROFILE", "")) / "Desktop"
    force = "--force" in sys.argv
    if not exe.exists():
        print(f"EXE 不存在：{exe}")
        return 1
    print(create_shortcut(desktop / "YoAi.lnk", exe, force=force))
    return 0


if __name__ == "__main__":
    sys.exit(main())
