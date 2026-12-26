"""3D 建模语义蓝图与参数容错层（Blender / Web3D 两端共用）。

目标：把三维坐标推算、面部椭球贴合、解剖比例、朝向约定（Z 向上、正脸/车头朝 -Y、尾巴在 +Y、X 左右对称）、
材质色卡等全部收进工具代码；模型只给语义参数（动物种类、毛色、腿长、车顶高度、车漆色等），
即可稳定产出高颜值模型，避免小模型手写上千个绝对坐标环导致方向颠倒、部件悬空或参数截断。
"""
from __future__ import annotations

import math
from typing import Any

# 常用中英文色卡（sRGB 0~1 浮点，与材质 make_mat / colOf 的 SRGB 解析一致）
COLOR_PALETTE: dict[str, list[float]] = {
    "orange": [0.84, 0.44, 0.16], "橘": [0.84, 0.44, 0.16], "橘色": [0.84, 0.44, 0.16], "橘棕": [0.80, 0.40, 0.15],
    "orange_brown": [0.80, 0.40, 0.15], "棕色": [0.42, 0.26, 0.16], "棕": [0.42, 0.26, 0.16], "brown": [0.42, 0.26, 0.16],
    "cream": [0.97, 0.92, 0.82], "奶白": [0.97, 0.92, 0.82], "米白": [0.97, 0.92, 0.82], "白": [0.97, 0.96, 0.94],
    "白色": [0.97, 0.96, 0.94], "white": [0.97, 0.96, 0.94],
    "black": [0.045, 0.045, 0.05], "黑": [0.045, 0.045, 0.05], "黑色": [0.045, 0.045, 0.05],
    "gray": [0.55, 0.56, 0.58], "灰": [0.55, 0.56, 0.58], "灰色": [0.55, 0.56, 0.58],
    "pink": [0.95, 0.62, 0.66], "粉": [0.95, 0.62, 0.66], "粉色": [0.95, 0.62, 0.66],
    "red": [0.78, 0.04, 0.05], "红": [0.78, 0.04, 0.05], "红色": [0.78, 0.04, 0.05], "法拉利红": [0.78, 0.04, 0.05],
    "blue": [0.08, 0.24, 0.78], "蓝": [0.08, 0.24, 0.78], "蓝色": [0.08, 0.24, 0.78],
    "yellow": [0.95, 0.78, 0.06], "黄": [0.95, 0.78, 0.06], "黄色": [0.95, 0.78, 0.06],
    "green": [0.12, 0.56, 0.24], "绿": [0.12, 0.56, 0.24], "绿色": [0.12, 0.56, 0.24],
    "silver": [0.76, 0.78, 0.82], "银": [0.76, 0.78, 0.82], "银色": [0.76, 0.78, 0.82],
    "gold": [0.88, 0.68, 0.22], "金": [0.88, 0.68, 0.22], "金色": [0.88, 0.68, 0.22],
    "purple": [0.45, 0.18, 0.68], "紫": [0.45, 0.18, 0.68], "紫色": [0.45, 0.18, 0.68],
}


def color_val(c: Any, default: list[float]) -> list[float]:
    if isinstance(c, (list, tuple)) and len(c) >= 3:
        try:
            return [max(0.0, min(1.0, float(c[0]))), max(0.0, min(1.0, float(c[1]))), max(0.0, min(1.0, float(c[2])))]
        except Exception:
            return list(default)
    if isinstance(c, str):
        s = c.strip().lower()
        if s.startswith("#") and len(s) in (4, 7):
            try:
                h = s[1:]
                if len(h) == 3:
                    h = "".join(ch * 2 for ch in h)
                return [int(h[0:2], 16) / 255.0, int(h[2:4], 16) / 255.0, int(h[4:6], 16) / 255.0]
            except Exception:
                pass
        if s in COLOR_PALETTE:
            return list(COLOR_PALETTE[s])
        for k, v in COLOR_PALETTE.items():
            if len(k) >= 2 and k in c:
                return list(v)
    return list(default)


def _pick(d: dict, keys: tuple[str, ...], default: Any = None) -> Any:
    for k in keys:
        if k in d and d[k] is not None and d[k] != "":
            return d[k]
    return default


def normalize_parts(parts: Any) -> list[dict[str, Any]]:
    """把模型常见的字段别名与 4 元环等宽容归一成标准 parts，减少因字段名偏差导致的整轮重试。"""
    if not isinstance(parts, list):
        return []
    out: list[dict[str, Any]] = []
    key_aliases = {
        "rings": ("rings", "sections", "profiles", "loops", "cross_sections"),
        "mat": ("mat", "material_name"),
        "location": ("location", "pos", "position", "center", "center_pos"),
        "scale": ("scale", "radii", "half_size"),
        "points": ("points", "outline", "path", "curve", "profile"),
        "radius": ("radius", "r"),
        "tip_radius": ("tip_radius", "end_radius"),
        "depth": ("depth", "thickness", "height"),
        "bevel": ("bevel", "bevel_size", "fillet"),
        "width": ("width", "w"),
        "mirror": ("mirror", "symmetry"),
    }
    for raw in parts:
        if not isinstance(raw, dict):
            continue
        p = dict(raw)
        # 兼容部分模型把部件类型放在 kind 字段
        if p.get("type") is None and isinstance(p.get("kind"), str):
            p["type"] = p["kind"]
        # 兼容 rot_x / rot_y / rot_z（弧度或小角度）组装为 rotation_deg
        if p.get("rotation_deg") is None and any(k in p for k in ("rot_x", "rot_y", "rot_z")):
            import math as _m
            vals = []
            for rk in ("rot_x", "rot_y", "rot_z"):
                rv = p.get(rk)
                if rv is None:
                    vals.append(0.0)
                else:
                    f = float(rv)
                    # 绝对值 <= 3.2 且带小数且非典型角度时视为弧度（如 1.57）
                    deg = _m.degrees(f) if (abs(f) <= 3.2 and abs(f - round(f)) > 1e-3) else f
                    vals.append(round(deg, 2))
            p["rotation_deg"] = vals
        for std_k, aliases in key_aliases.items():
            if p.get(std_k) is None:
                for ak in aliases[1:]:
                    if raw.get(ak) is not None:
                        p[std_k] = raw.get(ak)
                        break
        # material 键特殊处理：字符串视为材质名，字典视为内联材质定义
        mval = raw.get("material")
        if isinstance(mval, str) and not p.get("mat"):
            p["mat"] = mval
        elif isinstance(mval, dict) and not p.get("material_spec"):
            p["material_spec"] = mval
        # type 容错
        t = str(p.get("type") or "ellipsoid").lower().strip()
        t_map = {"ball": "ellipsoid", "sphere": "ellipsoid", "ellips": "ellipsoid", "capsule": "ellipsoid",
                 "curve": "tube", "pipe": "tube", "cylinder": "ellipsoid", "tire": "wheel", "tyre": "wheel"}
        t = t_map.get(t, t)
        p["type"] = t
        # loft rings 标准化为 [x,y,z,rx,ry]
        if t == "loft" and isinstance(p.get("rings"), list):
            nr = []
            for r in p["rings"]:
                if isinstance(r, (list, tuple)):
                    if len(r) >= 5:
                        nr.append([float(r[0]), float(r[1]), float(r[2]), abs(float(r[3])), abs(float(r[4]))])
                    elif len(r) == 4:
                        nr.append([float(r[0]), float(r[1]), float(r[2]), abs(float(r[3])), abs(float(r[3]))])
                elif isinstance(r, dict):
                    pos = r.get("pos") or r.get("center") or [0, r.get("y", 0), r.get("z", 0)]
                    rx = abs(float(r.get("rx") or r.get("w") or r.get("r") or 0.1))
                    ry = abs(float(r.get("ry") or r.get("h") or r.get("r") or rx))
                    nr.append([float(pos[0]), float(pos[1]), float(pos[2]), rx, ry])
            p["rings"] = nr
        # ellipsoid scale 若为 1 个数则变 3 元
        if t == "ellipsoid" and p.get("scale") is not None and not isinstance(p["scale"], (list, tuple)):
            s = abs(float(p["scale"]))
            p["scale"] = [s, s, s]
        # location / mirror 清理
        if p.get("mirror") is True:
            p["mirror"] = "x"
        out.append(p)
    return out


def normalize_materials(materials: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(materials, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for k, spec in materials.items():
        if isinstance(spec, dict):
            s = dict(spec)
            if "color" in s:
                s["color"] = color_val(s["color"], [0.7, 0.7, 0.72])
            out[str(k)] = s
        elif isinstance(spec, str):
            out[str(k)] = {"kind": "matte", "color": color_val(spec, [0.7, 0.7, 0.72])}
    return out


# ---------------------------------------------------------------------------
# 蓝图 1：四足动物 / 萌宠（quadruped）
# ---------------------------------------------------------------------------
def build_quadruped(bp: dict[str, Any]) -> tuple[list[dict], dict[str, dict], str]:
    animal = str(bp.get("animal") or bp.get("kind_hint") or bp.get("species") or "柴犬").lower()
    # 预设特征（按品种默认解剖比例，均可被显式参数覆盖）
    if any(k in animal for k in ("猫", "cat", "橘猫", "英短", "布偶")):
        preset = {"fur": [0.88, 0.56, 0.24] if "橘" in animal or "orange" in animal else [0.68, 0.68, 0.72],
                  "belly": [0.98, 0.96, 0.92], "ear": "triangle", "tail": "up",
                  "body_len": 1.10, "body_r": 0.34, "head_r": 0.42, "leg_h": 0.36, "leg_r": 0.095,
                  "snout_len": 0.11, "snout_r": 0.14, "brows": False}
    elif any(k in animal for k in ("兔", "rabbit", "bunny")):
        preset = {"fur": [0.93, 0.90, 0.88], "belly": [0.99, 0.98, 0.97], "ear": "long", "tail": "stub",
                  "body_len": 1.05, "body_r": 0.35, "head_r": 0.40, "leg_h": 0.30, "leg_r": 0.10,
                  "snout_len": 0.10, "snout_r": 0.13, "brows": False}
    elif any(k in animal for k in ("熊", "bear", "仓鼠", "hamster", "鼠")):
        preset = {"fur": [0.48, 0.30, 0.18] if "仓" not in animal else [0.82, 0.62, 0.38],
                  "belly": [0.93, 0.84, 0.68], "ear": "round", "tail": "stub",
                  "body_len": 1.12, "body_r": 0.43, "head_r": 0.43, "leg_h": 0.34, "leg_r": 0.13,
                  "snout_len": 0.15, "snout_r": 0.17, "brows": False}
    elif any(k in animal for k in ("狐", "fox")):
        preset = {"fur": [0.86, 0.38, 0.12], "belly": [0.98, 0.94, 0.86], "ear": "triangle", "tail": "bushy",
                  "body_len": 1.22, "body_r": 0.33, "head_r": 0.41, "leg_h": 0.46, "leg_r": 0.085,
                  "snout_len": 0.28, "snout_r": 0.14, "brows": False}
    else:
        # 默认柴犬 / 柴犬小狗（shiba / dog / 柴犬）
        preset = {"fur": [0.83, 0.43, 0.16], "belly": [0.97, 0.93, 0.84], "ear": "triangle", "tail": "curl",
                  "body_len": 1.22, "body_r": 0.385, "head_r": 0.40, "leg_h": 0.40, "leg_r": 0.115,
                  "snout_len": 0.18, "snout_r": 0.142, "brows": True}

    def num(key: str, fallback: float) -> float:
        try:
            return float(bp.get(key, fallback))
        except Exception:
            return fallback

    fur_c = color_val(bp.get("fur_color"), preset["fur"])
    belly_c = color_val(bp.get("belly_color"), preset["belly"])
    L = max(0.6, num("body_length", preset["body_len"]))
    R = max(0.2, num("body_radius", preset["body_r"]))
    hr = max(0.2, num("head_radius", preset["head_r"]))
    lh = max(0.12, num("leg_height", preset["leg_h"]))
    lr = max(0.05, num("leg_radius", preset["leg_r"]))
    sl = max(0.05, num("snout_length", preset["snout_len"]))
    sr = max(0.06, num("snout_radius", preset["snout_r"]))
    ear_type = str(bp.get("ear_type") or preset["ear"]).lower()
    ear_scale = num("ear_size", 1.28 if preset["ear"] == "triangle" and ear_type == "triangle" else 1.0)
    tail_style = str(bp.get("tail_style") or preset["tail"]).lower()
    eye_scale = num("eye_size", 1.0)
    brows = bool(bp.get("brows", preset["brows"]))

    materials = {
        "fur_main": {"kind": "fur", "color": fur_c},
        "fur_cream": {"kind": "fur", "color": belly_c},
        "ear_pink": {"kind": "matte", "color": [0.94, 0.56, 0.62], "roughness": 0.6},
        "nose_black": {"kind": "eye", "color": [0.03, 0.025, 0.025]},
        "eye_gloss": {"kind": "eye", "color": [0.05, 0.028, 0.02]},
        "spark_white": {"kind": "emissive", "color": [1.0, 1.0, 0.98], "emission": 1.1},
    }

    parts: list[dict] = []
    # 躯干中心高 & 纵向范围（正脸/胸朝 -Y，尾巴在 +Y）
    bz = lh + R * 0.80
    parts.append({
        "type": "loft", "name": "Body", "mat": "fur_main",
        "rings": [
            [0, L * 0.50, bz + 0.02, R * 0.42, R * 0.42],
            [0, L * 0.38, bz, R * 0.94, R * 0.97],
            [0, L * 0.10, bz, R * 1.00, R * 0.97],
            [0, -L * 0.22, bz + 0.02, R * 1.03, R * 1.02],
            [0, -L * 0.46, bz + hr * 0.24, R * 0.80, R * 0.80],
        ],
        "belly": {"color": belly_c, "axis": "z", "min": bz - R * 0.92, "max": bz + R * 0.10},
    })

    # 头部：沿前后 Y 轴放样成饱满椭球头（XZ 截面为脸形），前胸颈环嵌入后脑下侧自然过渡
    yh = -L * 0.46 - hr * 0.62
    zh = bz + hr * 0.78 + R * 0.36
    Rx, Ry, Rz = hr * 1.03, hr * 0.90, hr * 0.98
    parts.append({
        "type": "loft", "name": "Head", "mat": "fur_main",
        "rings": [
            [0, yh + Ry * 0.94, zh + hr * 0.03, Rx * 0.38, Rz * 0.38],
            [0, yh + Ry * 0.64, zh + hr * 0.04, Rx * 0.86, Rz * 0.86],
            [0, yh + Ry * 0.12, zh + hr * 0.02, Rx * 1.02, Rz * 1.02],
            [0, yh - Ry * 0.38, zh - hr * 0.02, Rx * 0.98, Rz * 0.95],
            [0, yh - Ry * 0.80, zh - hr * 0.06, Rx * 0.62, Rz * 0.58],
        ],
        "belly": {"color": belly_c, "axis": "z", "min": zh - Rz * 0.98, "max": zh - Rz * 0.20},
    })

    # 吻部与鼻头：精确贴合前脸下部表面（部分嵌入，不外飘）
    snout_cy = yh - Ry * 0.90 - sl * 0.22
    snout_cz = zh - hr * 0.24
    parts.append({
        "type": "ellipsoid", "name": "Snout", "mat": "fur_cream",
        "location": [0, snout_cy, snout_cz], "scale": [sr, sl * 0.88, sr * 0.80],
    })
    parts.append({
        "type": "ellipsoid", "name": "Nose", "mat": "nose_black",
        "location": [0, snout_cy - sl * 0.78, snout_cz + sr * 0.14],
        "scale": [sr * 0.36, sr * 0.28, sr * 0.28],
    })

    # 眼睛：按前脸椭球面参数方程定位（x 左右、y 贴合表面略内嵌、z 在脸部中上方），mirror 自动出右半边
    alpha = 0.50  # 水平偏角（弧度）
    beta = 0.14   # 竖直偏角（略高于中线，萌态）
    ex = -Rx * math.sin(alpha) * math.cos(beta) * 0.97
    ey = yh - Ry * math.cos(alpha) * math.cos(beta) * 0.98
    ez = zh + Rz * math.sin(beta) + hr * 0.03
    parts.append({
        "type": "ellipsoid", "name": "Eye", "mat": "eye_gloss",
        "location": [ex, ey, ez], "scale": [hr * 0.155 * eye_scale, hr * 0.095, hr * 0.17 * eye_scale],
        "rotation_deg": [0, -8, -22], "mirror": "x",
    })
    parts.append({
        "type": "ellipsoid", "name": "EyeSpark", "mat": "spark_white",
        "location": [ex * 1.01, ey - hr * 0.082, ez + hr * 0.055],
        "scale": [hr * 0.042 * eye_scale, hr * 0.028, hr * 0.042 * eye_scale], "mirror": "x",
    })
    if brows:
        parts.append({
            "type": "ellipsoid", "name": "Brow", "mat": "fur_cream",
            "location": [ex * 1.08, ey - hr * 0.03, ez + hr * 0.23],
            "scale": [hr * 0.10, hr * 0.05, hr * 0.048], "rotation_deg": [0, -10, 0], "mirror": "x",
        })

    # 耳朵：耳根嵌入头顶，内耳贴耳片正面（-Y 方向），外倾角度自然
    if ear_type == "round":
        ear_z = zh + Rz * 0.72
        ear_x = -Rx * 0.62
        ear_y = yh + hr * 0.05
        es = hr * 0.34 * ear_scale
        parts.append({"type": "ellipsoid", "name": "EarOuter", "mat": "fur_main",
                      "location": [ear_x, ear_y, ear_z], "scale": [es, es * 0.55, es], "mirror": "x"})
        parts.append({"type": "ellipsoid", "name": "EarInner", "mat": "ear_pink",
                      "location": [ear_x, ear_y - es * 0.48, ear_z], "scale": [es * 0.62, es * 0.2, es * 0.62], "mirror": "x"})
    elif ear_type == "long":
        ear_z = zh + Rz * 1.10
        ear_x = -Rx * 0.48
        ear_y = yh + hr * 0.08
        ew = hr * 0.22 * ear_scale
        eh = hr * 0.62 * ear_scale
        parts.append({"type": "ellipsoid", "name": "EarOuter", "mat": "fur_main",
                      "location": [ear_x, ear_y, ear_z], "scale": [ew, ew * 0.65, eh], "rotation_deg": [0, -14, 0], "mirror": "x"})
        parts.append({"type": "ellipsoid", "name": "EarInner", "mat": "ear_pink",
                      "location": [ear_x * 1.03, ear_y - ew * 0.56, ear_z], "scale": [ew * 0.58, ew * 0.2, eh * 0.72], "rotation_deg": [0, -14, 0], "mirror": "x"})
    else:
        # triangle 三角立耳（柴犬/狐狸/猫）
        ear_x = -Rx * 0.56
        ear_y = yh + hr * 0.15
        ear_z = zh + Rz * 0.90
        ew = hr * 0.31 * ear_scale
        eh = hr * 0.26 * ear_scale
        depth = hr * 0.28 * ear_scale
        # rx=+10° 耳尖微向正前方(-Y)倾，ry=-14° 向左外侧微展，镜像自动生成对称右耳
        rot = [10, -14, 0]
        parts.append({
            "type": "extrude", "name": "EarOuter", "mat": "fur_main",
            "location": [ear_x, ear_y, ear_z], "rotation_deg": rot, "mirror": "x",
            "points": [[-ew, -eh * 0.85], [ew, -eh * 0.85], [0, eh * 1.45]],
            "depth": depth, "bevel": hr * 0.10 * ear_scale, "subsurf": 2, "axis": "y",
        })
        parts.append({
            "type": "extrude", "name": "EarInner", "mat": "ear_pink",
            "location": [ear_x, ear_y - depth * 0.48 - hr * 0.018, ear_z + hr * 0.022], "rotation_deg": rot, "mirror": "x",
            "points": [[-ew * 0.47, -eh * 0.40], [ew * 0.47, -eh * 0.40], [0, eh * 0.78]],
            "depth": hr * 0.04, "bevel": hr * 0.018, "subsurf": 1, "axis": "y",
        })

    # 四肢：脚底落在 z≈0.03，腿根深入躯干 40% 无缝融合，带奶白袜口渐变
    for tag, fx, fy in (("LegF", R * 0.58, -L * 0.32), ("LegB", R * 0.60, L * 0.33)):
        leg_top = bz - R * 0.22 + R * 0.35
        rings = [
            [-fx, fy, 0.04, lr * 0.92, lr * 0.95],
            [-fx, fy, max(0.08, lh * 0.42), lr * 1.0, lr * 1.0],
            [-fx, fy, leg_top, lr * 1.32, lr * 1.32],
        ]
        parts.append({
            "type": "loft", "name": tag, "mat": "fur_main", "rings": rings, "mirror": "x",
            "belly": {"color": belly_c, "axis": "z", "min": 0.04, "max": lh * 0.48},
        })

    # 尾巴：根部固定在正后方 +Y 臀上，方向绝不反转
    ty0 = L * 0.46
    tz0 = bz + R * 0.52
    if tail_style == "curl":
        # 柴犬卷尾：向上翘再卷成贴合臀背的圆环（圆心、半径由三角函数精确生成）
        cr = hr * 0.40
        cy = ty0 - cr * 0.95
        cz = tz0 + cr * 0.85
        tpts = []
        for i in range(9):
            t = i / 8.0
            ang = -0.75 + t * 4.35  # 从后下方向上再向前内卷一圈
            yy = cy + math.cos(ang) * cr
            zz = cz + math.sin(ang) * cr
            tpts.append([0, round(yy, 4), round(zz, 4)])
        parts.append({"type": "tube", "name": "Tail", "mat": "fur_main",
                      "points": tpts, "radius": hr * 0.17, "tip_radius": hr * 0.11})
    elif tail_style == "bushy":
        tpts = [[0, ty0 - 0.03, tz0], [0, ty0 + 0.26, tz0 + 0.18], [0, ty0 + 0.48, tz0 + 0.48], [0, ty0 + 0.42, tz0 + 0.78], [0, ty0 + 0.25, tz0 + 0.88]]
        parts.append({"type": "tube", "name": "Tail", "mat": "fur_main",
                      "points": tpts, "radius": hr * 0.25, "tip_radius": hr * 0.07})
    elif tail_style == "up":
        tpts = [[0, ty0 - 0.02, tz0 - 0.08], [0, ty0 + 0.22, tz0 + 0.08], [0, ty0 + 0.32, tz0 + 0.42], [0, ty0 + 0.22, tz0 + 0.68], [0, ty0 + 0.08, tz0 + 0.72]]
        parts.append({"type": "tube", "name": "Tail", "mat": "fur_main",
                      "points": tpts, "radius": hr * 0.12, "tip_radius": hr * 0.07})
    elif tail_style != "none":
        parts.append({"type": "ellipsoid", "name": "TailStub", "mat": "fur_cream",
                      "location": [0, ty0 + 0.02, tz0 - 0.05], "scale": [hr * 0.18, hr * 0.18, hr * 0.18]})

    return parts, materials, "character"


# ---------------------------------------------------------------------------
# 蓝图 2：车辆（car）
# ---------------------------------------------------------------------------
def build_car(bp: dict[str, Any]) -> tuple[list[dict], dict[str, dict], str]:
    kind = str(bp.get("car_kind") or bp.get("style") or "supercar").lower()
    is_super = kind in ("supercar", "超跑", "hypercar")
    is_suv = kind in ("suv", "越野")
    def num(key: str, fallback: float) -> float:
        try:
            return float(bp.get(key, fallback))
        except Exception:
            return fallback

    L = num("length", 4.46 if is_super else (4.5 if not is_suv else 4.7))
    W = num("width", 2.02 if is_super else (1.92 if not is_suv else 1.96))
    hw = W * 0.5  # 半宽
    paint_c = color_val(bp.get("body_color") or bp.get("color"), [0.78, 0.04, 0.05])
    R = num("wheel_radius", 0.40 if is_super else (0.38 if not is_suv else 0.41))
    roof_h = num("roof_height", (0.88 if is_super else (1.22 if not is_suv else 1.56)))
    spoiler = bp.get("spoiler", True if is_super else False)
    wheel_w = num("wheel_width", 0.33 if is_super else 0.27)

    materials = {
        "body_paint": {"kind": "car_paint", "color": paint_c},
        "glass_dark": {"kind": "glass", "color": [0.10, 0.13, 0.19], "opacity": 0.80},
        "tire_rubber": {"kind": "rubber", "color": [0.045, 0.045, 0.05]},
        "rim_metal": {"kind": "metal", "color": [0.82, 0.84, 0.88]},
        "rim_dark": {"kind": "metal", "color": [0.20, 0.21, 0.24]},
        "trim_carbon": {"kind": "matte", "color": [0.09, 0.09, 0.11], "roughness": 0.42},
        "headlight_led": {"kind": "emissive", "color": [0.92, 0.97, 1.0], "emission": 1.6},
        "taillight_red": {"kind": "emissive", "color": [1.0, 0.04, 0.04], "emission": 1.5},
        "exhaust_chrome": {"kind": "metal", "color": [0.86, 0.87, 0.90]},
    }

    # 车身腰线高度与半高（cz - ry 为侧裙离地间隙；下沿约 0.16~0.20m，让车轮下半清晰外露）
    sill_z = 0.24 if is_super else (0.25 if not is_suv else 0.26)
    belt_z = sill_z + (0.27 if is_super else (0.34 if not is_suv else 0.40))  # 腰线截面中心高
    side_rz = 0.33 if is_super else (0.35 if not is_suv else 0.42)
    hood_z = belt_z + (0.06 if is_super else 0.10)

    # 沿 Y（车尾 +L/2 到车头 -L/2）的流线车身截面；轮拱位置加宽包裹车轮
    y_f = -L * 0.305   # 前轴 y
    y_r = L * 0.31     # 后轴 y
    # 轮毂外侧面与翼子板最外沿基本齐平（略微内缩 2cm），消除「贴在外面的黑积木」感
    wx = hw - wheel_w * 0.35  # 轮心略偏内：轮胎约 65% 宽度在车身侧面内，上半圈被宽体翼子板同色包裹
    parts = [{
        "type": "loft", "name": "CarBody", "mat": "body_paint", "roundness": 0.24, "segments": 40,
        "rings": [
            [0, L * 0.50, belt_z - 0.02, hw * 0.72, side_rz * 0.58],
            [0, L * 0.44, belt_z + 0.00, hw * 0.95, side_rz * 0.92],
            [0, y_r, belt_z + 0.02, hw * 1.09, side_rz * 1.06],            # 后宽体翼子板（同色包裹轮顶）
            [0, L * 0.17, belt_z - 0.05, hw * 0.89, side_rz * 0.80],        # 后侧内收腰（侧进气道）
            [0, 0.0, belt_z - 0.06, hw * 0.88, side_rz * 0.78],             # 中段内收低裙
            [0, -L * 0.17, belt_z - 0.05, hw * 0.90, side_rz * 0.82],       # 前侧内收
            [0, y_f, belt_z + 0.02, hw * 1.07, side_rz * 1.02],             # 前宽体翼子板（同色包裹轮顶）
            [0, -L * 0.38, belt_z - 0.05, hw * 0.92, side_rz * 0.84],
            [0, -L * 0.46, belt_z - 0.11, hw * 0.82, side_rz * 0.62],       # 低趴前鼻锥
            [0, -L * 0.505, belt_z - 0.14, hw * 0.62, side_rz * 0.42],
        ],
    }]

    # 溜背座舱玻璃 loft：从引擎盖后沿上升、过车顶、溜背滑向尾箱，下半截自然埋入车身内部
    cabin_top = roof_h
    cabin_base = belt_z + side_rz * 0.78
    parts.append({
        "type": "loft", "name": "CabinGlass", "mat": "glass_dark", "roundness": 0.72,
        "rings": [
            [0, L * 0.34, cabin_base - 0.06, hw * 0.52, side_rz * 0.22],
            [0, L * 0.20, cabin_top - 0.12, hw * 0.62, side_rz * 0.34],
            [0, L * 0.05, cabin_top - 0.04, hw * 0.64, side_rz * 0.38],
            [0, -L * 0.06, cabin_top - 0.05, hw * 0.64, side_rz * 0.36],
            [0, -L * 0.16, cabin_base + 0.05, hw * 0.60, side_rz * 0.30],
            [0, -L * 0.25, cabin_base - 0.12, hw * 0.56, side_rz * 0.20],
        ],
    })

    # 四个车轮（轮心 z = R 严格触地，左前左后 mirror 出右侧）
    parts.append({"type": "wheel", "location": [-wx, y_f, R], "radius": R, "width": wheel_w,
                  "axis": "x", "tire_mat": "tire_rubber", "rim_mat": "rim_metal", "spokes": 5, "mirror": "x"})
    parts.append({"type": "wheel", "location": [-wx, y_r, R * 1.03], "radius": R * 1.03, "width": wheel_w * 1.12,
                  "axis": "x", "tire_mat": "tire_rubber", "rim_mat": "rim_metal", "spokes": 5, "mirror": "x"})

    # 前大灯：贴在车头鼻锥斜坡表面（不埋进车漆），细长 LED
    parts.append({"type": "ellipsoid", "location": [-hw * 0.58, -L * 0.444, belt_z + side_rz * 0.34],
                  "scale": [hw * 0.19, 0.095, side_rz * 0.25], "rotation_deg": [-22, -10, -12],
                  "mat": "trim_carbon", "mirror": "x"})
    parts.append({"type": "ellipsoid", "location": [-hw * 0.58, -L * 0.452, belt_z + side_rz * 0.35],
                  "scale": [hw * 0.165, 0.08, side_rz * 0.15], "rotation_deg": [-22, -10, -14],
                  "mat": "headlight_led", "mirror": "x"})
    # 前下扰流唇：圆润扁椭球贴合鼻锥下唇（无方盒悬空边）
    parts.append({"type": "ellipsoid", "location": [0, -L * 0.484, belt_z - side_rz * 0.56],
                  "scale": [hw * 0.68, 0.095, 0.025], "mat": "trim_carbon"})

    # 尾灯横条 + 后扩散器 + 双出排气
    parts.append({"type": "ellipsoid", "location": [-hw * 0.55, L * 0.475, belt_z + side_rz * 0.52],
                  "scale": [hw * 0.28, 0.055, side_rz * 0.12], "mat": "taillight_red", "mirror": "x"})
    parts.append({"type": "ellipsoid", "location": [0, L * 0.478, belt_z - side_rz * 0.42],
                  "scale": [hw * 0.64, 0.08, 0.03], "mat": "trim_carbon"})
    for dx in (0.30, 0.44) if is_super else (0.36,):
        parts.append({"type": "ellipsoid", "location": [dx * (hw / 0.97), L * 0.505, sill_z + 0.06],
                      "scale": [0.06, 0.05, 0.06], "mat": "exhaust_chrome", "mirror": "x"})

    # 左右后视镜：贴在车窗玻璃与车身腰线的交界夹角上（绝不悬空）
    parts.append({"type": "ellipsoid", "location": [-hw * 0.63, -L * 0.11, cabin_base + 0.01],
                  "scale": [0.085, 0.07, 0.045], "mat": "body_paint", "mirror": "x"})

    # 尾翼：弧形翼面 + 两个嵌入后备箱盖的支柱（不悬空）
    if spoiler:
        wing_z = roof_h - 0.02 if is_super else roof_h - 0.18
        wing_y = L * 0.45
        parts.append({
            "type": "loft", "name": "SpoilerWing", "mat": "trim_carbon", "roundness": 0.6,
            "rings": [
                [-hw * 0.86, wing_y, wing_z, 0.03, 0.018],
                [-hw * 0.45, wing_y - 0.02, wing_z + 0.02, 0.13, 0.025],
                [0, wing_y - 0.03, wing_z + 0.028, 0.14, 0.026],
                [hw * 0.45, wing_y - 0.02, wing_z + 0.02, 0.13, 0.025],
                [hw * 0.86, wing_y, wing_z, 0.03, 0.018],
            ],
        })
        for sx in (-hw * 0.40, hw * 0.40):
            trunk_top = belt_z + side_rz * 0.72
            parts.append({"type": "tube",
                          "points": [[sx, wing_y - 0.02, trunk_top - 0.12], [sx, wing_y + 0.01, wing_z + 0.01]],
                          "radius": 0.028, "mat": "trim_carbon"})

    studio = "product"
    return parts, materials, studio


def build_blueprint(bp: dict[str, Any]) -> dict[str, Any]:
    """根据 blueprint 描述生成精确的 parts + materials（供两端 compose 工具直接合并执行）。"""
    if not isinstance(bp, dict):
        return {"ok": False, "error": "blueprint 必须是 JSON 对象"}
    t = str(bp.get("type") or bp.get("rig") or bp.get("kind") or "").strip().lower()
    if not t:
        # 模型偶尔漏写 type 字段：按内容旋钮自动推断蓝图类型（汽车旋钮 vs 动物旋钮）
        if any(k in bp for k in ("car_kind", "body_color", "spoiler", "roof_height")):
            t = "car"
        elif any(k in bp for k in ("animal", "fur_color", "tail_style", "ear_type", "snout_length")):
            t = "quadruped"
    if t in ("quadruped", "animal", "pet", "dog", "cat", "shiba", "四足", "动物", "萌宠"):
        parts, mats, studio = build_quadruped(bp)
        return {"ok": True, "parts": parts, "materials": mats, "studio": studio}
    if t in ("car", "vehicle", "supercar", "sedan", "suv", "sports", "车", "跑车", "汽车", "超跑"):
        if t in ("supercar", "跑车", "超跑") and "car_kind" not in bp:
            bp = {**bp, "car_kind": "supercar"}
        parts, mats, studio = build_car(bp)
        return {"ok": True, "parts": parts, "materials": mats, "studio": studio}
    return {"ok": False, "error": f"未知 blueprint.type：{t!r}（支持 'quadruped' 四足动物/萌宠 或 'car' 汽车/跑车）"}

def resolve_compose_inputs(parts: Any, materials: Any, studio: str, blueprint: Any) -> dict[str, Any]:
    """合并 blueprint（语义蓝图展开）与额外 parts/materials，并做字段别名与色卡归一。"""
    base_parts: list[dict] = []
    base_mats: dict[str, dict] = {}
    base_studio = str(studio or "auto")
    if blueprint is not None and blueprint != "" and blueprint != {}:
        bp_dict = _parse_if_str(blueprint)
        if not isinstance(bp_dict, dict):
            return {"ok": False, "error": "blueprint 必须是 JSON 对象，例如 {type: 'quadruped', animal: '柴犬'} 或 {type: 'car', car_kind: 'supercar'}"}
        r = build_blueprint(bp_dict)
        if not r.get("ok"):
            return r
        base_parts = r["parts"]
        base_mats = r["materials"]
        if base_studio.lower() in ("", "auto"):
            base_studio = r["studio"]
    extra_parts = normalize_parts(_parse_if_str(parts) if isinstance(_parse_if_str(parts), list) else [])
    parsed_parts = _parse_if_str(parts)
    if blueprint and (parts is None or parts == "" or parts == []):
        extra_parts = []
    final_parts = base_parts + extra_parts
    if not final_parts:
        return {"ok": False, "error": "请提供 blueprint（如 {type:'quadruped', animal:'柴犬'} 或 {type:'car', car_kind:'supercar'}）或至少一个 parts 部件"}
    final_mats = {**base_mats, **normalize_materials(_parse_if_str(materials))}
    return {"ok": True, "parts": final_parts, "materials": final_mats, "studio": base_studio or "auto"}


def _parse_if_str(v: Any) -> Any:
    if isinstance(v, str):
        s = v.strip()
        if not s:
            return None
        import json as _j
        try:
            return _j.loads(s)
        except Exception:
            return v
    return v

def fast_vision_feedback(image_path, question: str, target_desc: str, budget_s: float = 22.0) -> tuple[bool, str]:
    """工具内嵌快速视觉检查：1024 压图 + 320 max_tokens 限制长文 + deadline 硬超时（默认22秒）。
    目的：保证 compose 工具整体耗时远低于 Core 单工具超时（60s），模型与渲染图已落盘不因视觉慢被误判失败。
    """
    import time as _time
    try:
        from yoai.computer_agent import _image_data_uri, _vision_model_call, _vision_settings
    except Exception as exc:  # noqa: BLE001
        return False, f"视觉模块加载失败：{exc}"
    if _vision_settings() is None:
        return False, "未配置可用视觉模型网关"
    from pathlib import Path as _P
    uri = _image_data_uri(str(_P(image_path)), max_side=1024)
    if not uri:
        return False, "图片编码失败"
    q_text = str(question or "").strip()
    prompt = (
        f"看这张3D模型渲染图（目标：{target_desc}），直接按下面3行格式输出结论，不要在回答前打草稿：\n"
        "像不像：<一句话说明像不像目标>\n"
        "最大问题：<一句话指出最影响观感的造型缺陷，如悬空/穿模/比例怪/部件缺失/材质差，没有就写无明显硬伤>\n"
        "修改方向：<一句话说最优先调整的参数旋钮及方向>\n"
        + (f"建模者额外关注点：{q_text}\n" if q_text else "")
    )
    messages = [{"role": "user", "content": [
        {"type": "text", "text": prompt},
        {"type": "image_url", "image_url": {"url": uri}},
    ]}]
    try:
        txt = _vision_model_call(
            messages, deadline_monotonic=_time.monotonic() + float(budget_s),
            max_tokens=500, disable_thinking=True,
        )
        s = str(txt or "").strip()
        if not s:
            return False, "视觉模型返回空内容"
        return True, s
    except Exception as exc:  # noqa: BLE001
        msg = str(exc) or type(exc).__name__
        if "超时" in msg or "timeout" in msg.lower() or "timed out" in msg.lower():
            return False, f"视觉检查超过 {int(budget_s)}s 未返回（模型与图片均已真实生成落盘，可直接用 preview_file 查看渲染图路径）"
        return False, f"{type(exc).__name__}: {msg}"[:200]
