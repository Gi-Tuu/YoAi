"""本地轻量屏幕感知（不调用模型、零额外依赖）。

目标：把「实时观察」留在本机，用极低成本的降采样指纹检测画面变化/稳定，
只有当界面真的发生变化或模型需要决策时才去截高清图/调模型——省算力。

两种用法：
- ``ScreenMonitor``：后台线程按间隔采样（仅显式实时模式启用，4–10 fps 量级），
  提供 wait_stable / wait_change / snapshot；任务结束即停。
- ``wait_for_stable`` / ``capture_signature``：按需一次性采样（默认模式），
  动作后等画面稳定、做前后差异校验，不常驻线程。
"""

from __future__ import annotations

import os
import threading
import time
from typing import Any, Callable

IS_WINDOWS = os.name == "nt"
DEFAULT_GRID = (48, 27)
#: 单个格子灰度差超过它才算变化，过滤视频压缩/抗锯齿抖动。
PIXEL_DELTA = 12


def _grab_bbox() -> tuple[int, int, int, int] | None:
    """主屏物理像素范围；拿不到时返回 None（ImageGrab 默认主屏）。"""
    try:
        from yoai import computer_tools as ct

        if not ct.IS_WINDOWS:
            return None
        info = ct._list_monitors()  # noqa: SLF001
        primary = next((m for m in info if m.get("is_primary")), None) or (info[0] if info else None)
        if not primary:
            return None
        l, t = int(primary["left"]), int(primary["top"])
        return (l, t, l + int(primary["width"]), t + int(primary["height"]))
    except Exception:  # noqa: BLE001
        return None


def frame_signature(img: Any, grid: tuple[int, int] = DEFAULT_GRID) -> bytes:
    """把任意图片压成固定大小灰度指纹（bytes）。"""
    gray = img.convert("L").resize(grid)
    return bytes(gray.tobytes())


def signature_diff(old: bytes | None, new: bytes | None,
                   threshold: float = 0.002, pixel_delta: int = PIXEL_DELTA) -> dict[str, Any]:
    """比较两帧指纹：返回变化像素占比与是否超过阈值。"""
    if not old or not new or len(old) != len(new) or not new:
        return {"available": False, "changed_pct": 0.0, "changed": False}
    changed = 0
    total = len(new)
    for a, b in zip(old, new):
        if abs(a - b) > pixel_delta:
            changed += 1
    pct = round(changed / float(total), 5)
    return {"available": True, "changed_pct": pct, "changed": pct >= threshold}


def capture_signature(bbox: tuple[int, int, int, int] | None = None,
                      grid: tuple[int, int] = DEFAULT_GRID) -> bytes | None:
    """抓一帧低分辨率指纹；非 Windows / 缺 Pillow / 抓屏失败返回 None（不抛异常）。"""
    if not IS_WINDOWS:
        return None
    try:
        from PIL import ImageGrab

        box = bbox if bbox is not None else _grab_bbox()
        try:
            img = ImageGrab.grab(bbox=box, all_screens=box is None)
        except TypeError:
            img = ImageGrab.grab(bbox=box)
        return frame_signature(img, grid)
    except Exception:  # noqa: BLE001
        return None


class ScreenMonitor:
    """后台低频采样屏幕指纹：只检测变化，不截图落盘、不调模型。"""

    def __init__(
        self,
        interval_s: float = 0.12,
        bbox: tuple[int, int, int, int] | None = None,
        sampler: Callable[[], bytes | None] | None = None,
        change_threshold: float = 0.002,
    ) -> None:
        self.interval_s = max(0.05, min(2.0, float(interval_s)))
        self.bbox = bbox
        self._sampler = sampler or (lambda: capture_signature(self.bbox))
        self.change_threshold = max(0.0, float(change_threshold))
        self._lock = threading.Lock()
        self._sig: bytes | None = None
        self._revision = 0
        self._last_change_ts = 0.0
        self._last_changed_pct = 0.0
        self._samples = 0
        self._errors = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ---- lifecycle ----
    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._last_change_ts = time.monotonic()
        # 同步采第一帧，start 返回后 snapshot 就有数据
        self.sample()
        self._thread = threading.Thread(target=self._loop, name="yoai-screen-monitor", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=1.0)
        self._thread = None

    @property
    def running(self) -> bool:
        return bool(self._thread is not None and self._thread.is_alive())

    def _loop(self) -> None:
        while not self._stop.wait(self.interval_s):
            self.sample()

    # ---- sampling ----
    def sample(self) -> bool:
        """采一帧并更新状态；返回画面是否发生变化。"""
        try:
            sig = self._sampler()
        except Exception:  # noqa: BLE001
            sig = None
        now = time.monotonic()
        with self._lock:
            self._samples += 1
            if sig is None:
                self._errors += 1
                return False
            old = self._sig
            self._sig = sig
            if old is None:
                self._last_change_ts = now
                return False
            diff = signature_diff(old, sig, self.change_threshold)
            self._last_changed_pct = float(diff["changed_pct"])
            if diff["changed"]:
                self._revision += 1
                self._last_change_ts = now
                return True
            return False

    # ---- queries ----
    def signature(self) -> bytes | None:
        with self._lock:
            return self._sig

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "running": self.running,
                "available": self._sig is not None,
                "revision": self._revision,
                "changed_pct": self._last_changed_pct,
                "last_change_age_s": round(max(0.0, time.monotonic() - self._last_change_ts), 3)
                if self._last_change_ts else None,
                "samples": self._samples,
                "errors": self._errors,
            }

    def wait_stable(self, quiet_s: float = 0.35, timeout_s: float = 1.5) -> bool:
        """等到连续 quiet_s 没有变化；超时返回 False。"""
        deadline = time.monotonic() + max(0.0, float(timeout_s))
        while True:
            snap = self.snapshot()
            if snap["available"] and snap["last_change_age_s"] is not None \
                    and snap["last_change_age_s"] >= quiet_s:
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.03)

    def wait_change(self, since_revision: int | None = None,
                    timeout_s: float = 5.0) -> bool:
        """等到画面相对 since_revision 发生变化（默认相对当前 revision）。"""
        with self._lock:
            base = self._revision if since_revision is None else int(since_revision)
        deadline = time.monotonic() + max(0.0, float(timeout_s))
        while time.monotonic() < deadline:
            with self._lock:
                if self._revision > base:
                    return True
            time.sleep(0.03)
        return False

    def wait_change_then_stable(self, since_revision: int | None = None,
                                change_timeout_s: float = 1.2,
                                quiet_s: float = 0.25,
                                stable_timeout_s: float = 0.8) -> dict[str, Any]:
        """先等画面发生一次变化（动作生效信号），再等它稳定；都只花本地采样。"""
        t0 = time.monotonic()
        changed = self.wait_change(since_revision=since_revision, timeout_s=change_timeout_s)
        stable = self.wait_stable(quiet_s=quiet_s, timeout_s=stable_timeout_s)
        return {"changed_event": changed, "settled": stable}


def wait_for_stable(
    quiet_s: float = 0.35,
    timeout_s: float = 1.5,
    poll_s: float = 0.1,
    sampler: Callable[[], bytes | None] | None = None,
) -> dict[str, Any]:
    """一次性等待屏幕稳定（无常驻线程）。

    返回 {"available", "stable", "samples", "changed", "signature"}；
    采样不可用（非 Windows / 抓屏失败）时 available=False 并立即返回，调用方应跳过校验。
    """
    fn = sampler or capture_signature
    deadline = time.monotonic() + max(0.0, float(timeout_s))
    last: bytes | None = None
    stable_since = time.monotonic()
    samples = 0
    changed = False
    while True:
        sig = fn()
        samples += 1
        now = time.monotonic()
        if sig is None:
            return {"available": False, "stable": False, "samples": samples,
                    "changed": changed, "signature": last}
        if last is None:
            last = sig
            stable_since = now
        elif signature_diff(last, sig)["changed"]:
            last = sig
            stable_since = now
            changed = True
        else:
            last = sig
            if now - stable_since >= max(0.0, float(quiet_s)):
                return {"available": True, "stable": True, "samples": samples,
                        "changed": changed, "signature": last}
        if now >= deadline:
            return {"available": True, "stable": (now - stable_since) >= quiet_s,
                    "samples": samples, "changed": changed, "signature": last}
        time.sleep(poll_s)