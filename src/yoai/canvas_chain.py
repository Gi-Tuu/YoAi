"""无限画布：一句话 3D 参数生成、视觉自检修正、多步创作链（支持断点续跑）。

铁律：
- 不向 LLM 塞长篇建模手册，只给紧凑的零件 JSON 字段契约与坐标约定；
- 视觉自检失败/不支持识图时优雅回退（verdict=skipped），绝不拖垮建模或创作链；
- 创作链子步骤直接调用 jobs/核心函数（不重复获取引擎并发信号量，避免自锁），共享 cancel_event 与 on_proc；
- 每步完成后立即持久化 chain_state，失败或取消后重试控制器卡即从失败步骤续跑，已完成步骤不重跑。
"""
from __future__ import annotations

import base64
import io
import json
import re
import time
import urllib.error
import urllib.request
import uuid
from typing import Any

from yoai import canvas_jobs
from yoai.canvas_jobs import CanvasTaskCancelled, check_cancel

_SPEC_CONTRACT = """只输出一个 JSON 对象（不要 Markdown 代码围栏），结构：
{"name":"模型名","parts":[部件对象,...]}
每个部件字段（未写的用合理默认）：
- shape（必填）：box | cylinder | sphere | cone | torus | lathe | curve | extrude | text
  * box: size=[sx,sy,sz]
  * cylinder/cone: radius（cone 可用 radius2）, depth
  * sphere: radius
  * torus: major_radius, minor_radius
  * lathe（花瓶/杯子/瓶子/灯罩/轮盘等旋转体）: profile=[[半径r,高度z],...]（从底到口；空心器皿把内壁剖面也按顺序列回到底内），可选 wall_thickness
  * curve（弯管/管线/提手/机械臂关节）: points=[[x,y,z],...], radius=管半径
  * extrude（星形/齿轮/多边形/底座轮廓拉伸）: points_2d=[[x,y],...]（逆时针闭合轮廓，凹多边形也行）, depth=拉伸高度
  * text（立体文字铭牌）: text="文字内容", size=字号, extrude=字厚
- 通用：location=[x,y,z]（Blender 坐标 Z 向上，模型脚底尽量落在 z=0 附近），rotation_deg=[rx,ry,rz]，scale=[sx,sy,sz]，color=[r,g,b]（0~1 浮点），metallic（0~1），roughness（0~1），bevel（倒角半径，小值如 0.03~0.08），emission（发光颜色可选）
- 组合：op="subtract" 配合 target="目标零件name" 可在目标上挖孔/凹槽（先给要挖的目标零件写 name）
- modifiers：例如 [{"type":"mirror","axis":"x"}] 左右对称，或 [{"type":"array","count":6,"offset":[0,0,0]}]（阵列时改用 rotation 或位置排布更清晰）
规模要求：parts 数量控制在 3~18 个，结构清晰、比例协调、造型贴合描述，不要堆砌无关零件。只输出 JSON。"""


def _active_llm(data_dir: str) -> tuple[str, str, str]:
    from yoai.model_config import ModelConfig
    mc = ModelConfig(data_dir)
    norm = mc._normalized()
    pid = str(norm.get("active_id") or "")
    act = mc._find(norm.get("providers") or [], pid) if pid else (norm.get("providers") or [{}])[0]
    base = str((act or {}).get("base_url") or "").strip().rstrip("/")
    model = str((act or {}).get("model") or "").strip()
    key = mc.resolve_key((act or {}).get("id") if act else None, str((act or {}).get("api_key") or ""))
    return base, key, model


def _img_to_jpeg_b64(path: str, max_side: int = 640) -> str:
    from PIL import Image
    with Image.open(path) as im:
        im = im.convert("RGB")
        im.thumbnail((max_side, max_side))
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=82)
        return base64.b64encode(buf.getvalue()).decode("ascii")


def _extract_json_obj(text: str, expect: str = "") -> dict[str, Any]:
    t = (text or "").strip()
    if not t:
        raise ValueError("LLM 返回内容为空")
    if t.startswith("{") and not expect:
        try:
            obj = json.loads(t)
            if isinstance(obj, dict):
                return obj
        except ValueError:
            pass
    # 用 raw_decode 按完整 JSON 边界解析，避免「首个{到最后个}」切片把示例括号或尾注一起切进去
    dec = json.JSONDecoder()
    fenced = [m.group(1) for m in re.finditer(r"```(?:json)?\s*([\s\S]*?)```", t)]
    for chunk in fenced + [t]:
        found: list[dict[str, Any]] = []
        pos = 0
        while pos < len(chunk):
            j = chunk.find("{", pos)
            if j < 0:
                break
            try:
                obj, end_rel = dec.raw_decode(chunk[j:])
            except ValueError:
                pos = j + 1
                continue
            if isinstance(obj, dict) and obj:
                found.append(obj)
                pos = j + max(1, int(end_rel))  # 跳过内部嵌套对象，只收集顶层并列 JSON
            else:
                pos = j + 1
        if found:
            if expect:
                matched = [d for d in found if d.get(expect) is not None and d.get(expect) != [] and d.get(expect) != ""]
                if matched:
                    return matched[-1]
            if not expect:
                return found[-1]
    raise ValueError(f"LLM 输出中未找到含 {expect or '有效'} 字段的 JSON 对象：{t[:120]}")


def llm_json_chat(
    data_dir: str,
    system_prompt: str,
    user_prompt: str,
    image_paths: list[str] | None = None,
    timeout: float = 240.0,
    max_tokens: int = 12000,
    expect: str = "",
) -> dict[str, Any]:
    base, key, model = _active_llm(data_dir)
    if not base or not key or not model:
        raise RuntimeError("当前模型档案缺少接口地址或钥匙，无法调用 LLM 生成建模参数")
    chat_url = base if base.endswith("/chat/completions") else f"{base}/chat/completions"
    if image_paths:
        content: Any = [{"type": "text", "text": user_prompt}]
        for p in image_paths[:2]:
            content.append({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{_img_to_jpeg_b64(p)}"}})
    else:
        content = user_prompt
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": content},
        ],
        # 结构化子任务不需要长思考：低推理档避免推理 token 耗尽输出预算导致正文 JSON 被截断
        "max_tokens": max(int(max_tokens or 0), 12000),
        "temperature": 0.4,
        "reasoning_effort": "low",
    }

    def _do_post(pl: dict[str, Any]) -> dict[str, Any]:
        req = urllib.request.Request(chat_url, data=json.dumps(pl, ensure_ascii=False).encode("utf-8"), method="POST")
        req.add_header("Authorization", f"Bearer {key}")
        req.add_header("Content-Type", "application/json")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    try:
        try:
            data = _do_post(payload)
        except urllib.error.HTTPError as e1:
            # 部分 OpenAI 兼容网关不支持 reasoning_effort 字段（HTTP 400），去掉该可选参数重试一次
            if e1.code != 400:
                raise
            pl2 = dict(payload)
            pl2.pop("reasoning_effort", None)
            data = _do_post(pl2)
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="replace")[:220]
        raise RuntimeError(f"LLM 接口 HTTP {e.code}：{detail}") from None
    choices = data.get("choices") or []
    text = ""
    if choices:
        msg = choices[0].get("message") or {}
        text = str(msg.get("content") or "")
        if not text and msg.get("reasoning_content"):
            text = str(msg.get("reasoning_content") or "")
    return _extract_json_obj(text, expect=expect)


def _validate_spec(obj: dict[str, Any], name_hint: str) -> dict[str, Any]:
    parts = obj.get("parts")
    if not isinstance(parts, list) or not parts:
        raise ValueError("LLM 返回的 spec 缺少非空 parts 数组")
    clean_parts: list[dict[str, Any]] = []
    for p in parts[:40]:
        if isinstance(p, dict) and p.get("shape"):
            clean_parts.append(p)
    if not clean_parts:
        raise ValueError("spec.parts 内没有合法零件")
    return {
        "name": str(obj.get("name") or name_hint or "AI 模型")[:60],
        "parts": clean_parts,
    }


def _fallback_spec(prompt: str) -> dict[str, Any]:
    """LLM 参数生成失败时的零依赖参数化兜底小造型，保证机制链路不断。"""
    return {
        "name": (prompt or "灵感小雕塑")[:24],
        "parts": [
            {"name": "base", "shape": "cylinder", "radius": 1.8, "depth": 0.3, "location": [0, 0, 0.15], "bevel": 0.04, "color": [0.22, 0.26, 0.34], "metallic": 0.4},
            {"name": "column", "shape": "lathe", "location": [0, 0, 0.3],
             "profile": [[0, 0], [0.85, 0], [0.95, 0.3], [0.55, 1.4], [0.75, 2.4], [0.95, 2.8], [0.88, 2.85], [0.65, 2.35], [0.45, 1.4], [0.7, 0.35], [0, 0.3]],
             "color": [0.92, 0.58, 0.24], "roughness": 0.35},
            {"name": "top_ball", "shape": "sphere", "radius": 0.62, "location": [0, 0, 3.35], "color": [0.32, 0.66, 0.92], "metallic": 0.5, "roughness": 0.2},
        ],
    }


def spec_from_text(data_dir: str, prompt: str, timeout: float = 240.0) -> tuple[dict[str, Any], dict[str, Any]]:
    """一句话生成 3D spec；返回 (spec, info)。失败回退兜底 spec 并在 info 记录原因。"""
    try:
        obj = llm_json_chat(data_dir, _SPEC_CONTRACT, f"请为这个三维造型写出参数 JSON：{prompt}", timeout=timeout, expect="parts")
        spec = _validate_spec(obj, prompt[:24])
        return spec, {"source": "llm"}
    except Exception as e:  # noqa: BLE001
        return _fallback_spec(prompt), {"source": "fallback", "reason": str(e)[:200]}


def _clean_shot_title(raw_title: Any, idx: int) -> str:
    t = re.sub(r"^镜头\s*\d+\s*[·:：\-]?\s*", "", str(raw_title or "").strip())
    return t[:16] or f"镜头 {idx + 1}"


def visual_review(data_dir: str, prompt: str, render_paths: list[str], spec: dict[str, Any]) -> dict[str, Any]:
    """把首版渲染图交给当前 LLM 看一眼：pass 或 revise（最多给一版修正 spec）。任何异常返回 skipped。"""
    try:
        imgs = [p for p in render_paths if p][:2]
        if not imgs:
            return {"verdict": "skipped", "reason": "没有可用于自检的渲染图"}
        instruction = (
            f"用户想要的模型是：「{prompt}」。请观察附件中的模型渲染图，判断整体造型是否大体符合描述（大致结构、比例、有无明显畸形/散架/重叠穿模）。"
            "如果整体符合，只输出 {\"verdict\":\"pass\",\"reason\":\"一句话理由\"}。"
            "如果明显跑偏，输出 {\"verdict\":\"revise\",\"reason\":\"一句话问题\",\"spec\":修正后的完整 spec JSON}。"
            "修正时沿用原 spec 坐标尺度与零件命名，只调整明显错误的部件参数，最多 24 个零件。可用零件字段契约：\n" + _SPEC_CONTRACT
        )
        cur_brief = json.dumps({"name": spec.get("name"), "parts": (spec.get("parts") or [])[:30]}, ensure_ascii=False)
        obj = llm_json_chat(data_dir, "你是三维建模结果质检员，只输出简短 JSON。", instruction + f"\n\n原 spec：{cur_brief[:3500]}",
                            image_paths=imgs, timeout=240.0, max_tokens=12000, expect="verdict")
        verdict = str(obj.get("verdict") or "pass").lower()
        reason = str(obj.get("reason") or "")[:200]
        if verdict == "revise" and isinstance(obj.get("spec"), dict):
            new_spec = _validate_spec(obj["spec"], str(spec.get("name") or "模型"))
            return {"verdict": "revise", "reason": reason, "spec": new_spec}
        return {"verdict": "pass", "reason": reason or "整体符合预期"}
    except Exception as e:  # noqa: BLE001
        return {"verdict": "skipped", "reason": str(e)[:160]}


BUILTIN_TEMPLATES: dict[str, dict[str, Any]] = {
    "concept_variations": {
        "label": "概念多方案探索（3 种方向）",
        "short": "概念多方案",
        "desc": "一句话快速出 3 张不同构图/风格方向的概念图，适合没定方向时先看效果",
        "flow": "3 张概念方案图",
        "cost_tag": "免费额度",
        "needs_ref": False, "needs_blender": False, "needs_video": False, "needs_ffmpeg": False,
        "steps": [
            {"type": "image", "title": "方案 A · 经典构图", "prompt_from_chain": True, "prompt_suffix": "经典稳妥构图，主体清晰完整，视觉焦点明确", "size": "1024x1024", "variant_tag": "方案 A"},
            {"type": "image", "title": "方案 B · 氛围叙事", "prompt_from_chain": True, "prompt_suffix": "环境氛围叙事构图，光影层次丰富，电影感", "size": "1024x1024", "variant_tag": "方案 B"},
            {"type": "image", "title": "方案 C · 特写冲击", "prompt_from_chain": True, "prompt_suffix": "近景特写与透视张力，强调材质细节与视觉冲击", "size": "1024x1024", "variant_tag": "方案 C"},
        ],
    },
    "idea_to_3d_turntable": {
        "label": "创意概念 → 参数化 3D → 360° 转盘视频（免费额度 + 本地建模）",
        "short": "概念→3D转盘",
        "desc": "概念主视觉 → 参数化 3D（含看图自检修正）→ 本地 Blender 渲染 360° 转盘 MP4",
        "flow": "概念图 → 3D 建模 → 360° 转盘",
        "cost_tag": "免费额度+本地建模",
        "needs_ref": False, "needs_blender": True, "needs_video": False, "needs_ffmpeg": True,
        "steps": [
            {"type": "image", "title": "概念主视觉", "prompt_from_chain": True, "size": "1024x1024"},
            {"type": "model3d", "title": "参数化 3D 模型", "visual_check": True},
            {"type": "turntable3d", "title": "360° 转盘展示视频", "frames": 36, "fps": 12},
        ],
    },
    "refine_and_3d_turntable": {
        "label": "概念图 → 参考图精修改款 → 3D 建模 → 360° 转盘",
        "short": "精修→3D→转盘",
        "desc": "概念初稿先参考改图精修质感，再建模出 3D 并渲染 360° 转盘",
        "flow": "概念图 → 精修改款 → 3D → 360° 转盘",
        "cost_tag": "免费额度+本地建模",
        "needs_ref": False, "needs_blender": True, "needs_video": False, "needs_ffmpeg": True,
        "steps": [
            {"type": "image", "title": "概念初稿", "prompt_from_chain": True, "size": "1024x1024"},
            {"type": "edit_image", "title": "参考图精修细节", "prompt_suffix": "在保持主体结构与构图的前提下，提升材质质感与细节完成度，背景干净"},
            {"type": "model3d", "title": "参数化 3D 模型", "visual_check": True},
            {"type": "turntable3d", "title": "360° 转盘展示视频", "frames": 36, "fps": 12},
        ],
    },
    "poster_pack": {
        "label": "海报套图与轮播短片",
        "short": "海报套图",
        "desc": "围绕同一主题出主视觉、场景氛围、细节特写 3 张套图，再自动拼成轮播 MP4",
        "flow": "3 张套图 → 轮播短片",
        "cost_tag": "免费额度+本地合成",
        "needs_ref": False, "needs_blender": False, "needs_video": False, "needs_ffmpeg": True,
        "steps": [
            {"type": "image", "title": "主视觉海报", "prompt_from_chain": True, "prompt_suffix": "主视觉海报构图，主体突出有设计感，无水印文字", "size": "1024x1024", "variant_tag": "主视觉"},
            {"type": "image", "title": "场景氛围图", "prompt_from_chain": True, "prompt_suffix": "置于富有故事感的环境中，氛围光烘托，无水印文字", "size": "1024x1024", "variant_tag": "场景"},
            {"type": "image", "title": "细节特写图", "prompt_from_chain": True, "prompt_suffix": "材质与工艺细节特写，浅景深，商业摄影质感，无水印文字", "size": "1024x1024", "variant_tag": "特写"},
            {"type": "concat_video", "title": "套图轮播短片", "duration": 2.2},
        ],
    },
    "storyboard_video": {
        "label": "分镜脚本 → 逐镜画面 → 短片",
        "short": "分镜短片",
        "desc": "LLM 拆出 4 个分镜脚本，逐镜生成画面卡，本地 FFmpeg 合成短片（零付费视频 API）",
        "flow": "4 个分镜 → 逐镜画面 → 合成短片",
        "cost_tag": "免费额度+本地合成",
        "needs_ref": False, "needs_blender": False, "needs_video": False, "needs_ffmpeg": True,
        "steps": [
            {"type": "storyboard", "title": "分镜脚本", "shots_count": 4},
            {"type": "image", "title": "分镜画面", "from_storyboard": True, "size": "1664x928"},
            {"type": "concat_video", "title": "分镜短片成片", "duration": 2.4},
        ],
    },
    "refine_pack": {
        "label": "参考图精修与多风格变体",
        "short": "改图多方案",
        "desc": "拿选中或上游参考图改出材质精修、光影氛围、风格化 3 个平行版本，并生成对比轮播",
        "flow": "参考图 → 3 个改图方案 → 对比短片",
        "cost_tag": "免费额度+本地合成",
        "needs_ref": True, "needs_blender": False, "needs_video": False, "needs_ffmpeg": True,
        "steps": [
            {"type": "edit_image", "title": "材质精修", "prompt_suffix": "保持主体造型与构图不变，提升材质质感与细节完成度", "base_on_first_ref": True, "size": ""},
            {"type": "edit_image", "title": "光影氛围", "prompt_suffix": "保持主体结构不变，优化为电影感专业布光与更有层次的背景", "base_on_first_ref": True, "size": ""},
            {"type": "edit_image", "title": "风格化变体", "prompt_suffix": "保持主体清晰可辨识，尝试更鲜明的艺术色彩与风格化表现", "base_on_first_ref": True, "size": ""},
            {"type": "concat_video", "title": "方案对比轮播", "duration": 2.2},
        ],
    },
    "image_to_video": {
        "label": "参考图动起来（图生视频）",
        "short": "图生视频",
        "desc": "把选中或上游图片作为首帧交给视频模型生成 5 秒动态短片（需火山视频钥匙）",
        "flow": "参考图片 → 5 秒动态视频",
        "cost_tag": "付费·需火山视频Key",
        "needs_ref": True, "needs_blender": False, "needs_video": True, "needs_ffmpeg": True,
        "steps": [
            {"type": "generate_video", "title": "图生视频短片", "duration": 5, "ratio": "16:9"},
        ],
    },
    "product_ad_clip": {
        "label": "产品主图 → 广告动态短片",
        "short": "产品广告片",
        "desc": "生成一张商业产品主视觉（也可选产品图改底图），再延展成 5 秒动态广告片段",
        "flow": "产品主视觉 → 广告动态片段",
        "cost_tag": "含付费视频·需火山Key",
        "needs_ref": False, "needs_blender": False, "needs_video": True, "needs_ffmpeg": True,
        "steps": [
            {"type": "image", "title": "产品主视觉", "prompt_from_chain": True, "prompt_suffix": "商业产品摄影主视觉，棚拍级布光，背景干净高级，主体居中完整", "size": "1024x1024"},
            {"type": "generate_video", "title": "广告动态片段", "duration": 5, "ratio": "16:9"},
        ],
    },
}

AUTO_TEMPLATE_META: dict[str, Any] = {
    "key": "auto", "label": "智能选链（按一句话自动挑模板）", "short": "智能选链",
    "desc": "根据你的描述与是否选中参考图自动挑一条最合适的链：不挑方向时默认出 3 张概念方案",
    "flow": "自动匹配流程", "cost_tag": "按选中链",
    "needs_ref": False, "needs_blender": False, "needs_video": False, "needs_ffmpeg": False,
}


def list_templates() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = [dict(AUTO_TEMPLATE_META)]
    for k, tpl in BUILTIN_TEMPLATES.items():
        out.append({
            "key": k, "label": str(tpl["label"]), "short": str(tpl.get("short") or tpl["label"]),
            "desc": str(tpl.get("desc") or ""), "flow": str(tpl.get("flow") or ""),
            "cost_tag": str(tpl.get("cost_tag") or ""),
            "needs_ref": bool(tpl.get("needs_ref")), "needs_blender": bool(tpl.get("needs_blender")),
            "needs_video": bool(tpl.get("needs_video")), "needs_ffmpeg": bool(tpl.get("needs_ffmpeg")),
            "step_titles": [str(s.get("title") or s.get("type")) for s in (tpl.get("steps") or [])],
        })
    return out


def _collect_ref_ids(params: dict[str, Any]) -> list[str]:
    ids: list[str] = []
    for x in list(params.get("ref_ids") or []) + list(params.get("source_node_ids") or []):
        s = str(x or "").strip()
        if s and s not in ids:
            ids.append(s)
    return ids


def pick_auto_template(prompt: str, has_ref: bool) -> str:
    """零额外 LLM 开销的确定性选链规则（同输入在断点重试时结果一致）。"""
    p = (prompt or "").lower()
    is_3d = any(k in p for k in ("3d", "三维", "建模", "立体模型", "雕塑", "blender")) or ("模型" in p and not any(k in p for k in ("模型车模型图", "角色模型设定图")))
    if is_3d:
        return "refine_and_3d_turntable" if any(k in p for k in ("精修", "材质升级", "改款")) else "idea_to_3d_turntable"
    if any(k in p for k in ("分镜", "故事板", "多镜头", "镜头脚本", "storyboard")):
        return "storyboard_video"
    if any(k in p for k in ("动起来", "图生视频", "让它动", "首帧")) or (has_ref and "视频" in p):
        return "image_to_video"
    if "视频" in p and any(k in p for k in ("广告", "产品片", "宣传片", "动态短片")):
        return "product_ad_clip"
    if "套图" in p or "组图" in p or ("海报" in p and any(w in p for w in ("套", "组", "系列", "一套", "多张", "几张", "轮播", "三张", "3张"))):
        return "poster_pack"
    if has_ref and any(k in p for k in ("改", "精修", "风格", "配色", "版本", "方案", "变体")):
        return "refine_pack"
    if "短片" in p or "小短剧" in p:
        return "storyboard_video"
    return "concept_variations"


def resolve_template_key(params: dict[str, Any]) -> str:
    if isinstance(params.get("steps"), list) and params.get("steps"):
        return ""
    tpl_key = str(params.get("template") or "idea_to_3d_turntable")
    if tpl_key == "auto":
        return pick_auto_template(str(params.get("prompt") or ""), bool(_collect_ref_ids(params)))
    return tpl_key if tpl_key in BUILTIN_TEMPLATES else "idea_to_3d_turntable"


def normalize_steps(params: dict[str, Any]) -> tuple[list[dict[str, Any]], str]:
    raw_steps = params.get("steps")
    label = str(params.get("chain_label") or "自定义创作链")
    if isinstance(raw_steps, list) and raw_steps:
        steps = []
        for i, s in enumerate(raw_steps[:12]):
            if not isinstance(s, dict):
                continue
            st = str(s.get("type") or s.get("kind") or "image").lower()
            if st in ("generate_image", "img"):
                st = "image"
            elif st in ("img2img", "refine"):
                st = "edit_image"
            elif st in ("3d", "model", "blender"):
                st = "model3d"
            elif st in ("turntable", "spin", "rotate"):
                st = "turntable3d"
            elif st in ("video", "gen_video", "i2v", "img2video"):
                st = "generate_video"
            elif st in ("script", "shots", "story_board"):
                st = "storyboard"
            elif st in ("slideshow", "montage"):
                st = "concat_video"
            steps.append(dict(s, type=st))
        return steps, label
    tpl_key = resolve_template_key(params)
    tpl = BUILTIN_TEMPLATES.get(tpl_key) or BUILTIN_TEMPLATES["idea_to_3d_turntable"]
    return [dict(s) for s in tpl["steps"]], str(tpl["label"])


_STYLE_HINTS = (
    "水墨", "水彩", "油画", "像素", "赛博朋克", "吉卜力", "宫崎骏", "二次元", "日系动漫", "动漫", "写实摄影", "写实",
    "盲盒", "黏土", "粘土", "剪纸", "浮世绘", "素描", "铅笔稿", "线稿", "胶片摄影", "国潮", "敦煌", "蒸汽朋克",
    "低多边形", "low poly", "像素风", "厚涂", "扁平插画", "儿童绘本", "黑白漫画", "美漫", "3D 卡通", "3d 卡通",
)


def _detect_style_in_text(text: str) -> str:
    t = (text or "").lower()
    for kw in _STYLE_HINTS:
        if kw.lower() in t:
            return kw
    return ""


def _default_style(prompt: str) -> str:
    hint = _detect_style_in_text(prompt)
    if hint:
        return f"{hint}美术风格，统一色调与笔触质感"
    return "电影级数字插画风格，统一冷暖色调、柔和光影与细腻质感"


def apply_unified_style(core_prompt: str, style: str) -> str:
    """把共享画风锚点放在首尾包住单图内容，避免不同分镜各自漂移画风。"""
    core = (core_prompt or "").strip(" ，。")
    st = (style or "").strip(" ，。")
    if not st:
        return core
    return f"画风：{st}。画面内容：{core}。严格保持「{st}」这一统一画风与色彩基调。"


_STORYBOARD_CONTRACT = (
    '只输出一个 JSON 对象（不要 Markdown 围栏）：{"style":"全片统一画风（10~25字，写媒介/笔触/色调，若主题指定了画风必须服从）",'
    '"shots":[{"title":"镜头短标题","prompt":"景别、主体外观动作、环境物件与光线（不要写画风词）"}]}。'
    "shots 里每条只写画面内容，统一的主角外观描述要在每条中原样保留，画风统一由外层 style 字段表达。只输出 JSON。"
)


def storyboard_from_text(data_dir: str, prompt: str, count: int = 4) -> tuple[list[dict[str, str]], dict[str, Any]]:
    count = max(2, min(int(count or 4), 6))
    try:
        obj = llm_json_chat(
            data_dir, _STORYBOARD_CONTRACT,
            f"主题：{prompt}\n请拆成 {count} 个节奏连贯的分镜（开场→发展→高潮/特写→收束）。",
            timeout=240.0, max_tokens=12000, expect="shots",
        )
        shots = []
        for it in (obj.get("shots") or [])[:count]:
            if isinstance(it, dict) and str(it.get("prompt") or "").strip():
                shots.append({"title": str(it.get("title") or f"镜头 {len(shots)+1}")[:30], "prompt": str(it["prompt"]).strip()})
        if len(shots) >= 2:
            user_style = _detect_style_in_text(prompt)
            llm_style = str(obj.get("style") or "").strip(" ，。")[:60]
            unified = f"{user_style}，{llm_style}" if user_style and user_style not in llm_style else (llm_style or _default_style(prompt))
            return shots, {"source": "llm", "style": unified}
        raise ValueError("LLM 分镜数量不足")
    except Exception as e:  # noqa: BLE001
        beats = [
            ("全景开场", f"广角全景交代环境全貌，{prompt}，主体首次登场"),
            ("推进中景", f"中景推进聚焦主体动作，{prompt}，环境与主体互动"),
            ("细节特写", f"特写镜头捕捉主体材质细节，{prompt}，浅景深"),
            ("氛围收束", f"远景拉收束镜头，余韵氛围，{prompt}，留白构图"),
        ]
        shots = [{"title": t, "prompt": p} for t, p in beats[:count]]
        return shots, {"source": "fallback", "reason": str(e)[:160], "style": _default_style(prompt)}


def prepare_chain_start(engine: Any, board_id: str, node_id: str, params: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """同步准备好链控制器卡与规范化参数（先落盘再入队，避免前端本地未落盘导致双控制器卡）。"""
    store = engine.store
    b = store.get_board(board_id)
    prompt = str(params.get("prompt") or "").strip()
    ref_ids = [rid for rid in _collect_ref_ids(params) if engine._node_by_id(b, rid) is not None]
    resolved_key = resolve_template_key(params)
    _, chain_label = normalize_steps({**params, "template": resolved_key or str(params.get("template") or "")})

    ctrl = engine._node_by_id(b, node_id) if node_id else None
    if ctrl is None or (ctrl.get("type") != "prompt"):
        ctrl_node = engine._new_node(
            "prompt", f"创作链 · {prompt[:20] or chain_label}", 80, 80, 380.0, 320.0,
            prompt=prompt or chain_label,
            meta={"kind": "chain", "chain_label": chain_label, "template_key": resolved_key or str(params.get("template") or "")},
        )
        ctrl = engine._place_and_link(board_id, ref_ids, ctrl_node, label="参考来源")
    else:
        m0 = dict(ctrl.get("meta") or {})
        m0.update({"kind": "chain", "chain_label": chain_label, "template_key": resolved_key or m0.get("template_key") or ""})
        patch: dict[str, Any] = {"meta": m0}
        if prompt:
            patch["prompt"] = prompt
            patch["title"] = f"创作链 · {prompt[:20] or chain_label}"
        ctrl = store.patch_node(board_id, ctrl["id"], patch)
        for rid in ref_ids:
            if rid != ctrl["id"]:
                try:
                    store.add_edge(board_id, rid, ctrl["id"], label="参考来源")
                except ValueError:
                    pass

    out_params = dict(params)
    out_params["template"] = resolved_key or str(params.get("template") or "idea_to_3d_turntable")
    out_params["chain_label"] = chain_label
    if ref_ids:
        out_params["ref_ids"] = ref_ids
    return str(ctrl["id"]), out_params


def run_chain(engine: Any, board_id: str, node_id: str, params: dict[str, Any],
              cancel_event: Any = None, on_proc: Any = None) -> dict[str, Any]:
    """在画布上按顺序执行创作链：每步落卡连线，状态持久化，失败/取消可重试断点续跑。"""
    store = engine.store
    ctrl_id, params = prepare_chain_start(engine, board_id, node_id, params)
    prompt = str(params.get("prompt") or "").strip()
    steps, chain_label = normalize_steps(params)
    if not steps:
        raise ValueError("创作链没有任何步骤")
    resolved_key = str(params.get("template") or "")
    ref_ids = [str(x) for x in (params.get("ref_ids") or [])]

    ctrl = engine._node_by_id(store.get_board(board_id), ctrl_id)
    data_dir = str(engine._wb_store().app_data_dir)
    adir = store.asset_dir(board_id)

    prev_state = (ctrl.get("meta") or {}).get("chain_state")
    resume = params.get("resume", True) is not False and params.get("fresh") is not True
    completed: list[dict[str, Any]] = []
    start_idx = 0
    shots: list[dict[str, str]] = []
    unified_style = str(params.get("style") or "").strip()
    if resume and isinstance(prev_state, dict) and isinstance(prev_state.get("steps"), list) and len(prev_state["steps"]) == len(steps):
        completed = list(prev_state.get("completed") or [])
        start_idx = max(0, min(int(prev_state.get("next_index") or 0), len(steps)))
        if isinstance(prev_state.get("shots"), list):
            shots = [dict(x) for x in prev_state["shots"] if isinstance(x, dict)]
        if not unified_style and prev_state.get("style"):
            unified_style = str(prev_state["style"])
        # 若上次全部跑完又点了重试，从头开始新一轮
        if start_idx >= len(steps):
            completed, start_idx = [], 0

    state: dict[str, Any] = {
        "status": "running", "template": resolved_key,
        "label": chain_label, "steps": steps, "completed": completed,
        "next_index": start_idx, "prompt": prompt, "error": "",
        "updated_at": int(time.time()),
    }
    if shots:
        state["shots"] = shots
    if unified_style:
        state["style"] = unified_style

    def _save_state() -> None:
        b_now = store.get_board(board_id)
        cn = engine._node_by_id(b_now, ctrl_id)
        if cn:
            m_now = dict(cn.get("meta") or {})
            m_now["kind"] = "chain"
            m_now["chain_state"] = state
            m_now["chain_label"] = chain_label
            m_now["template_key"] = resolved_key
            cn["meta"] = m_now
            store.upsert_node(board_id, cn)

    task_extra = {"action": "run_chain", "params": {k: v for k, v in params.items() if k not in ("action", "resume", "fresh")}}

    def _progress(msg: str) -> None:
        store.set_task(board_id, ctrl_id, "running", msg, extra=task_extra)

    def _place_step_card(ntype: str, title: str, w: float, h: float, idx: int, link_from: list[str],
                         label: str, asset: str | None = None, poster: str | None = None,
                         prompt_text: str = "", meta_extra: dict[str, Any] | None = None,
                         col_idx: int = 0, text_content: str = "") -> dict[str, Any]:
        b_now = store.get_board(board_id)
        link_clean = [x for x in dict.fromkeys(str(y) for y in link_from) if x]
        link_cards = [c for c in (engine._node_by_id(b_now, fid) for fid in link_clean) if c is not None]
        anchor = link_cards[0] if link_cards else engine._node_by_id(b_now, ctrl_id) or ctrl
        right_edge = max((c["x"] + c["w"] for c in link_cards), default=anchor["x"] + anchor["w"])
        step_x = max(right_edge + 60.0, ctrl["x"] + ctrl["w"] + 60.0 + idx * 60.0) + col_idx * (w + 32.0)
        step_y = ctrl["y"] + (idx % 2) * 24
        from yoai.canvas_engine import find_free_spot
        nx, ny = find_free_spot(b_now["nodes"], step_x, step_y, w, h)
        m_all = dict(meta_extra or {})
        m_all["chain_id"] = ctrl_id
        m_all["chain_step"] = idx
        if col_idx:
            m_all["chain_col"] = col_idx
        node = engine._new_node(
            ntype, title, nx, ny, w, h, asset=asset, poster=poster,
            prompt=prompt_text, text=text_content, meta=m_all,
            task={"status": "done", "message": f"创作链步骤 {idx + 1}/{len(steps)} 完成", "started_at": int(time.time()), "updated_at": int(time.time())},
        )
        saved = store.upsert_node(board_id, node)
        for fid in link_clean:
            if fid and fid != saved["id"]:
                try:
                    store.add_edge(board_id, fid, saved["id"], label=label)
                except ValueError:
                    pass
        return saved

    def _ref_image_nodes(extra_ids: list[str] | None = None) -> list[dict[str, Any]]:
        b_now = store.get_board(board_id)
        cand_ids = list(extra_ids or []) + ref_ids + [e["from"] for e in b_now["edges"] if e["to"] == ctrl_id]
        out_n: list[dict[str, Any]] = []
        seen: set[str] = set()
        for cid in cand_ids:
            if cid in seen:
                continue
            seen.add(cid)
            n = engine._node_by_id(b_now, str(cid))
            if n and n.get("type") == "image" and n.get("asset") and n["id"] != ctrl_id:
                out_n.append(n)
        return out_n

    def _first_frame_node() -> dict[str, Any] | None:
        prev_n = engine._node_by_id(store.get_board(board_id), prev_primary_id) if prev_primary_id else None
        if prev_n and prev_n.get("type") == "image" and prev_n.get("asset"):
            return prev_n
        refs = _ref_image_nodes()
        return refs[0] if refs else None

    _save_state()
    prev_primary_id = str((completed[-1].get("primary_id") or "")) if (completed and start_idx > 0) else ""
    last_created_ids: list[str] = [str(cid) for item in completed for cid in (item.get("node_ids") or [])]

    for i in range(start_idx, len(steps)):
        check_cancel(cancel_event)
        s = steps[i]
        stype = s["type"]
        s_label = str(s.get("title") or f"步骤 {i + 1}")
        _progress(f"创作链 {i + 1}/{len(steps)}：{s_label} 进行中…（可点取消停止）")

        new_ids: list[str] = []
        primary_id = prev_primary_id

        try:
            if stype == "storyboard":
                shot_list, sb_info = storyboard_from_text(data_dir, prompt, int(s.get("shots_count") or 4))
                check_cancel(cancel_event)
                shots = shot_list
                unified_style = unified_style or str(sb_info.get("style") or "").strip() or _default_style(prompt)
                state["shots"] = shots
                state["style"] = unified_style
                lines_txt = [f"统一画风：{unified_style}", ""] + [f"{k+1}. {sh['title']}\n{sh['prompt']}" for k, sh in enumerate(shots)]
                note = _place_step_card(
                    "note", f"分镜脚本 · {len(shots)} 镜", 360.0, min(560.0, 126.0 + len(shots) * 96.0),
                    i, [ctrl_id] + ref_ids, "分镜脚本",
                    prompt_text=prompt, text_content="\n".join(lines_txt),
                    meta_extra={"storyboard": True, "sb_source": sb_info.get("source"), "sb_reason": sb_info.get("reason", ""), "style": unified_style},
                )
                new_ids.append(note["id"])
                primary_id = note["id"]

            elif stype == "image":
                ch_meta = {"key_ref": s.get("key_ref") or params.get("key_ref") or "",
                           "base_url": s.get("base_url") or params.get("image_base_url") or "",
                           "model": s.get("model") or params.get("image_model") or "",
                           "size": s.get("size") or params.get("size") or "1024x1024"}
                base_url, api_key, model = engine.resolve_channel(ch_meta, kind="image")
                if not model or model == "Qwen/Qwen-Image":
                    model = "Qwen/Qwen-Image-2.1" if "modelscope" in base_url else "gpt-image-1"
                size_s = str(ch_meta["size"] or "")
                # 用户在链弹窗勾选“带入参考图”时，纯文生图步骤也真实吃参考图（魔搭 2.1 走 image_url 参考生成）
                step_ref_bytes: list[bytes] = []
                if not s.get("from_storyboard"):
                    for rn in _ref_image_nodes()[:3]:
                        rp = store.resolve_asset_path(rn["asset"])
                        if rp.is_file():
                            step_ref_bytes.append(rp.read_bytes())

                if s.get("from_storyboard") and shots:
                    step_style = unified_style or str(s.get("style") or params.get("style") or "").strip() or _default_style(prompt)
                    unified_style = step_style
                    state["style"] = unified_style
                    for k_sh, sh in enumerate(shots):
                        check_cancel(cancel_event)
                        raw_sh_prompt = str(sh.get("prompt") or prompt).strip()
                        sh_prompt = apply_unified_style(raw_sh_prompt, step_style)
                        if s.get("prompt_suffix"):
                            sh_prompt = f"{sh_prompt}，{s['prompt_suffix']}"
                        imgs = canvas_jobs.generate_images(
                            prompt=sh_prompt, base_url=base_url, api_key=api_key, model=model,
                            size=size_s, timeout=420.0, cancel_event=cancel_event,
                        )
                        for raw in imgs:
                            imp = store.import_bytes(board_id, raw, filename=f"chain_{i+1}_shot{k_sh+1}.png")
                            cw = 360.0
                            chh = round(cw * min(1.5, max(0.66, (imp.get("height") or 1024) / max(1, imp.get("width") or 1024)))) + 92.0
                            nd = _place_step_card(
                                "image", f"镜头 {k_sh + 1} · {_clean_shot_title(sh.get('title'), k_sh)}", cw, chh, i,
                                [prev_primary_id or ctrl_id], f"创作链·镜头{k_sh+1}",
                                asset=imp["asset"], poster=imp.get("poster"), prompt_text=sh_prompt,
                                meta_extra={"model": model, "prompt": sh_prompt, "shot_index": k_sh, "shot_title": sh.get("title"), "style": step_style},
                                col_idx=k_sh,
                            )
                            new_ids.append(nd["id"])
                            primary_id = nd["id"]
                else:
                    base_p = str(s.get("prompt") or (prompt if s.get("prompt_from_chain", True) else "") or prompt).strip()
                    if s.get("prompt_suffix"):
                        base_p = f"{base_p}，{s['prompt_suffix']}" if base_p else str(s["prompt_suffix"])
                    eff_style = str(s.get("style") or params.get("style") or unified_style or "").strip()
                    if eff_style:
                        base_p = apply_unified_style(base_p, eff_style)
                    if not base_p:
                        raise ValueError("生图步骤缺少提示词")
                    imgs = canvas_jobs.generate_images(
                        prompt=base_p, base_url=base_url, api_key=api_key, model=model,
                        size=size_s, ref_images=step_ref_bytes or None, timeout=420.0, cancel_event=cancel_event,
                    )
                    check_cancel(cancel_event)
                    is_parallel_var = bool(s.get("variant_tag")) or resolved_key in ("concept_variations", "poster_pack")
                    for k_img, raw in enumerate(imgs):
                        imp = store.import_bytes(board_id, raw, filename=f"chain_{i+1}_{k_img}.png")
                        cw = 360.0
                        chh = round(cw * min(1.5, max(0.66, (imp.get("height") or 1024) / max(1, imp.get("width") or 1024)))) + 92.0
                        from_id = ctrl_id if is_parallel_var else (prev_primary_id or ctrl_id)
                        title_img = f"{s_label} · {model.split('/')[-1][:12]}"
                        nd = _place_step_card("image", title_img, cw, chh, i, [from_id], f"创作链·{i+1}",
                                              asset=imp["asset"], poster=imp.get("poster"), prompt_text=base_p,
                                              meta_extra={"model": model, "prompt": base_p, "base_url": base_url, "style": eff_style},
                                              col_idx=k_img)
                        new_ids.append(nd["id"])
                        primary_id = nd["id"]

            elif stype == "edit_image":
                base_on_first_ref = s.get("base_on_first_ref") is True
                explicit_ref_ids = [str(x) for x in (s.get("ref_ids") or [])]
                src_nodes: list[dict[str, Any]] = []
                if explicit_ref_ids or base_on_first_ref:
                    src_nodes = _ref_image_nodes(explicit_ref_ids)
                else:
                    prev_n = engine._node_by_id(store.get_board(board_id), prev_primary_id) if prev_primary_id else None
                    if prev_n and prev_n.get("type") == "image" and prev_n.get("asset"):
                        src_nodes = [prev_n]
                    else:
                        src_nodes = _ref_image_nodes(explicit_ref_ids)
                ref_bytes: list[bytes] = []
                ref_node_ids: list[str] = []
                for rn in src_nodes[:4]:
                    p_ref = store.resolve_asset_path(rn["asset"])
                    if p_ref.is_file():
                        ref_bytes.append(p_ref.read_bytes())
                        ref_node_ids.append(rn["id"])
                base_edit_prompt = str(s.get("prompt") or prompt or "优化细节").strip()
                if s.get("prompt_suffix"):
                    base_edit_prompt = f"{base_edit_prompt}，{s['prompt_suffix']}" if base_edit_prompt else str(s["prompt_suffix"])
                eff_style = str(s.get("style") or params.get("style") or "").strip()
                if eff_style:
                    base_edit_prompt = f"{base_edit_prompt}，整体保持「{eff_style}」统一画风"
                ch_meta = {"key_ref": s.get("key_ref") or params.get("key_ref") or "",
                           "base_url": s.get("base_url") or params.get("image_base_url") or "",
                           "model": s.get("model") or params.get("image_model") or "", "size": s.get("size") or ""}
                base_url, api_key, model = engine.resolve_channel(ch_meta, kind="image")
                # 魔搭 Qwen-Image-2.1 原生支持 image_url 参考改图（实测约 28s，而专用 Edit 模型要 3.6 分钟）；
                # 用户显式指定了模型名时尊重用户选择，不强行覆盖成旧 Edit-2509
                if not model or model == "Qwen/Qwen-Image":
                    model = "Qwen/Qwen-Image-2.1" if "modelscope" in base_url else model
                if not model:
                    model = "gpt-image-1"
                if not ref_bytes:
                    imgs = canvas_jobs.generate_images(prompt=base_edit_prompt, base_url=base_url, api_key=api_key,
                                                       model=model,
                                                       size=str(s.get("size") or "1024x1024"), timeout=420.0, cancel_event=cancel_event)
                else:
                    imgs = canvas_jobs.generate_images(prompt=base_edit_prompt, base_url=base_url, api_key=api_key,
                                                       model=model, size=str(s.get("size") or ""),
                                                       ref_images=ref_bytes, timeout=420.0, cancel_event=cancel_event)
                check_cancel(cancel_event)
                link_edit = list(dict.fromkeys(ref_node_ids + [ctrl_id]))
                for k_ed, raw in enumerate(imgs):
                    imp = store.import_bytes(board_id, raw, filename=f"chain_edit_{i+1}_{k_ed}.png")
                    nd = _place_step_card("image", s_label, 360.0, 440.0, i, link_edit, f"创作链·{i+1}",
                                          asset=imp["asset"], poster=imp.get("poster"), prompt_text=base_edit_prompt,
                                          meta_extra={"model": model, "prompt": base_edit_prompt},
                                          col_idx=k_ed)
                    new_ids.append(nd["id"])
                    primary_id = nd["id"]

            elif stype == "model3d":
                spec_in = s.get("spec") if isinstance(s.get("spec"), dict) else None
                mprompt = str(s.get("prompt") or prompt or "几何雕塑").strip()
                spec_info = {}
                if spec_in is None:
                    spec_in, spec_info = spec_from_text(data_dir, mprompt)
                check_cancel(cancel_event)
                vcheck = s.get("visual_check", True) is not False
                src_extra = [x for x in dict.fromkeys([prev_primary_id, ctrl_id] + ref_ids) if x]
                m_saved, _, review_info = engine.run_model3d_core(
                    board_id, spec_in, label=f"参数化建模 · {mprompt[:14]}",
                    prompt_label=mprompt, cancel_event=cancel_event, on_proc=on_proc,
                    visual_check=vcheck, data_dir=data_dir, extra_source_ids=src_extra,
                    progress_cb=lambda msg, i=i: _progress(f"创作链 {i + 1}/{len(steps)}：{msg}"),
                )
                m_meta = dict(m_saved.get("meta") or {})
                m_meta["chain_id"] = ctrl_id
                m_meta["chain_step"] = i
                if spec_info:
                    m_meta["qa"] = dict(m_meta.get("qa") or {}, spec_source=spec_info)
                clean_saved = {k: v for k, v in m_saved.items() if not k.startswith("_")}
                store.upsert_node(board_id, dict(clean_saved, meta=m_meta))
                new_ids = [x for x in (m_saved.get("_chain_all_ids") or [m_saved["id"]]) if x]
                primary_id = m_saved["id"]
                _ = review_info

            elif stype == "turntable3d":
                src_id = str(s.get("node_id") or prev_primary_id or "")
                src_n = engine._node_by_id(store.get_board(board_id), src_id) if src_id else None
                if not src_n or src_n.get("type") != "model3d":
                    src_n = None
                if not src_n:
                    b_cur = store.get_board(board_id)
                    chain_m_ids = [cid for item in completed for cid in item.get("node_ids", [])]
                    cand_ms = [n for n in b_cur["nodes"] if n["type"] == "model3d" and n["id"] in chain_m_ids]
                    if not cand_ms:
                        cand_ms = [n for n in b_cur["nodes"] if n["type"] == "model3d" and (n.get("meta") or {}).get("chain_id") == ctrl_id]
                    src_n = cand_ms[-1] if cand_ms else None
                if not src_n or not (src_n.get("meta") or {}).get("blend"):
                    raise ValueError("转盘视频步骤找不到带 .blend 工程的上游 3D 模型卡（请放在 3D 建模步骤之后）")
                _progress(f"创作链 {i + 1}/{len(steps)}：Blender 渲染 360° 序列帧（约 30~60 秒，可取消）…")
                res_tt = canvas_jobs_render_tt(str(store.resolve_asset_path(src_n["meta"]["blend"])), adir, s, cancel_event, on_proc)
                mp4_rel = store.rel_path(res_tt["mp4"])
                poster_rel = store.poster_for_video(mp4_rel, at_sec=0.2)
                nd = _place_step_card("video", f"{s_label}（360°）", 420.0, 340.0, i, [src_n["id"]], f"创作链·{i+1}·转盘",
                                      asset=mp4_rel, poster=poster_rel, prompt_text=prompt,
                                      meta_extra={"model": "Blender Cycles 本地渲染", "duration": round(len_frames_sec(s), 2),
                                                  "frame_count": res_tt.get("frame_count"), "source_model": src_n["id"]})
                new_ids.append(nd["id"])
                primary_id = nd["id"]

            elif stype == "concat_video":
                b_now = store.get_board(board_id)
                ids_in = [str(x) for x in (s.get("node_ids") or [])]
                img_nodes: list[dict[str, Any]] = []
                if ids_in:
                    img_nodes = [engine._node_by_id(b_now, x) for x in ids_in]
                    img_nodes = [n for n in img_nodes if n and n.get("type") == "image" and n.get("asset")]
                else:
                    # 1) 优先严格按本链已完成步骤里的图片产出顺序收集（分镜顺序 / 变体顺序准确）
                    completed_img_ids: list[str] = []
                    for item in completed:
                        for cid in (item.get("node_ids") or []):
                            if cid not in completed_img_ids:
                                completed_img_ids.append(str(cid))
                    for cid in completed_img_ids:
                        n = engine._node_by_id(b_now, cid)
                        if n and n.get("type") == "image" and n.get("asset"):
                            img_nodes.append(n)
                    # 2) 断点续跑或跨步缺失时，回退到本链 chain_id 名下的图（按步骤号/镜头号排，不抓无关旧图）
                    if not img_nodes:
                        chain_imgs = [n for n in b_now["nodes"]
                                      if n.get("type") == "image" and n.get("asset")
                                      and (n.get("meta") or {}).get("chain_id") == ctrl_id]
                        chain_imgs.sort(key=lambda n: (
                            int((n.get("meta") or {}).get("chain_step") or 0),
                            int((n.get("meta") or {}).get("shot_index") if (n.get("meta") or {}).get("shot_index") is not None else (n.get("meta") or {}).get("chain_col") or 0),
                            float(n.get("x") or 0),
                        ))
                        img_nodes = chain_imgs
                img_nodes = img_nodes[:16]
                if not img_nodes:
                    raise ValueError("序列合成步骤找不到本链生成的图片卡（请先在本链生成图片）")
                imgs_p = [str(store.resolve_asset_path(n["asset"])) for n in img_nodes]
                dur = float(s.get("duration") or 1.8)
                out_mp4 = adir / f"chain_concat_{uuid.uuid4().hex[:8]}.mp4"
                out_w = int(s.get("width") or 1280)
                out_h = int(s.get("height") or 720)
                canvas_jobs.concat_images_to_video(imgs_p, [dur] * len(imgs_p), out_mp4,
                                                   width=out_w, height=out_h,
                                                   cancel_event=cancel_event, on_proc=on_proc)
                mp4_rel = store.rel_path(out_mp4)
                poster_rel = store.poster_for_video(mp4_rel)
                link_concat = list(dict.fromkeys([n["id"] for n in img_nodes] + [ctrl_id]))
                nd = _place_step_card("video", s_label, 420.0, 320.0, i, link_concat, f"创作链·{i+1}·合成",
                                      asset=mp4_rel, poster=poster_rel, prompt_text=prompt,
                                      meta_extra={"duration": round(len(imgs_p) * dur, 2), "source_ids": [n["id"] for n in img_nodes]})
                new_ids.append(nd["id"])
                primary_id = nd["id"]

            elif stype == "generate_video":
                vprompt = str(s.get("prompt") or prompt).strip()
                ch_meta = {"key_ref": s.get("key_ref") or params.get("key_ref") or "",
                           "base_url": s.get("base_url") or params.get("video_base_url") or "",
                           "model": s.get("model") or params.get("video_model") or ""}
                base_url, api_key, model = engine.resolve_channel(ch_meta, kind="video")
                if not base_url:
                    base_url = "https://ark.cn-beijing.volces.com/api/v3"
                if not model and ("volces" in base_url or "ark" in base_url):
                    model = "doubao-seedance-2-6-flash-261215"
                if not model:
                    raise ValueError("未确定视频模型名：请在钥匙备注或参数里配置视频模型 ID")

                ff_node = None if s.get("no_first_frame") else _first_frame_node()
                first_bytes = None
                if ff_node and ff_node.get("asset"):
                    fp = store.resolve_asset_path(ff_node["asset"])
                    if fp.is_file():
                        first_bytes = fp.read_bytes()
                mp4_b = canvas_jobs.generate_video_volc(
                    prompt=vprompt, base_url=base_url, api_key=api_key, model=model, first_frame=first_bytes,
                    duration=int(s.get("duration") or 5), ratio=str(s.get("ratio") or "16:9"),
                    progress_cb=lambda st: _progress(f"创作链 {i + 1}/{len(steps)}：视频生成 {st}"),
                    cancel_event=cancel_event,
                )
                out_mp4 = adir / f"chain_vid_{uuid.uuid4().hex[:8]}.mp4"
                out_mp4.write_bytes(mp4_b)
                mp4_rel = store.rel_path(out_mp4)
                link_vid = list(dict.fromkeys(([ff_node["id"]] if ff_node else []) + [prev_primary_id or ctrl_id, ctrl_id]))
                nd = _place_step_card("video", f"{s_label}{'（图生）' if first_bytes else ''}", 420.0, 310.0, i, link_vid, f"创作链·{i+1}·AI视频",
                                      asset=mp4_rel, poster=store.poster_for_video(mp4_rel), prompt_text=vprompt,
                                      meta_extra={"model": model, "mode": "img2video" if first_bytes else "text2video",
                                                  "duration": int(s.get("duration") or 5), "source_image": ff_node["id"] if ff_node else ""})
                new_ids.append(nd["id"])
                primary_id = nd["id"]

            else:
                raise ValueError(f"创作链不支持的步骤类型：{stype}")

        except CanvasTaskCancelled:
            state["status"] = "cancelled"
            state["next_index"] = i
            state["updated_at"] = int(time.time())
            _save_state()
            store.set_task(board_id, ctrl_id, "cancelled", "创作链已取消（可点重试从断点继续）", extra=task_extra)
            raise
        except Exception as e:  # noqa: BLE001
            is_cancel = cancel_event is not None and cancel_event.is_set()
            state["status"] = "cancelled" if is_cancel else "error"
            state["next_index"] = i
            state["error"] = str(e)[:300]
            state["updated_at"] = int(time.time())
            _save_state()
            store.set_task(board_id, ctrl_id, "cancelled" if is_cancel else "error",
                           f"停在第 {i + 1}/{len(steps)} 步「{s_label}」，点重试从这里继续", extra=task_extra)
            raise RuntimeError(f"创作链停在第 {i + 1}/{len(steps)} 步「{s_label}」：{str(e)[:220]}（点本卡「重试」将从这一步继续，前面已完成的卡片不会重跑）") from None

        completed.append({"index": i, "title": s_label, "node_ids": new_ids, "primary_id": primary_id})
        state["completed"] = completed
        state["next_index"] = i + 1
        state["updated_at"] = int(time.time())
        last_created_ids.extend(x for x in new_ids if x not in last_created_ids)
        prev_primary_id = primary_id or prev_primary_id
        _save_state()
        _progress(f"创作链 {i + 1}/{len(steps)} 已完成，准备下一步…")

    state["status"] = "done"
    state["error"] = ""
    state["updated_at"] = int(time.time())
    _save_state()
    store.set_task(board_id, ctrl_id, "done", f"创作链已完成（{len(steps)} 个步骤，{len(last_created_ids)} 张产物卡）", extra=task_extra)
    return {
        "summary": f"{chain_label} 已完成（{len(steps)} 步，{len(last_created_ids)} 张卡）",
        "created_ids": last_created_ids, "chain_id": ctrl_id,
    }


def _frames(s: dict[str, Any]) -> int:
    return max(8, min(int(s.get("frames") or 36), 120))


def len_frames_sec(s: dict[str, Any]) -> float:
    return _frames(s) / max(1, int(s.get("fps") or 12))


def canvas_jobs_render_tt(blend_abs: str, adir: Any, s: dict[str, Any], cancel_event: Any, on_proc: Any) -> dict[str, Any]:
    from yoai.canvas_3d import render_turntable_3d
    return render_turntable_3d(blend_abs, adir, frames=_frames(s), fps=max(4, min(int(s.get("fps") or 12), 60)),
                               cancel_event=cancel_event, on_proc=on_proc)
