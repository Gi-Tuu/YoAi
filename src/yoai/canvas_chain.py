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


def _extract_json_obj(text: str) -> dict[str, Any]:
    t = (text or "").strip()
    if "```" in t:
        m = re.search(r"```(?:json)?\s*(\{[\s\S]*?\})\s*```", t)
        if m:
            t = m.group(1)
    if not t.startswith("{"):
        i, j = t.find("{"), t.rfind("}")
        if i >= 0 and j > i:
            t = t[i:j + 1]
    obj = json.loads(t)
    if not isinstance(obj, dict):
        raise ValueError("LLM 返回的不是 JSON 对象")
    return obj


def llm_json_chat(
    data_dir: str,
    system_prompt: str,
    user_prompt: str,
    image_paths: list[str] | None = None,
    timeout: float = 90.0,
    max_tokens: int = 3000,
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
        "max_tokens": max_tokens,
        "temperature": 0.4,
    }
    req = urllib.request.Request(chat_url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"), method="POST")
    req.add_header("Authorization", f"Bearer {key}")
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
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
    return _extract_json_obj(text)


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


def spec_from_text(data_dir: str, prompt: str, timeout: float = 90.0) -> tuple[dict[str, Any], dict[str, Any]]:
    """一句话生成 3D spec；返回 (spec, info)。失败回退兜底 spec 并在 info 记录原因。"""
    try:
        obj = llm_json_chat(data_dir, _SPEC_CONTRACT, f"请为这个三维造型写出参数 JSON：{prompt}", timeout=timeout)
        spec = _validate_spec(obj, prompt[:24])
        return spec, {"source": "llm"}
    except Exception as e:  # noqa: BLE001
        return _fallback_spec(prompt), {"source": "fallback", "reason": str(e)[:200]}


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
                            image_paths=imgs, timeout=75.0, max_tokens=3600)
        verdict = str(obj.get("verdict") or "pass").lower()
        reason = str(obj.get("reason") or "")[:200]
        if verdict == "revise" and isinstance(obj.get("spec"), dict):
            new_spec = _validate_spec(obj["spec"], str(spec.get("name") or "模型"))
            return {"verdict": "revise", "reason": reason, "spec": new_spec}
        return {"verdict": "pass", "reason": reason or "整体符合预期"}
    except Exception as e:  # noqa: BLE001
        return {"verdict": "skipped", "reason": str(e)[:160]}


BUILTIN_TEMPLATES: dict[str, dict[str, Any]] = {
    "idea_to_3d_turntable": {
        "label": "创意概念 → 参数化 3D → 360° 转盘视频（免费额度 + 本地建模）",
        "steps": [
            {"type": "image", "title": "概念主视觉", "prompt_from_chain": True, "size": "1024x1024"},
            {"type": "model3d", "title": "参数化 3D 模型", "visual_check": True},
            {"type": "turntable3d", "title": "360° 转盘展示视频", "frames": 36, "fps": 12},
        ],
    },
    "refine_and_3d_turntable": {
        "label": "概念图 → 参考图精修改款 → 3D 建模 → 360° 转盘",
        "steps": [
            {"type": "image", "title": "概念初稿", "prompt_from_chain": True, "size": "1024x1024"},
            {"type": "edit_image", "title": "参考图精修细节", "prompt_suffix": "在保持主体结构与构图的前提下，提升材质质感与细节完成度，背景干净"},
            {"type": "model3d", "title": "参数化 3D 模型", "visual_check": True},
            {"type": "turntable3d", "title": "360° 转盘展示视频", "frames": 36, "fps": 12},
        ],
    },
}


def normalize_steps(params: dict[str, Any]) -> tuple[list[dict[str, Any]], str]:
    raw_steps = params.get("steps")
    label = "自定义创作链"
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
            elif st in ("video", "gen_video"):
                st = "generate_video"
            steps.append(dict(s, type=st))
        return steps, label
    tpl_key = str(params.get("template") or "idea_to_3d_turntable")
    tpl = BUILTIN_TEMPLATES.get(tpl_key) or BUILTIN_TEMPLATES["idea_to_3d_turntable"]
    return [dict(s) for s in tpl["steps"]], str(tpl["label"])


def run_chain(engine: Any, board_id: str, node_id: str, params: dict[str, Any],
              cancel_event: Any = None, on_proc: Any = None) -> dict[str, Any]:
    """在画布上按顺序执行创作链：每步落卡连线，状态持久化，失败/取消可重试断点续跑。"""
    store = engine.store
    prompt = str(params.get("prompt") or "").strip()
    steps, chain_label = normalize_steps(params)
    if not steps:
        raise ValueError("创作链没有任何步骤")

    board = store.get_board(board_id)
    ctrl = engine._node_by_id(board, node_id) if node_id else None
    if ctrl is None:
        # 无控制器卡时自动建一张 chain 任务卡作为整条链的调度与重试入口
        ctrl_node = engine._new_node(
            "prompt", f"创作链 · {prompt[:22] or chain_label}", 0, 0, 360.0, 250.0,
            prompt=prompt or chain_label,
            meta={"kind": "chain", "chain_label": chain_label},
        )
        ctrl = engine._place_and_link(board_id, [str(x) for x in (params.get("source_node_ids") or [])], ctrl_node, label="创作链")
        ctrl_id = ctrl["id"]
    else:
        ctrl_id = ctrl["id"]
        meta0 = dict(ctrl.get("meta") or {})
        meta0["kind"] = "chain"
        meta0["chain_label"] = chain_label
        ctrl["meta"] = meta0
        store.upsert_node(board_id, ctrl)

    data_dir = str(engine._wb_store().app_data_dir)
    adir = store.asset_dir(board_id)

    prev_state = (ctrl.get("meta") or {}).get("chain_state")
    resume = params.get("resume", True) is not False and params.get("fresh") is not True
    completed: list[dict[str, Any]] = []
    start_idx = 0
    if resume and isinstance(prev_state, dict) and isinstance(prev_state.get("steps"), list) and len(prev_state["steps"]) == len(steps):
        completed = list(prev_state.get("completed") or [])
        start_idx = max(0, min(int(prev_state.get("next_index") or 0), len(steps)))
        # 若上次全部跑完又点了重试，从头开始新一轮
        if start_idx >= len(steps):
            completed, start_idx = [], 0

    state: dict[str, Any] = {
        "status": "running", "template": str(params.get("template") or "idea_to_3d_turntable"),
        "label": chain_label, "steps": steps, "completed": completed,
        "next_index": start_idx, "prompt": prompt, "error": "",
        "updated_at": int(time.time()),
    }

    def _save_state() -> None:
        b_now = store.get_board(board_id)
        cn = engine._node_by_id(b_now, ctrl_id)
        if cn:
            m_now = dict(cn.get("meta") or {})
            m_now["kind"] = "chain"
            m_now["chain_state"] = state
            m_now["chain_label"] = chain_label
            cn["meta"] = m_now
            store.upsert_node(board_id, cn)

    task_extra = {"action": "run_chain", "params": {k: v for k, v in params.items() if k not in ("action", "resume", "fresh")}}

    def _progress(msg: str) -> None:
        store.set_task(board_id, ctrl_id, "running", msg, extra=task_extra)

    def _place_step_card(ntype: str, title: str, w: float, h: float, idx: int, link_from: list[str],
                         label: str, asset: str | None = None, poster: str | None = None,
                         prompt_text: str = "", meta_extra: dict[str, Any] | None = None) -> dict[str, Any]:
        b_now = store.get_board(board_id)
        anchor = engine._node_by_id(b_now, link_from[0]) if link_from else ctrl
        step_x = (anchor["x"] + anchor["w"] + 56) if anchor else (ctrl["x"] + ctrl["w"] + 56 + idx * 420)
        # 让整条链尽量沿水平流铺开，避免全叠在同一列
        step_x = max(step_x, ctrl["x"] + ctrl["w"] + 60 + idx * 420)
        step_y = ctrl["y"] + (idx % 2) * 40
        from yoai.canvas_engine import find_free_spot
        nx, ny = find_free_spot(b_now["nodes"], step_x, step_y, w, h)
        m_all = dict(meta_extra or {})
        m_all["chain_id"] = ctrl_id
        m_all["chain_step"] = idx
        node = engine._new_node(
            ntype, title, nx, ny, w, h, asset=asset, poster=poster,
            prompt=prompt_text, meta=m_all,
            task={"status": "done", "message": f"创作链步骤 {idx + 1}/{len(steps)} 完成", "started_at": int(time.time()), "updated_at": int(time.time())},
        )
        saved = store.upsert_node(board_id, node)
        for fid in dict.fromkeys(link_from):
            if fid and fid != saved["id"]:
                try:
                    store.add_edge(board_id, fid, saved["id"], label=label)
                except ValueError:
                    pass
        return saved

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
            if stype == "image":
                p_img = str(s.get("prompt") or (prompt if s.get("prompt_from_chain", True) else "") or prompt).strip()
                if not p_img:
                    raise ValueError("生图步骤缺少提示词")
                ch_meta = {"key_ref": s.get("key_ref") or params.get("key_ref") or "",
                           "base_url": s.get("base_url") or params.get("image_base_url") or "",
                           "model": s.get("model") or params.get("image_model") or "",
                           "size": s.get("size") or params.get("size") or "1024x1024"}
                base_url, api_key, model = engine.resolve_channel(ch_meta, kind="image")
                if not model:
                    model = "Qwen/Qwen-Image" if "modelscope" in base_url else "gpt-image-1"
                imgs = canvas_jobs.generate_images(
                    prompt=p_img, base_url=base_url, api_key=api_key, model=model,
                    size=str(ch_meta["size"]), timeout=420.0, cancel_event=cancel_event,
                )
                check_cancel(cancel_event)
                for k_img, raw in enumerate(imgs):
                    imp = store.import_bytes(board_id, raw, filename=f"chain_{i+1}_{k_img}.png")
                    cw = 360.0
                    chh = round(cw * min(1.5, max(0.66, (imp.get("height") or 1024) / max(1, imp.get("width") or 1024)))) + 92.0
                    from_id = prev_primary_id or ctrl_id
                    nd = _place_step_card("image", f"{s_label} · {model.split('/')[-1][:14]}", cw, chh, i, [from_id], f"创作链·{i+1}",
                                          asset=imp["asset"], poster=imp.get("poster"), prompt_text=p_img,
                                          meta_extra={"model": model, "prompt": p_img, "base_url": base_url})
                    new_ids.append(nd["id"])
                    primary_id = nd["id"]

            elif stype == "edit_image":
                ref_node = engine._node_by_id(store.get_board(board_id), prev_primary_id)
                ref_bytes: list[bytes] = []
                if ref_node and ref_node.get("asset"):
                    p_ref = store.resolve_asset_path(ref_node["asset"])
                    if p_ref.is_file():
                        ref_bytes = [p_ref.read_bytes()]
                for extra_rid in (s.get("ref_ids") or []):
                    rn = engine._node_by_id(store.get_board(board_id), str(extra_rid))
                    if rn and rn.get("asset"):
                        ref_bytes.append(store.resolve_asset_path(rn["asset"]).read_bytes())
                base_edit_prompt = str(s.get("prompt") or prompt or "优化细节").strip()
                if s.get("prompt_suffix"):
                    base_edit_prompt = f"{base_edit_prompt}，{s['prompt_suffix']}" if base_edit_prompt else str(s["prompt_suffix"])
                ch_meta = {"key_ref": s.get("key_ref") or params.get("key_ref") or "",
                           "base_url": s.get("base_url") or params.get("image_base_url") or "",
                           "model": s.get("model") or "", "size": s.get("size") or ""}
                base_url, api_key, model = engine.resolve_channel(ch_meta, kind="image")
                if "modelscope" in base_url and (not model or "edit" not in model.lower()):
                    model = "Qwen/Qwen-Image-Edit-2509"
                if not model:
                    model = "Qwen/Qwen-Image-Edit-2509"
                if not ref_bytes:
                    # 没有上游图时退化为直接文生图，不让链条断死
                    imgs = canvas_jobs.generate_images(prompt=base_edit_prompt, base_url=base_url, api_key=api_key,
                                                       model="Qwen/Qwen-Image" if "modelscope" in base_url else model,
                                                       size="1024x1024", timeout=420.0, cancel_event=cancel_event)
                else:
                    imgs = canvas_jobs.generate_images(prompt=base_edit_prompt, base_url=base_url, api_key=api_key,
                                                       model=model, size=str(s.get("size") or ""),
                                                       ref_images=ref_bytes, timeout=420.0, cancel_event=cancel_event)
                check_cancel(cancel_event)
                for raw in imgs:
                    imp = store.import_bytes(board_id, raw, filename=f"chain_edit_{i+1}.png")
                    nd = _place_step_card("image", f"{s_label} · 参考改图", 360.0, 440.0, i, [prev_primary_id or ctrl_id], f"创作链·{i+1}",
                                          asset=imp["asset"], poster=imp.get("poster"), prompt_text=base_edit_prompt,
                                          meta_extra={"model": model, "prompt": base_edit_prompt})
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
                m_saved, _, review_info = engine.run_model3d_core(
                    board_id, spec_in, label=f"参数化建模 · {mprompt[:14]}",
                    prompt_label=mprompt, cancel_event=cancel_event, on_proc=on_proc,
                    visual_check=vcheck, data_dir=data_dir, extra_source_ids=[prev_primary_id, ctrl_id],
                    progress_cb=lambda msg, i=i: _progress(f"创作链 {i + 1}/{len(steps)}：{msg}"),
                )
                m_meta = dict(m_saved.get("meta") or {})
                m_meta["chain_id"] = ctrl_id
                m_meta["chain_step"] = i
                if spec_info:
                    m_meta["qa"] = dict(m_meta.get("qa") or {}, spec_source=spec_info)
                clean_saved = {k: v for k, v in m_saved.items() if not k.startswith("_")}
                store.upsert_node(board_id, dict(clean_saved, meta=m_meta))
                # run_model3d_core 若视觉自检触发修正会产生 v1 与 v2 两张卡，created 列表都收集
                new_ids = [x for x in (m_saved.get("_chain_all_ids") or [m_saved["id"]]) if x]
                primary_id = m_saved["id"]
                _ = review_info

            elif stype == "turntable3d":
                src_id = str(s.get("node_id") or prev_primary_id or "")
                src_n = engine._node_by_id(store.get_board(board_id), src_id) if src_id else None
                if not src_n:
                    # 向前找最近一张 model3d 卡
                    cand_ms = [n for n in store.get_board(board_id)["nodes"] if n["type"] == "model3d" and n["id"] in [c for item in completed for c in item.get("node_ids", [])]]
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
                img_nodes = [n for n in b_now["nodes"] if n["type"] == "image" and n.get("asset")
                             and (not ids_in or n["id"] in ids_in or n["id"] in prev_primary_id)]
                if not ids_in and not img_nodes:
                    img_nodes = [n for n in b_now["nodes"] if n["type"] == "image" and n.get("asset") and (n.get("meta") or {}).get("chain_id") == ctrl_id]
                if not img_nodes:
                    raise ValueError("序列合成步骤需要画布上已有图片卡")
                imgs_p = [str(store.resolve_asset_path(n["asset"])) for n in img_nodes[:12]]
                dur = float(s.get("duration") or 1.5)
                out_mp4 = adir / f"chain_concat_{uuid.uuid4().hex[:8]}.mp4"
                canvas_jobs.concat_images_to_video(imgs_p, [dur] * len(imgs_p), out_mp4, cancel_event=cancel_event, on_proc=on_proc)
                mp4_rel = store.rel_path(out_mp4)
                poster_rel = store.poster_for_video(mp4_rel)
                nd = _place_step_card("video", s_label, 420.0, 320.0, i, [prev_primary_id or ctrl_id], f"创作链·{i+1}·合成",
                                      asset=mp4_rel, poster=poster_rel, prompt_text=prompt,
                                      meta_extra={"duration": round(len(imgs_p) * dur, 2), "source_ids": [n["id"] for n in img_nodes[:12]]})
                new_ids.append(nd["id"])
                primary_id = nd["id"]

            elif stype == "generate_video":
                vprompt = str(s.get("prompt") or prompt).strip()
                ch_meta = {"key_ref": s.get("key_ref") or params.get("key_ref") or "",
                           "base_url": s.get("base_url") or params.get("video_base_url") or "https://ark.cn-beijing.volces.com/api/v3",
                           "model": s.get("model") or params.get("video_model") or ""}
                base_url, api_key, model = engine.resolve_channel(ch_meta, kind="video")
                first_bytes = None
                prev_n = engine._node_by_id(store.get_board(board_id), prev_primary_id)
                if prev_n and prev_n.get("type") == "image" and prev_n.get("asset"):
                    first_bytes = store.resolve_asset_path(prev_n["asset"]).read_bytes()
                mp4_b = canvas_jobs.generate_video_volc(
                    prompt=vprompt, base_url=base_url, api_key=api_key, model=model, first_frame=first_bytes,
                    duration=int(s.get("duration") or 5), ratio=str(s.get("ratio") or "16:9"),
                    progress_cb=lambda st: _progress(f"创作链 {i + 1}/{len(steps)}：视频生成 {st}"),
                    cancel_event=cancel_event,
                )
                out_mp4 = adir / f"chain_vid_{uuid.uuid4().hex[:8]}.mp4"
                out_mp4.write_bytes(mp4_b)
                mp4_rel = store.rel_path(out_mp4)
                nd = _place_step_card("video", s_label, 420.0, 310.0, i, [prev_primary_id or ctrl_id], f"创作链·{i+1}·AI视频",
                                      asset=mp4_rel, poster=store.poster_for_video(mp4_rel), prompt_text=vprompt,
                                      meta_extra={"model": model})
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
    store.set_task(board_id, ctrl_id, "done", f"创作链已完成（{len(steps)} 个步骤）", extra=task_extra)
    return {
        "summary": f"创作链已完成（{len(steps)} 个步骤，产出 {len(last_created_ids)} 张卡片）",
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
