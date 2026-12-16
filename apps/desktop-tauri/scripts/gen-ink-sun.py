"""生成左下角墨水星球的贴图（透明底 PNG）。

浅色：干刷平涂的红日；深色：近黑的暗星球。用确定性随机种子生成，
可重复运行；产物位于 apps/desktop-tauri/src/assets/。
"""
from pathlib import Path

import numpy as np
from PIL import Image

SIZE = 512
CENTER = (SIZE - 1) / 2
RADIUS = SIZE * 0.455
ASSETS = Path(__file__).resolve().parents[1] / "src" / "assets"


def angular_wobble(theta: np.ndarray, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    out = np.zeros_like(theta)
    for m, amp in [(2, 0.5), (3, 0.28), (5, 0.16), (8, 0.1), (13, 0.06)]:
        out += amp * np.cos(m * theta + rng.uniform(0, 2 * np.pi))
    return out


def bristle(theta: np.ndarray, r: np.ndarray, seed: int, count: int = 46) -> np.ndarray:
    rng = np.random.default_rng(seed)
    out = np.zeros_like(theta)
    weight = 0.0
    for _ in range(count):
        m = rng.integers(22, 96)
        phase = rng.uniform(0, 2 * np.pi)
        radial_freq = rng.uniform(0, 14)
        amp = 1.0 / (1.0 + rng.uniform(0, 1.2))
        out += amp * np.cos(m * theta + radial_freq * r + phase)
        weight += amp
    return out / weight * 1.8


def blur(arr: np.ndarray, sigma: float) -> np.ndarray:
    radius = max(1, int(sigma * 3))
    x = np.arange(-radius, radius + 1)
    kernel = np.exp(-0.5 * (x / sigma) ** 2)
    kernel /= kernel.sum()
    out = np.apply_along_axis(lambda m: np.convolve(m, kernel, mode="same"), 0, arr)
    out = np.apply_along_axis(lambda m: np.convolve(m, kernel, mode="same"), 1, out)
    return out


def smoothstep(x: np.ndarray) -> np.ndarray:
    x = np.clip(x, 0.0, 1.0)
    return x * x * (3 - 2 * x)


def coordinates():
    yy, xx = np.mgrid[0:SIZE, 0:SIZE]
    dx = (xx - CENTER) / RADIUS
    dy = (yy - CENTER) / RADIUS
    r = np.sqrt(dx * dx + dy * dy)
    theta = np.arctan2(dy, dx)
    return r, theta


def save_rgba(name: str, rgb: np.ndarray, alpha: np.ndarray):
    rgba = np.zeros((SIZE, SIZE, 4), dtype=np.uint8)
    rgba[..., :3] = np.clip(rgb * 255, 0, 255).astype(np.uint8)
    rgba[..., 3] = np.clip(alpha * 255, 0, 255).astype(np.uint8)
    ASSETS.mkdir(parents=True, exist_ok=True)
    Image.fromarray(rgba, mode="RGBA").save(ASSETS / name, optimize=True)


def arc_streaks(r: np.ndarray, theta: np.ndarray, seed: int, count: int = 40) -> np.ndarray:
    """沿圆周方向的干刷毛丝：径向变化快、角向变化慢，避免出现放射状辐条。"""
    rng = np.random.default_rng(seed)
    out = np.zeros_like(r)
    weight = 0.0
    for _ in range(count):
        radial_freq = rng.uniform(26, 110)
        angular_freq = rng.uniform(0, 5)
        phase = rng.uniform(0, 2 * np.pi)
        amp = 1.0 / (1.0 + rng.uniform(0, 1.4))
        out += amp * np.cos(radial_freq * r + angular_freq * theta + phase)
        weight += amp
    return out / weight * 1.8


def make_light():
    r, theta = coordinates()
    wobble = angular_wobble(theta, 101)
    coarse = blur(np.random.default_rng(202).normal(0, 1, (SIZE, SIZE)), 2.8)
    fine = blur(np.random.default_rng(303).normal(0, 1, (SIZE, SIZE)), 0.55)
    bristle_a = bristle(theta, r, 404, count=20)
    arc = arc_streaks(r, theta, 505)
    edge_streak = bristle(theta, r, 606, count=24)

    # 手绘的同心干刷弧带：径向偏移带手抖，弧带本身保持清晰
    rr = r + 0.026 * wobble + 0.015 * coarse
    bands = np.zeros_like(r)
    for r0, width, amp in [
        (0.86, 0.08, 1.15),
        (0.67, 0.07, -0.95),
        (0.49, 0.065, 1.0),
        (0.32, 0.06, -0.75),
        (0.15, 0.085, 0.65),
    ]:
        bands += amp * np.exp(-((rr - r0) / width) ** 2)
    bands *= 0.86 + 0.2 * wobble
    t = np.clip(0.5 + 0.46 * bands, 0, 1)

    deep = np.array([0.79, 0.25, 0.13])
    mid = np.array([0.915, 0.39, 0.24])
    light = np.array([0.975, 0.57, 0.37])
    col = deep[None, None, :] * (1 - t[..., None]) + light[None, None, :] * t[..., None]
    col = 0.22 * mid + 0.78 * col

    grain = 0.045 * fine + 0.095 * arc + 0.018 * bristle_a + 0.022 * coarse
    col = col * (1.0 + grain[..., None])

    # 粗糙的干刷外缘：低频手抖 + 毛边 + 细碎飞白
    edge_n = 0.028 * wobble + 0.016 * coarse + 0.02 * edge_streak + 0.008 * arc
    edge = smoothstep((1.0 - r + edge_n) / 0.038)
    dryness = np.clip(0.95 + 0.05 * arc + 0.04 * fine, 0.78, 1.0)
    alpha = edge * dryness
    # 极淡的干刷透纸感
    gaps = smoothstep((arc - 0.85) / 0.35) * 0.07
    alpha *= 1.0 - gaps

    # 球外的零星颜料点
    speck_rng = np.random.default_rng(707)
    speck = speck_rng.random((SIZE, SIZE))
    halo = np.clip(1.0 - (r - 0.99) / 0.055, 0, 1)
    dust = np.where((r > 0.985) & (speck > 0.978), (0.15 + 0.3 * speck_rng.random((SIZE, SIZE))) * halo, 0.0)
    alpha = np.maximum(alpha, dust)
    alpha[r > 1.06] = 0

    save_rgba("ink-sun-light.png", col, alpha)


def make_dark():
    r, theta = coordinates()
    wobble = angular_wobble(theta, 909)
    fine = blur(np.random.default_rng(808).normal(0, 1, (SIZE, SIZE)), 0.6)
    coarse = blur(np.random.default_rng(818).normal(0, 1, (SIZE, SIZE)), 3.0)

    edge_n = 0.004 * wobble + 0.002 * coarse
    alpha = smoothstep((0.992 - r + edge_n) / 0.012)

    # 近黑平涂，只带极轻的暗部纹理，不加高光和描边
    base = np.array([0.028, 0.024, 0.02])
    texture = 0.004 * fine + 0.003 * coarse
    col = base[None, None, :] * (1.0 + texture[..., None])

    save_rgba("ink-sun-dark.png", col, alpha)


if __name__ == "__main__":
    make_light()
    make_dark()
    print(f"generated ink-sun assets in {ASSETS}")