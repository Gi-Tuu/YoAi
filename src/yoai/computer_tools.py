"""电脑操作工具底座（2026-12-16）：屏幕感知 + 窗口 + 键鼠动作 + 动作批处理。

对标 OpenAI Skydive 的"看屏幕、动键鼠、跨应用做事"，先把最低一层的原生能力做出来，
全部走 Core 公开 API（build_spec）注册、内核零改动、升级兼容：

感知类（只读，可进 smart / readonly 白名单）::

    computer_inspect 只读感知统一入口（info/capture/windows/tree）

执行类（**不自动放行**：smart/manual 档弹窗确认，readonly 档拒绝，定时/子代理不用）::

    computer_action 执行鼠标/键盘/窗口动作（move/click/type/press/activate 等）
    computer_batch  一次执行多步动作（点击+等待+键入混合），减少模型往返——逼近实时操作的关键

实现取舍：
- **零新增依赖**：Windows 键鼠注入用 ctypes 调 ``SendInput`` / ``SetCursorPos``，
  截屏用 Pillow 的 ``ImageGrab``（运行时本来就带）；UI Automation 用可选包，没有就不假装可用。
- **跨平台可导入**：非 Windows 上函数仍在，只是如实返回 ``ok=false``（CI 在 Linux 也能跑测试）。
- **坐标契约**：模型用 ``coord="norm"`` 报 0-1000 归一化坐标（相对最近一次 screen_capture
  的截图，与缩放无关），宿主换算成物理屏幕像素；也支持 ``coord="screen"`` 直接报像素。
- **安全**：每次动作前检查急停（内存标志或全局热键 Ctrl+Alt+Q），动作写审计日志
  ``<输出目录>/audit.jsonl``；截屏默认只落本地工作区。
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable

from yai_core import build_spec

IS_WINDOWS = os.name == "nt"

#: 全部工具名（权限/证据/文档共用一份名单）。
COMPUTER_TOOL_NAMES = frozenset({
    "computer_inspect",
    "computer_action", "computer_batch",
})
#: 其中纯只读（感知类）的：可进只读档与智能档自动放行。
COMPUTER_READONLY_TOOL_NAMES = frozenset({"computer_inspect"})
#: 执行类：永不自动放行（写/动用户电脑）。
COMPUTER_ACTION_TOOL_NAMES = COMPUTER_TOOL_NAMES - COMPUTER_READONLY_TOOL_NAMES

#: 急停热键：Ctrl+Alt+Q（动作间隙检测，按住即停）。
ESTOP_VKS = (0x11, 0x12, 0x51)

_MAX_CAPTURES_KEPT = 40
_GRID_STEPS = 10
_MAX_BATCH_STEPS = 30
_MAX_TYPE_CHARS = 3000
#: 归一化坐标依赖的截图基准多久算过期（秒）：模型思考/暂停太久后界面可能已变，
#: 继续按旧截图点击容易点错位置。可用环境变量 YOAI_CAPTURE_MAX_AGE_S 调整。
_DEFAULT_CAPTURE_MAX_AGE_S = 300.0

_STATE: dict[str, Any] = {"last_capture": None, "estop": False, "out_dir": None}
_LOCK = threading.Lock()
# 宿主可选钩子：computer_batch 每步执行前调用（P3 叠加层高亮当前动作目标用）。
_ACTION_HOOK: Callable[[dict[str, Any]], None] | None = None
# 元素引用解析器（computer_task 每轮观察登记 e1/e2...，动作可用 ref 代替坐标）。
_REF_RESOLVER: Callable[[str], dict[str, Any]] | None = None


def set_ref_resolver(fn: Callable[[str], dict[str, Any]] | None) -> None:
    """安装/清除元素引用解析器；解析器返回 {"x":..,"y":..}，失效时抛 ValueError。"""
    global _REF_RESOLVER
    _REF_RESOLVER = fn


# ---------------------------------------------------------------------------
# 输出目录 / 状态
# ---------------------------------------------------------------------------

def set_output_dir(path: str | Path) -> None:
    """设置截屏与审计日志的输出目录（由 computer_tool_specs 在构造时调用）。"""
    p = Path(path).resolve()
    p.mkdir(parents=True, exist_ok=True)
    _STATE["out_dir"] = p


def _out_dir() -> Path:
    p = _STATE.get("out_dir")
    if p is None:
        p = Path(os.environ.get("YOAI_COMPUTER_DIR", str(Path.cwd() / "computer"))).resolve()
        p.mkdir(parents=True, exist_ok=True)
        _STATE["out_dir"] = p
    return Path(p)


def emergency_stop(reason: str = "") -> None:
    """置急停标志：后续每个动作/批处理步骤都会拒绝执行，直到 reset_estop()。"""
    _STATE["estop"] = True


def reset_estop() -> None:
    """清除急停标志（恢复操作）。"""
    _STATE["estop"] = False


def is_estopped() -> bool:
    return bool(_STATE.get("estop"))


def last_capture() -> dict[str, Any] | None:
    """最近一次截屏的元数据（坐标换算/测试用）。"""
    cap = _STATE.get("last_capture")
    return dict(cap) if isinstance(cap, dict) else None


def set_last_capture(meta: dict[str, Any] | None) -> None:
    """设置最近一次截屏元数据（测试或外部截图注入用）。缺 captured_at 时按当前时间计。"""
    if not meta:
        _STATE["last_capture"] = None
        return
    cap = dict(meta)
    cap.setdefault("captured_at", time.time())
    _STATE["last_capture"] = cap


def _json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False)


def _err(msg: str, **extra: Any) -> str:
    return _json({"ok": False, "error": msg, **extra})


def _audit(tool: str, args: dict[str, Any], ok: bool, detail: str = "") -> None:
    """写一行审计日志（失败静默，不影响动作本身）。"""
    try:
        rec = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "tool": tool,
            "ok": bool(ok),
            "args": {k: (v[:200] if isinstance(v, str) else v) for k, v in args.items()},
            "detail": str(detail)[:300],
        }
        if IS_WINDOWS:
            try:
                rec["foreground"] = _foreground_info().get("title", "")
            except Exception:  # noqa: BLE001
                pass
        out = _out_dir() / "audit.jsonl"
        with open(out, "a", encoding="utf-8") as fh:
            fh.write(_json(rec) + "\n")
    except Exception:  # noqa: BLE001 - 审计失败不影响主流程
        pass


# ---------------------------------------------------------------------------
# Windows 原生封装（仅 Windows 调用；非 Windows 不会触达）
# ---------------------------------------------------------------------------

if IS_WINDOWS:  # pragma: no cover - 平台相关，Windows 上真机运行/本机测试覆盖
    import ctypes
    from ctypes import wintypes

    _ULONG_PTR = ctypes.c_size_t

    class _MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", wintypes.LONG), ("dy", wintypes.LONG),
            ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD), ("dwExtraInfo", _ULONG_PTR),
        ]

    class _KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
            ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
            ("dwExtraInfo", _ULONG_PTR),
        ]

    class _HARDWAREINPUT(ctypes.Structure):
        _fields_ = [
            ("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD),
            ("wParamH", wintypes.WORD),
        ]

    class _INPUTUNION(ctypes.Union):
        _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT), ("hi", _HARDWAREINPUT)]

    class _INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]

    class _RECT(ctypes.Structure):
        _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG),
                    ("right", wintypes.LONG), ("bottom", wintypes.LONG)]

    class _MONITORINFOEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD), ("rcMonitor", _RECT),
            ("rcWork", _RECT), ("dwFlags", wintypes.DWORD),
            ("szDevice", wintypes.WCHAR * 32),
        ]

    _INPUT_MOUSE = 0
    _INPUT_KEYBOARD = 1

    _KEYEVENTF_EXTENDEDKEY = 0x0001
    _KEYEVENTF_KEYUP = 0x0002
    _KEYEVENTF_UNICODE = 0x0004

    _MOUSEEVENTF_MOVE = 0x0001
    _MOUSEEVENTF_LEFTDOWN = 0x0002
    _MOUSEEVENTF_LEFTUP = 0x0004
    _MOUSEEVENTF_RIGHTDOWN = 0x0008
    _MOUSEEVENTF_RIGHTUP = 0x0010
    _MOUSEEVENTF_MIDDLEDOWN = 0x0020
    _MOUSEEVENTF_MIDDLEUP = 0x0040
    _MOUSEEVENTF_WHEEL = 0x0800

    _SW_RESTORE = 9
    _SW_SHOWMAXIMIZED = 3
    _SW_MINIMIZE = 6
    _WM_CLOSE = 0x0010

    _U32_CACHE: dict[str, Any] = {}

    def _u32():
        fn = _U32_CACHE.get("user32")
        if fn is None:
            fn = ctypes.WinDLL("user32", use_last_error=True)
            fn.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(_INPUT), ctypes.c_int]
            fn.SendInput.restype = wintypes.UINT
            fn.GetAsyncKeyState.argtypes = [ctypes.c_int]
            fn.GetAsyncKeyState.restype = ctypes.c_short
            fn.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
            fn.SetCursorPos.restype = wintypes.BOOL
            fn.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
            fn.GetCursorPos.restype = wintypes.BOOL
            fn.GetSystemMetrics.argtypes = [ctypes.c_int]
            fn.GetSystemMetrics.restype = ctypes.c_int
            fn.GetForegroundWindow.restype = wintypes.HWND
            fn.WindowFromPoint.argtypes = [wintypes.POINT]
            fn.WindowFromPoint.restype = wintypes.HWND
            fn.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
            fn.GetWindowTextLengthW.argtypes = [wintypes.HWND]
            fn.IsWindowVisible.argtypes = [wintypes.HWND]
            fn.IsWindow.argtypes = [wintypes.HWND]
            fn.IsIconic.argtypes = [wintypes.HWND]
            fn.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(_RECT)]
            fn.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
            fn.GetWindowThreadProcessId.restype = wintypes.DWORD
            fn.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
            fn.BringWindowToTop.argtypes = [wintypes.HWND]
            fn.SetForegroundWindow.argtypes = [wintypes.HWND]
            fn.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            fn.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
            fn.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
            fn.GetWindowLongW.restype = ctypes.c_long
            _U32_CACHE["user32"] = fn
        return fn

    def _k32():
        fn = _U32_CACHE.get("kernel32")
        if fn is None:
            fn = ctypes.WinDLL("kernel32", use_last_error=True)
            fn.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            fn.OpenProcess.restype = wintypes.HANDLE
            fn.QueryFullProcessImageNameW.argtypes = [
                wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                ctypes.POINTER(wintypes.DWORD)]
            fn.QueryFullProcessImageNameW.restype = wintypes.BOOL
            fn.CloseHandle.argtypes = [wintypes.HANDLE]
            fn.GetCurrentThreadId.restype = wintypes.DWORD
            _U32_CACHE["kernel32"] = fn
        return fn

    def _ensure_dpi_aware() -> None:
        """进程 DPI 感知：截屏/坐标才按物理像素算，不被系统缩放糊掉。"""
        if _U32_CACHE.get("dpi_done"):
            return
        _U32_CACHE["dpi_done"] = True
        try:
            ctypes.WinDLL("shcore").SetProcessDpiAwareness(2)  # PROCESS_PER_MONITOR_DPI_AWARE
        except Exception:  # noqa: BLE001
            try:
                _u32().SetProcessDPIAware()
            except Exception:  # noqa: BLE001
                pass

    def _process_name(pid: int) -> str:
        if pid <= 0:
            return ""
        k = _k32()
        h = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(1024)
            if k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                return Path(buf.value).name
        finally:
            k.CloseHandle(h)
        return ""

    def _window_text(hwnd: int) -> str:
        u = _u32()
        n = u.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(max(1, n + 2))
        u.GetWindowTextW(hwnd, buf, max(1, n + 2))
        return buf.value.strip()

    def _window_rect(hwnd: int) -> dict[str, int]:
        r = _RECT()
        if not _u32().GetWindowRect(hwnd, ctypes.byref(r)):
            return {"left": 0, "top": 0, "width": 0, "height": 0}
        return {"left": int(r.left), "top": int(r.top),
                "width": int(r.right - r.left), "height": int(r.bottom - r.top)}

    def _window_info(hwnd: int) -> dict[str, Any]:
        u = _u32()
        pid = wintypes.DWORD(0)
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        fg = u.GetForegroundWindow()
        rect = _window_rect(hwnd)
        return {
            "handle": int(hwnd),
            "title": _window_text(hwnd),
            "process": _process_name(pid.value),
            "pid": int(pid.value),
            "rect": rect,
            "is_foreground": bool(fg and int(fg) == int(hwnd)),
            "minimized": bool(u.IsIconic(hwnd)),
        }

    def _foreground_info() -> dict[str, Any]:
        fg = _u32().GetForegroundWindow()
        if not fg:
            return {"handle": 0, "title": "", "process": "", "pid": 0}
        return _window_info(int(fg))

    def _is_cloaked(hwnd: int) -> bool:
        try:
            cloaked = wintypes.DWORD(0)
            hr = ctypes.WinDLL("dwmapi").DwmGetWindowAttribute(
                wintypes.HWND(hwnd), 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
            return hr == 0 and bool(cloaked.value)
        except Exception:  # noqa: BLE001
            return False

    def _list_monitors() -> list[dict[str, Any]]:
        _ensure_dpi_aware()
        u = _u32()
        found: list[dict[str, Any]] = []
        proc = ctypes.WINFUNCTYPE(
            wintypes.BOOL, ctypes.c_void_p, wintypes.HDC,
            ctypes.POINTER(_RECT), wintypes.LPARAM)

        def _cb(hmon, hdc, lprect, lparam):  # noqa: ANN001
            info = _MONITORINFOEXW()
            info.cbSize = ctypes.sizeof(_MONITORINFOEXW)
            if u.GetMonitorInfoW(ctypes.c_void_p(hmon), ctypes.byref(info)):
                r = info.rcMonitor
                found.append({
                    "left": int(r.left), "top": int(r.top),
                    "width": int(r.right - r.left), "height": int(r.bottom - r.top),
                    "is_primary": bool(info.dwFlags & 1),
                    "device": str(info.szDevice),
                })
            return True

        callback = proc(_cb)
        u.EnumDisplayMonitors(0, None, callback, 0)
        found.sort(key=lambda m: (not m["is_primary"], m["left"], m["top"]))
        for i, m in enumerate(found, start=1):
            m["index"] = i
        return found

    def _virtual_screen() -> dict[str, int]:
        u = _u32()
        return {
            "left": int(u.GetSystemMetrics(76)), "top": int(u.GetSystemMetrics(77)),
            "width": int(u.GetSystemMetrics(78)), "height": int(u.GetSystemMetrics(79)),
        }

    def _dpi_scale() -> float:
        try:
            dpi = _u32().GetDpiForSystem()
            if dpi:
                return round(dpi / 96.0, 2)
        except Exception:  # noqa: BLE001
            pass
        return 1.0

    def _enum_windows() -> list[int]:
        u = _u32()
        handles: list[int] = []
        proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def _cb(hwnd, lparam):  # noqa: ANN001
            handles.append(int(hwnd or 0))
            return True

        callback = proc(_cb)
        u.EnumWindows(callback, 0)
        return handles

    def _win_error(prefix: str, fallback: str = "") -> str:
        code = ctypes.get_last_error()
        return fallback or f"{prefix}（WinError {code}）"

    # --- 输入事件构造 ---

    def _mouse_input(flags: int, dx: int = 0, dy: int = 0, data: int = 0) -> "_INPUT":
        inp = _INPUT()
        inp.type = _INPUT_MOUSE
        inp.u.mi = _MOUSEINPUT(dx=dx, dy=dy, mouseData=data & 0xFFFFFFFF,
                               dwFlags=flags, time=0, dwExtraInfo=0)
        return inp

    def _key_input(vk: int = 0, scan: int = 0, flags: int = 0) -> "_INPUT":
        inp = _INPUT()
        inp.type = _INPUT_KEYBOARD
        inp.u.ki = _KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=0)
        return inp

    def _send_inputs(inputs: list["_INPUT"]) -> None:
        """发送一组输入事件；被测试替换时用于断言事件内容而不真正动键鼠。"""
        if not inputs:
            return
        n = len(inputs)
        arr = (_INPUT * n)(*inputs)
        sent = _u32().SendInput(n, arr, ctypes.sizeof(_INPUT))
        if sent != n:
            detail = _win_error("SendInput 未完全发送")
            if sent == 0:
                detail += ("；可能原因：目标窗口以管理员身份运行（UIPI 拦截）、桌面已锁定，"
                           "或当前处于 UAC 安全桌面")
            raise OSError(detail)

    _BUTTON_FLAGS = {
        "left": (_MOUSEEVENTF_LEFTDOWN, _MOUSEEVENTF_LEFTUP),
        "right": (_MOUSEEVENTF_RIGHTDOWN, _MOUSEEVENTF_RIGHTUP),
        "middle": (_MOUSEEVENTF_MIDDLEDOWN, _MOUSEEVENTF_MIDDLEUP),
    }

    _KEY_ALIASES: dict[str, int] = {
        "ctrl": 0x11, "control": 0x11, "alt": 0x12, "shift": 0x10, "win": 0x5B,
        "enter": 0x0D, "return": 0x0D, "esc": 0x1B, "escape": 0x1B, "tab": 0x09,
        "space": 0x20, "backspace": 0x08, "delete": 0x2E, "del": 0x2E, "insert": 0x2D,
        "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
        "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22, "capslock": 0x14,
        "f1": 0x70, "f2": 0x71, "f3": 0x72, "f4": 0x73, "f5": 0x74, "f6": 0x75,
        "f7": 0x76, "f8": 0x77, "f9": 0x78, "f10": 0x79, "f11": 0x7A, "f12": 0x7B,
    }
    _EXTENDED_VKS = frozenset({
        0x26, 0x28, 0x25, 0x27, 0x2E, 0x2D, 0x24, 0x23, 0x21, 0x22, 0x5B,
    })

    def _resolve_keys(keys: str) -> list[int]:
        """把 'ctrl+shift+s' 这类组合键解析成虚拟键列表；非法返回 ValueError。"""
        tokens = [t.strip().lower() for t in str(keys or "").split("+") if t.strip()]
        if not tokens:
            raise ValueError("keys 为空，应形如 'ctrl+s' 或 'enter'")
        if len(tokens) > 4:
            raise ValueError("组合键最多 4 个键")
        vks: list[int] = []
        for tok in tokens:
            if tok in _KEY_ALIASES:
                vks.append(_KEY_ALIASES[tok])
                continue
            if len(tok) == 1 and ord(tok) < 128:
                ch = tok.upper()
                if "A" <= ch <= "Z" or "0" <= ch <= "9":
                    vks.append(ord(ch))
                    continue
                scan = _u32().VkKeyScanW(ord(tok))
                if scan == -1:
                    raise ValueError(f"无法映射按键：{tok!r}")
                vks.append(scan & 0xFF)
                continue
            raise ValueError(f"不认识的按键名：{tok!r}")
        return vks

    def _check_estop_hotkey() -> bool:
        u = _u32()
        return all(bool(u.GetAsyncKeyState(vk) & 0x8000) for vk in ESTOP_VKS)


def _platform_error() -> str:
    return _err("电脑操作工具目前仅支持 Windows（当前系统非 Windows）", available=False)


def _check_estop() -> bool:
    """检查急停：显式标志或全局热键。命中即置位并返回 True。"""
    if _STATE.get("estop"):
        return True
    if IS_WINDOWS:
        try:
            if _check_estop_hotkey():
                _STATE["estop"] = True
                return True
        except Exception:  # noqa: BLE001
            pass
    return False


# ---------------------------------------------------------------------------
# 坐标换算（纯逻辑，可离线测试）
# ---------------------------------------------------------------------------

def normalize_point(x: float, y: float, capture: dict[str, Any]) -> tuple[int, int]:
    """0-1000 归一化坐标 → 截屏覆盖区域的物理屏幕像素坐标。"""
    fx = max(0.0, min(1000.0, float(x))) / 1000.0
    fy = max(0.0, min(1000.0, float(y))) / 1000.0
    px = float(capture["left"]) + fx * float(capture["width"])
    py = float(capture["top"]) + fy * float(capture["height"])
    return int(round(px)), int(round(py))


def _capture_max_age_s() -> float:
    """截图基准最长可用时长（秒）；环境变量非法或非正数时回退默认值。"""
    try:
        value = float(os.environ.get("YOAI_CAPTURE_MAX_AGE_S", "").strip())
        return value if value > 0 else _DEFAULT_CAPTURE_MAX_AGE_S
    except ValueError:
        return _DEFAULT_CAPTURE_MAX_AGE_S


def _resolve_point(x: float, y: float, coord: str) -> tuple[int, int]:
    mode = str(coord or "norm").strip().lower()
    if mode in ("screen", "px", "pixel"):
        return int(round(float(x))), int(round(float(y)))
    if mode in ("norm", "normalized"):
        cap = _STATE.get("last_capture")
        if not isinstance(cap, dict):
            raise ValueError("尚无截图基准：请先调用 computer_inspect(action='capture')，或改用 coord='screen' 传屏幕像素坐标")
        captured_at = cap.get("captured_at")
        if isinstance(captured_at, (int, float)) and captured_at > 0:
            age = time.time() - float(captured_at)
            limit = _capture_max_age_s()
            if age > limit:
                raise ValueError(
                    f"最近一次截图已过去 {int(age)} 秒（超过 {int(limit)} 秒时效），界面可能已经变化："
                    "请先重新调用 computer_inspect(action='capture') 获取新截图，再按新基准报归一化坐标")
        return normalize_point(x, y, cap)
    raise ValueError(f"未知 coord 模式：{coord!r}（可用 'norm' 或 'screen'）")


# ---------------------------------------------------------------------------
# 感知类工具
# ---------------------------------------------------------------------------

def screen_info() -> str:
    """获取桌面环境信息：显示器列表（编号/边界/主屏）、DPI 缩放、当前前台窗口与光标位置。只读。

    返回 JSON。坐标单位是物理屏幕像素（本进程已开启 DPI 感知）。"""
    if not IS_WINDOWS:
        return _platform_error()
    try:
        _ensure_dpi_aware()
        u = _u32()
        monitors = _list_monitors()
        pt = wintypes.POINT()
        u.GetCursorPos(ctypes.byref(pt))
        return _json({
            "ok": True,
            "platform": "windows",
            "dpi_scale": _dpi_scale(),
            "virtual_screen": _virtual_screen(),
            "monitors": monitors,
            "foreground_window": _foreground_info(),
            "cursor": {"x": int(pt.x), "y": int(pt.y)},
            "monitor_param": "computer_inspect(action='capture') 的 monitor：0=主屏，1..N=monitors 里的 index，-1=所有屏拼成的虚拟屏",
        })
    except Exception as exc:  # noqa: BLE001
        return _err(f"{type(exc).__name__}: {exc}")


def window_list(limit: int = 60) -> str:
    """列出当前可见的顶层窗口：句柄、标题、进程名、边界、是否前台/最小化。只读。

    limit 限制条数（1-100）。用于确认目标窗口叫什么、找到要操作/激活的窗口。"""
    if not IS_WINDOWS:
        return _platform_error()
    try:
        u = _u32()
        limit = max(1, min(100, int(limit)))
        fg = u.GetForegroundWindow()
        fg_id = int(fg) if fg else 0
        items: list[dict[str, Any]] = []
        for hwnd in _enum_windows():
            if not hwnd or not u.IsWindowVisible(hwnd) or _is_cloaked(hwnd):
                continue
            title = _window_text(hwnd)
            if not title:
                continue
            rect = _window_rect(hwnd)
            if rect["width"] <= 0 or rect["height"] <= 0:
                continue
            pid = wintypes.DWORD(0)
            u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            items.append({
                "handle": int(hwnd),
                "title": title[:120],
                "process": _process_name(pid.value),
                "rect": rect,
                "is_foreground": hwnd == fg_id,
                "minimized": bool(u.IsIconic(hwnd)),
            })
        items.sort(key=lambda w: (not w["is_foreground"], -w["rect"]["width"] * w["rect"]["height"]))
        return _json({"ok": True, "count": len(items[:limit]), "windows": items[:limit]})
    except Exception as exc:  # noqa: BLE001
        return _err(f"{type(exc).__name__}: {exc}")


def _draw_grid(img: Any) -> Any:
    """在截图上叠加 0-1000 归一化坐标网格（每 100 一格，带刻度标签）。"""
    from PIL import ImageDraw, ImageFont

    overlay = img.convert("RGBA")
    draw = ImageDraw.Draw(overlay)
    w, h = overlay.size
    try:
        font = ImageFont.load_default(size=13)
    except TypeError:  # 旧 Pillow 没有 size 参数
        font = ImageFont.load_default()
    line_color = (255, 40, 40, 130)
    label_bg = (255, 255, 255, 200)
    for i in range(0, _GRID_STEPS + 1):
        ratio = i / _GRID_STEPS
        gx = int(round(ratio * (w - 1)))
        gy = int(round(ratio * (h - 1)))
        draw.line([(gx, 0), (gx, h - 1)], fill=line_color, width=1)
        draw.line([(0, gy), (w - 1, gy)], fill=line_color, width=1)
        label = str(i * 100)
        if i not in (0, _GRID_STEPS):  # 边角标签不叠线
            _label(draw, font, (gx + 3, 2), label, label_bg)
            _label(draw, font, (2, gy + 2), label, label_bg)
    return overlay.convert("RGB")


def _label(draw: Any, font: Any, pos: tuple[int, int], text: str, bg: tuple[int, ...]) -> None:
    try:
        box = draw.textbbox(pos, text, font=font)
        draw.rectangle((box[0] - 2, box[1] - 1, box[2] + 2, box[3] + 1), fill=bg)
    except Exception:  # noqa: BLE001
        pass
    draw.text(pos, text, fill=(200, 0, 0), font=font)


def _prune_captures(caps_dir: Path) -> None:
    try:
        files = sorted(caps_dir.glob("capture_*.png"), key=lambda p: p.stat().st_mtime, reverse=True)
        for old in files[_MAX_CAPTURES_KEPT:]:
            old.unlink(missing_ok=True)
    except Exception:  # noqa: BLE001
        pass


def screen_capture(monitor: int = 0, scale: float = 0.5, grid: bool = True) -> str:
    """截屏并保存 PNG：默认主屏、缩到 0.5 倍、叠加 0-1000 坐标网格。只读。

    monitor：0=主屏，1..N=screen_info 里的显示器编号，-1=所有屏幕拼成的虚拟屏。
    scale：0.1-1.0 缩放比例（越小越省上下文）。grid：是否叠加归一化坐标网格。
    返回 JSON 含 path（本地 PNG 绝对路径）与 screen_rect（该截图覆盖的屏幕物理像素范围）。
    后续 computer_action 用 coord='norm' 报 0-1000 坐标，就相对这张截图换算。"""
    if not IS_WINDOWS:
        return _platform_error()
    try:
        _ensure_dpi_aware()
        from PIL import ImageGrab  # 延迟导入：缺 Pillow 时给明确错误

        scale = max(0.1, min(1.0, float(scale)))
        monitors = _list_monitors()
        if int(monitor) == -1:
            rect = _virtual_screen()
        elif int(monitor) == 0:
            primary = next((m for m in monitors if m["is_primary"]), None)
            rect = primary or (monitors[0] if monitors else _virtual_screen())
        else:
            match = next((m for m in monitors if m["index"] == int(monitor)), None)
            if match is None:
                return _err(f"显示器编号 {monitor} 不存在（可用 0=主屏, -1=全部, 1..{len(monitors)}）")
            rect = match
        left, top = int(rect["left"]), int(rect["top"])
        width, height = int(rect["width"]), int(rect["height"])
        if width <= 0 or height <= 0:
            return _err("无法获取有效的屏幕区域")
        bbox = (left, top, left + width, top + height)
        try:
            img = ImageGrab.grab(bbox=bbox, all_screens=True)
        except TypeError:
            img = ImageGrab.grab(bbox=bbox)
        if img.size != (width, height):
            # 某些环境多屏 bbox 相对坐标系不同：以实际截到的尺寸为准
            width, height = int(img.size[0]), int(img.size[1])
        orig_w, orig_h = img.size
        new_w = max(1, int(round(orig_w * scale)))
        new_h = max(1, int(round(orig_h * scale)))
        if (new_w, new_h) != img.size:
            img = img.resize((new_w, new_h))
        if grid:
            img = _draw_grid(img)

        caps_dir = _out_dir() / "captures"
        caps_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d_%H%M%S") + f"_{int((time.time() % 1) * 1000):03d}"
        path = caps_dir / f"capture_{stamp}.png"
        img.save(path, format="PNG")
        _prune_captures(caps_dir)

        meta = {"path": str(path), "left": left, "top": top, "width": width,
                "height": height, "image_width": new_w, "image_height": new_h,
                "scale": scale, "monitor": int(monitor), "captured_at": time.time()}
        _STATE["last_capture"] = meta
        _audit("screen_capture", {"monitor": monitor, "scale": scale, "grid": grid}, True, str(path))
        return _json({
            "ok": True,
            **meta,
            "coord_space": "computer_action 默认 coord='norm' 用 0-1000 归一化坐标，相对本张截图",
            "hint": "当前网关若不能看图：可把本路径交给支持视觉的模型/工具描述画面；窗口与元素信息用 computer_inspect(action='windows')。",
        })
    except Exception as exc:  # noqa: BLE001
        return _err(f"{type(exc).__name__}: {exc}")


def desktop_tree(max_elements: int = 60) -> str:
    """读取当前前台窗口的 Windows UI Automation 元素树（文本化界面感知，不依赖视觉）。只读。

    返回控件类型/名称/边界/可用性列表；需要可选依赖 uiautomation，未安装时如实返回
    available=false（不会假装成功）。max_elements 限制节点数（1-200）。"""
    if not IS_WINDOWS:
        return _platform_error()
    try:
        import uiautomation as auto  # type: ignore[import-not-found]
    except Exception:  # noqa: BLE001
        return _json({
            "ok": False, "available": False,
            "reason": "未安装可选依赖 uiautomation（pip install uiautomation 后可用 UI 自动化元素树）",
            "fallback": "用 computer_inspect(action='capture') 截图 + computer_inspect(action='windows') 获取窗口信息",
        })
    try:
        max_elements = max(1, min(200, int(max_elements)))
        root = auto.GetForegroundControl() or auto.GetRootControl()
        nodes = _collect_uia_nodes(root, max_elements)
        return _json({"ok": True, "available": True, "count": len(nodes), "elements": nodes})
    except Exception as exc:  # noqa: BLE001
        return _err(f"{type(exc).__name__}: {exc}", available=False)


def _collect_uia_nodes(root: Any, max_elements: int, max_depth: int = 8) -> list[dict[str, Any]]:
    """广度优先收集 UIA 控件（对控件对象只做鸭子类型读取，便于离线单测）。"""
    out: list[dict[str, Any]] = []
    queue: list[tuple[Any, int]] = [(root, 0)]
    while queue and len(out) < max_elements:
        ctrl, depth = queue.pop(0)
        if depth > max_depth:
            continue
        try:
            name = str(ctrl.Name or "").strip()
            ctype = str(getattr(ctrl, "ControlTypeName", "") or "")
            rect = getattr(ctrl, "BoundingRectangle", None)
            box = None
            if rect is not None:
                box = {"left": int(getattr(rect, "left", 0)), "top": int(getattr(rect, "top", 0)),
                       "width": int(getattr(rect, "right", 0) - getattr(rect, "left", 0)),
                       "height": int(getattr(rect, "bottom", 0) - getattr(rect, "top", 0))}
            if name or ctype in ("ButtonControl", "EditControl", "ListItemControl", "MenuItemControl"):
                is_pwd = False
                try:
                    is_pwd = bool(getattr(ctrl, "IsPassword", False))
                except Exception:  # noqa: BLE001
                    is_pwd = False
                node = {"type": ctype, "name": name[:120], "rect": box,
                        "enabled": bool(getattr(ctrl, "IsEnabled", True))}
                if is_pwd:
                    node["password"] = True
                out.append(node)
        except Exception:  # noqa: BLE001
            continue
        try:
            children = ctrl.GetChildren()
        except Exception:  # noqa: BLE001
            children = []
        for child in children or []:
            queue.append((child, depth + 1))
    return out


# ---------------------------------------------------------------------------
# 执行类工具
# ---------------------------------------------------------------------------

def mouse_action(action: str, x: int = 0, y: int = 0, x2: int = 0, y2: int = 0,
                 button: str = "left", clicks: int = 1, amount: int = 0,
                 coord: str = "norm") -> str:
    """执行鼠标动作：move / click / double_click / right_click / middle_click / drag / scroll。

    坐标：coord='norm'（默认）用 0-1000 归一化坐标，相对最近一次 computer_inspect(action='capture') 的截图；
    coord='screen' 用物理屏幕像素坐标。drag 用 (x,y)→(x2,y2)；scroll 用 amount（正=向上滚，
    负=向下，±1 约 3 行）；click 可用 clicks=2/3 或 double_click。"""
    if not IS_WINDOWS:
        return _platform_error()
    try:
        _ensure_dpi_aware()
        if _check_estop():
            return _err("已急停：未执行动作。调用 reset_estop() 或重新发起任务后恢复")
        act = str(action or "").strip().lower()
        if act not in ("move", "click", "double_click", "right_click", "middle_click",
                       "drag", "scroll"):
            return _err(f"未知 action：{action!r}（可用 move/click/double_click/right_click/"
                        "middle_click/drag/scroll）")
        u = _u32()
        px, py = _resolve_point(x, y, coord)
        detail: dict[str, Any] = {"action": act, "screen_xy": [px, py]}

        if act == "move":
            u.SetCursorPos(px, py)
        elif act == "drag":
            px2, py2 = _resolve_point(x2, y2, coord)
            down, up = _BUTTON_FLAGS.get(str(button).lower(), _BUTTON_FLAGS["left"])
            u.SetCursorPos(px, py)
            time.sleep(0.04)
            _send_inputs([_mouse_input(down)])
            # 缓入缓出轨迹（类似人手拖动）：先慢起、中间快、到终点前减速并短暂停稳再松手
            steps = 18
            for i in range(1, steps + 1):
                if _STATE.get("estop"):
                    _send_inputs([_mouse_input(up)])
                    return _err("拖动过程中触发急停，已松开按键")
                t = i / float(steps)
                ease = t * t * (3.0 - 2.0 * t)
                mid_x = int(round(px + (px2 - px) * ease))
                mid_y = int(round(py + (py2 - py) * ease))
                u.SetCursorPos(mid_x, mid_y)
                time.sleep(0.009)
            u.SetCursorPos(px2, py2)
            time.sleep(0.04)  # 松手前短暂停稳，避免拖放目标未高亮就释放
            _send_inputs([_mouse_input(up)])
            detail["to"] = [px2, py2]
        elif act == "scroll":
            amount = max(-50, min(50, int(amount or 0)))
            if amount == 0:
                return _err("scroll 需要非零的 amount（正=上滚，负=下滚）")
            if px or py:
                u.SetCursorPos(px, py)
                time.sleep(0.02)
            _send_inputs([_mouse_input(_MOUSEEVENTF_WHEEL, data=amount * 120)])
            detail["amount"] = amount
        else:
            if act == "double_click":
                btn, times = "left", 2
            elif act == "right_click":
                btn, times = "right", 1
            elif act == "middle_click":
                btn, times = "middle", 1
            else:
                btn, times = str(button or "left").lower(), max(1, min(3, int(clicks or 1)))
            if btn not in _BUTTON_FLAGS:
                return _err(f"未知 button：{button!r}（可用 left/right/middle）")
            down, up = _BUTTON_FLAGS[btn]
            u.SetCursorPos(px, py)
            time.sleep(0.02)
            for i in range(times):
                _send_inputs([_mouse_input(down), _mouse_input(up)])
                if i + 1 < times:
                    time.sleep(0.07)
            detail["button"] = btn
            detail["clicks"] = times

        time.sleep(0.02)
        fg = _foreground_info()
        detail["foreground"] = fg.get("title", "")
        _audit("mouse_action", {"action": act, "x": x, "y": y, "coord": coord,
                                "x2": x2, "y2": y2, "amount": amount}, True, _json(detail))
        return _json({"ok": True, **detail})
    except Exception as exc:  # noqa: BLE001
        _audit("mouse_action", {"action": action}, False, f"{type(exc).__name__}: {exc}")
        return _err(f"{type(exc).__name__}: {exc}")


def _focused_is_password() -> bool:
    """当前焦点控件是否为密码框（UIA IsPassword）。未装 uiautomation/读取失败一律按 False。"""
    try:
        import uiautomation as auto  # type: ignore[import-not-found]
        ctrl = auto.GetFocusedControl()
        return bool(ctrl is not None and getattr(ctrl, "IsPassword", False))
    except Exception:  # noqa: BLE001
        return False


def key_action(action: str = "type", text: str = "", keys: str = "") -> str:
    """执行键盘动作：action='type' 用 text 输入文本（Unicode 注入，支持中文，≤3000 字）；
    action='press' 用 keys 按组合键（如 'ctrl+s'、'alt+f4'、'enter'、'ctrl+shift+esc'）。"""
    if not IS_WINDOWS:
        return _platform_error()
    try:
        _ensure_dpi_aware()
        if _check_estop():
            return _err("已急停：未执行动作。调用 reset_estop() 或重新发起任务后恢复")
        act = str(action or "type").strip().lower()
        if act == "type":
            payload = str(text or "")
            if not payload:
                return _err("type 需要非空 text")
            if _focused_is_password():
                return _err("当前焦点是密码框，出于安全考虑拒绝自动输入密码")
            if len(payload) > _MAX_TYPE_CHARS:
                return _err(f"text 过长（{len(payload)} 字 > 上限 {_MAX_TYPE_CHARS}），请分段输入")
            raw = payload.encode("utf-16-le")
            events: list[_INPUT] = []
            for i in range(0, len(raw), 2):
                unit = raw[i] | (raw[i + 1] << 8)
                events.append(_key_input(scan=unit, flags=_KEYEVENTF_UNICODE))
                events.append(_key_input(scan=unit, flags=_KEYEVENTF_UNICODE | _KEYEVENTF_KEYUP))
            # 分块发送，单次 SendInput 不宜过大
            for i in range(0, len(events), 200):
                if _STATE.get("estop"):
                    return _err("输入过程中触发急停，已中止")
                _send_inputs(events[i:i + 200])
            detail = {"action": "type", "chars": len(payload), "preview": payload[:60]}
        elif act == "press":
            vks = _resolve_keys(keys)
            events = []
            for vk in vks:
                flags = _KEYEVENTF_EXTENDEDKEY if vk in _EXTENDED_VKS else 0
                events.append(_key_input(vk=vk, flags=flags))
            for vk in reversed(vks):
                flags = (_KEYEVENTF_EXTENDEDKEY if vk in _EXTENDED_VKS else 0) | _KEYEVENTF_KEYUP
                events.append(_key_input(vk=vk, flags=flags))
            _send_inputs(events)
            detail = {"action": "press", "keys": keys, "vks": vks}
        else:
            return _err(f"未知 action：{action!r}（可用 type / press）")
        time.sleep(0.03)
        _audit("key_action", {"action": act, "keys": keys, "text": text}, True, _json(detail))
        return _json({"ok": True, **detail})
    except Exception as exc:  # noqa: BLE001
        _audit("key_action", {"action": action, "keys": keys}, False, f"{type(exc).__name__}: {exc}")
        return _err(f"{type(exc).__name__}: {exc}")


def _find_window(handle: int = 0, title_contains: str = "") -> int:
    """按句柄或标题子串（不区分大小写）找可见顶层窗口；找不到返回 0。"""
    u = _u32()
    if int(handle or 0) > 0:
        h = int(handle)
        return h if u.IsWindow(h) else 0
    needle = str(title_contains or "").strip().lower()
    if not needle:
        return 0
    for hwnd in _enum_windows():
        if not hwnd or not u.IsWindowVisible(hwnd):
            continue
        if needle in _window_text(hwnd).lower():
            return hwnd
    return 0


def window_action(action: str, handle: int = 0, title_contains: str = "") -> str:
    """对窗口执行操作：activate（激活/还原到前台）/ minimize / maximize / close。

    目标用 handle（computer_inspect(action='windows') 返回的句柄）或 title_contains（标题子串，取第一个匹配）指定。"""
    if not IS_WINDOWS:
        return _platform_error()
    detail: dict[str, Any] = {"action": action, "title_contains": title_contains, "handle": handle}
    try:
        _ensure_dpi_aware()
        if _check_estop():
            return _err("已急停：未执行动作。调用 reset_estop() 或重新发起任务后恢复")
        act = str(action or "").strip().lower()
        if act not in ("activate", "minimize", "maximize", "close"):
            return _err(f"未知 action：{action!r}（可用 activate/minimize/maximize/close）")
        hwnd = _find_window(handle, title_contains)
        if not hwnd:
            return _err("未找到匹配的可见窗口（用 computer_inspect(action='windows') 查看可用窗口）")
        u = _u32()
        info = _window_info(hwnd)
        if act == "activate":
            if u.IsIconic(hwnd):
                u.ShowWindow(hwnd, _SW_RESTORE)
            cur_tid = _k32().GetCurrentThreadId()
            fg = u.GetForegroundWindow()
            fg_tid = u.GetWindowThreadProcessId(fg, None) if fg else 0
            attached = False
            if fg_tid and fg_tid != cur_tid:
                attached = bool(u.AttachThreadInput(cur_tid, fg_tid, True))
            try:
                u.BringWindowToTop(hwnd)
                u.SetForegroundWindow(hwnd)
            finally:
                if attached:
                    u.AttachThreadInput(cur_tid, fg_tid, False)
        elif act == "minimize":
            u.ShowWindow(hwnd, _SW_MINIMIZE)
        elif act == "maximize":
            u.ShowWindow(hwnd, _SW_SHOWMAXIMIZED)
        else:
            u.PostMessageW(hwnd, _WM_CLOSE, 0, 0)
        time.sleep(0.08)
        after = _window_info(hwnd) if u.IsWindow(hwnd) else None
        detail.update({"window": info, "after_foreground": _foreground_info().get("title", "")})
        if after is not None:
            detail["after"] = {"title": after["title"], "is_foreground": after["is_foreground"],
                               "minimized": after["minimized"]}
        _audit("window_action", {"action": act, "handle": hwnd, "title": info["title"]}, True, _json(detail))
        return _json({"ok": True, **detail})
    except Exception as exc:  # noqa: BLE001
        _audit("window_action", {"action": action}, False, f"{type(exc).__name__}: {exc}")
        return _err(f"{type(exc).__name__}: {exc}")


def computer_action(action: str, x: int = 0, y: int = 0, x2: int = 0, y2: int = 0,
                    button: str = "left", clicks: int = 1, amount: int = 0,
                    coord: str = "norm", text: str = "", keys: str = "",
                    handle: int = 0, title_contains: str = "") -> str:
    """执行电脑动作统一入口（执行类，需确认；急停 Ctrl+Alt+Q）。action 取：

    鼠标：move / click / double_click / right_click / middle_click / drag / scroll。
    坐标 coord='norm'（默认）用 0-1000 归一化坐标，相对最近一次 computer_inspect(action='capture')
    的截图；coord='screen' 用物理屏幕像素坐标。drag 用 (x,y)→(x2,y2)；scroll 用 amount
    （正=上滚，负=下滚，±1 约 3 行）；click 可用 clicks=2/3 或 double_click；button=left/right/middle。

    键盘：type 用 text 输入文本（Unicode 注入，支持中文，≤3000 字；焦点是密码框会拒绝）；
    press 用 keys 按组合键（如 'ctrl+s'、'alt+f4'、'enter'、'ctrl+shift+esc'）。

    窗口：activate（激活/还原到前台）/ minimize / maximize / close；目标用 handle
    （computer_inspect(action='windows') 返回的句柄）或 title_contains（标题子串，取第一个匹配）。
    多步连续操作可用 computer_batch。"""
    act = str(action or "").strip().lower()
    if act in ("move", "click", "double_click", "right_click", "middle_click", "drag", "scroll"):
        return mouse_action(act, x=x, y=y, x2=x2, y2=y2, button=button, clicks=clicks,
                            amount=amount, coord=coord)
    if act in ("type", "press"):
        return key_action(act, text=text, keys=keys)
    if act in ("activate", "minimize", "maximize", "close"):
        return window_action(act, handle=handle, title_contains=title_contains)
    return _err(f"未知 action：{action!r}（鼠标 move/click/double_click/right_click/middle_click/"
                "drag/scroll；键盘 type/press；窗口 activate/minimize/maximize/close）")


def _resolve_step_xy(step: dict[str, Any]) -> tuple[float, float, str]:
    """批处理步骤的落点：优先 ref（元素引用），否则用 x/y + coord。"""
    ref = str(step.get("ref") or "").strip()
    if ref:
        resolver = _REF_RESOLVER
        if not callable(resolver):
            raise ValueError("ref 元素引用只在 computer_task 会话内有效；请改用屏幕坐标 coord='screen'")
        point = resolver(ref) or {}
        if "x" not in point or "y" not in point:
            raise ValueError(f"元素引用 {ref} 解析失败")
        return float(point["x"]), float(point["y"]), "screen"
    return step.get("x", 0), step.get("y", 0), str(step.get("coord") or "norm")


def _uia_has_text(needle: str, max_elements: int = 120) -> bool:
    """当前前台窗口的 UI Automation 树里是否出现包含 needle 的控件名。"""
    try:
        import uiautomation as auto  # type: ignore[import-not-found]
    except Exception:  # noqa: BLE001
        return False
    try:
        root = auto.GetForegroundControl() or auto.GetRootControl()
        nodes = _collect_uia_nodes(root, max_elements, max_depth=6)
        low = needle.lower()
        return any(low in str(n.get("name") or "").lower() for n in nodes)
    except Exception:  # noqa: BLE001
        return False


def _wait_until_step(step: dict[str, Any]) -> tuple[bool, str]:
    """条件等待：直到窗口标题出现 / UIA 出现文本 / 画面稳定，或超时。"""
    t0 = time.time()
    try:
        timeout = max(0.1, min(30.0, float(step.get("timeout_s", step.get("seconds", 5.0)))))
    except (TypeError, ValueError):
        timeout = 5.0
    condition = str(step.get("condition") or "").strip().lower()
    if not condition:
        if step.get("title"):
            condition = "window"
        elif step.get("text"):
            condition = "text"
        else:
            condition = "stable"

    if condition == "stable":
        from yoai import computer_perception as cp

        try:
            quiet_s = max(0.05, min(2.0, float(step.get("quiet_s", 0.35))))
        except (TypeError, ValueError):
            quiet_s = 0.35
        res = cp.wait_for_stable(quiet_s=quiet_s, timeout_s=timeout)
        waited = round(time.time() - t0, 3)
        if not res.get("available"):
            # 抓屏不可用（非 Windows 等）：诚实降级为短暂等待，不假装检测到了稳定
            time.sleep(min(timeout, 0.2))
            return True, _json({"ok": True, "tool": "wait_until", "condition": "stable",
                                "satisfied": False, "degraded": True,
                                "waited_s": round(time.time() - t0, 3)})
        satisfied = bool(res.get("stable"))
        return satisfied, _json({"ok": satisfied, "tool": "wait_until", "condition": "stable",
                                 "satisfied": satisfied, "waited_s": waited,
                                 "samples": res.get("samples")})

    detail: dict[str, Any] = {}
    if condition == "window":
        needle = str(step.get("title") or "").strip()
        if not needle:
            return False, _err("wait_until window 需要 title（窗口标题片段）")
        detail["title"] = needle
        check: Callable[[], bool] = lambda: bool(_find_window(title_contains=needle))  # noqa: E731
    elif condition == "text":
        needle = str(step.get("text") or "").strip()
        if not needle:
            return False, _err("wait_until text 需要 text（控件文本片段）")
        detail["text"] = needle
        check = lambda: _uia_has_text(needle)  # noqa: E731
    else:
        return False, _err(f"未知 wait_until condition：{condition!r}（可用 window/text/stable）")

    satisfied = False
    while True:
        if _check_estop():
            return False, _err("wait_until 等待期间触发急停")
        try:
            if check():
                satisfied = True
                break
        except Exception:  # noqa: BLE001
            pass
        if time.time() - t0 >= timeout:
            break
        time.sleep(0.15)
    waited = round(time.time() - t0, 3)
    return satisfied, _json({"ok": satisfied, "tool": "wait_until", "condition": condition,
                             "satisfied": satisfied, "waited_s": waited, **detail})


def _batch_step(step: dict[str, Any]) -> tuple[bool, str]:
    """执行批处理中的单步，返回 (ok, 结果JSON字符串)。"""
    tool = str(step.get("tool") or "").strip().lower()
    if tool == "wait":
        seconds = max(0.0, min(5.0, float(step.get("seconds", 0.5))))
        time.sleep(seconds)
        return True, _json({"ok": True, "tool": "wait", "seconds": seconds})
    if tool == "wait_until":
        return _wait_until_step(step)
    if tool in ("click", "right_click", "double_click", "move", "drag", "scroll"):
        try:
            x, y, coord = _resolve_step_xy(step)
        except ValueError as exc:
            return False, _err(str(exc))
        out = mouse_action(tool, int(x), int(y),
                           int(step.get("x2", 0)), int(step.get("y2", 0)),
                           str(step.get("button", "left")), int(step.get("clicks", 1)),
                           int(step.get("amount", 0)), coord)
        return bool(json.loads(out).get("ok")), out
    if tool == "type":
        out = key_action("type", text=str(step.get("text", "")))
        return bool(json.loads(out).get("ok")), out
    if tool == "press":
        out = key_action("press", keys=str(step.get("keys", "")))
        return bool(json.loads(out).get("ok")), out
    if tool == "activate_window":
        out = window_action("activate", int(step.get("handle", 0)), str(step.get("title", "")))
        return bool(json.loads(out).get("ok")), out
    if tool in ("minimize_window", "maximize_window", "close_window"):
        act = {"minimize_window": "minimize", "maximize_window": "maximize",
               "close_window": "close"}[tool]
        out = window_action(act, int(step.get("handle", 0)), str(step.get("title", "")))
        return bool(json.loads(out).get("ok")), out
    return False, _err(f"未知批处理步骤 tool：{tool!r}（可用 click/right_click/double_click/move/drag/"
                       "scroll/type/press/wait/activate_window/minimize_window/maximize_window/close_window）")


def computer_batch(steps: str) -> str:
    """一次执行多步鼠标/键盘/等待动作（JSON 数组字符串），减少模型往返、逼近实时操作。

    每步是对象，字段 tool 指定类型：
      {"tool":"click","x":500,"y":300,"coord":"norm"}
      {"tool":"double_click","x":..,"y":..} / {"tool":"right_click",...} / {"tool":"move",...}
      {"tool":"drag","x":..,"y":..,"x2":..,"y2":..}   {"tool":"scroll","amount":-5}
      {"tool":"type","text":"你好"}   {"tool":"press","keys":"ctrl+s"}
      {"tool":"wait","seconds":0.5}
      {"tool":"activate_window","title":"记事本"} / minimize_window / maximize_window / close_window
    坐标默认 coord='norm'（0-1000 相对最近截图）。最多 30 步；任一步失败即停止并返回已执行结果；
    每步之间检查急停（Ctrl+Alt+Q）。"""
    if not IS_WINDOWS:
        return _platform_error()
    try:
        raw = str(steps or "").strip()
        try:
            items = json.loads(raw)
        except json.JSONDecodeError as exc:
            return _err(f"steps 不是合法 JSON：{exc}")
        if not isinstance(items, list) or not items:
            return _err("steps 必须是非空 JSON 数组")
        if len(items) > _MAX_BATCH_STEPS:
            return _err(f"一次最多 {_MAX_BATCH_STEPS} 步（给了 {len(items)} 步），请拆成多次调用")
        results: list[Any] = []
        executed = 0
        all_ok = True
        for i, step in enumerate(items):
            if _check_estop():
                results.append({"index": i, "ok": False, "error": "已急停：后续步骤未执行"})
                all_ok = False
                break
            if not isinstance(step, dict):
                results.append({"index": i, "ok": False, "error": "步骤必须是 JSON 对象"})
                all_ok = False
                break
            hook = _ACTION_HOOK
            if callable(hook):
                try:
                    hook(step)
                except Exception:  # noqa: BLE001 - 钩子失败不影响动作执行
                    pass
            ok, out = _batch_step(step)
            executed += 1
            try:
                parsed = json.loads(out)
            except Exception:  # noqa: BLE001
                parsed = {"raw": out}
            results.append({"index": i, "tool": step.get("tool", ""), **parsed})
            if not ok:
                all_ok = False
                break
            time.sleep(0.04)
        _audit("computer_batch", {"count": len(items)}, all_ok, f"executed={executed}")
        return _json({"ok": all_ok, "executed": executed, "total": len(items), "results": results})
    except Exception as exc:  # noqa: BLE001
        return _err(f"{type(exc).__name__}: {exc}")


# ---------------------------------------------------------------------------
# 工具装配
# ---------------------------------------------------------------------------

def computer_inspect(action: str = "info", monitor: int = 0, scale: float = 0.5,
                     grid: bool = True, limit: int = 60,
                     max_elements: int = 60) -> str:
    """电脑桌面只读感知统一入口（只读，免确认）。action 取：
    info=显示器列表/DPI/前台窗口/光标位置；
    capture=截屏保存 PNG（monitor：0=主屏，1..N=显示器编号，-1=所有屏虚拟屏；
    scale 缩放倍数；grid 是否叠 0-1000 坐标网格）；
    windows=列出可见顶层窗口（limit 条）；
    tree=读取前台窗口 Windows UI Automation 元素树（max_elements 上限）。
    键鼠/窗口操作仍用 computer_action / computer_batch。"""
    act = str(action or "info").strip().lower()
    if act == "info":
        return screen_info()
    if act in ("capture", "screenshot"):
        return screen_capture(monitor=monitor, scale=scale, grid=grid)
    if act in ("windows", "window_list"):
        return window_list(limit=limit)
    if act in ("tree", "desktop_tree"):
        return desktop_tree(max_elements=max_elements)
    return _err("action 只能是 info / capture / windows / tree")


def computer_tool_specs(root: str | Path, out_dir: str | Path | None = None) -> list[Any]:
    """构建电脑操作工具 specs。root 缺省时用 current dir；截图/审计落 <out_dir>（默认 root/computer）。"""
    base = Path(root or Path.cwd()).resolve()
    set_output_dir(out_dir or (base / "computer"))
    return [
        build_spec(computer_inspect),
        build_spec(computer_action),
        build_spec(computer_batch),
    ]