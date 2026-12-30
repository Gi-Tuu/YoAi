"""YoAi 本体无限画布原生工具（canvas_query / canvas_action）。

与无限画布界面共用同一个 CanvasStore 单例与 CanvasEngine（同一把锁）：
- 界面点按钮能做的事，YoAi 在聊天里都能做；任何一边改了画布，另一边通过 canvas.changed 实时刷新；
- 密钥通过 key_ref（钥匙名称或 id）在运行时从钥匙库解析，明文永不进入对话与画布文件；
- 工具返回紧凑 JSON 摘要（不返回 base64 图片），需要查看文件时返回本地绝对路径。
"""
from __future__ import annotations

import json
from dataclasses import replace as _dc_replace
from pathlib import Path
from typing import Any

from yai_core import ToolGovernance, build_spec
from yai_core.governance import GateDecision

from yoai.canvas_engine import get_canvas_engine
from yoai.canvas_store import CanvasStore, get_canvas_store


def _dump(obj: Any, cap: int = 3800) -> str:
    s = json.dumps(obj, ensure_ascii=False, default=str)
    if len(s) <= cap:
        return s
    return s[: cap - 50] + f'..."(已截断，共 {len(s)} 字，可缩小 limit 或指定 node_id 查看)"'


def _summary_node(n: dict[str, Any]) -> dict[str, Any]:
    text_src = n.get("prompt") or n.get("text") or ""
    t = n.get("task") if isinstance(n.get("task"), dict) else None
    return {
        "id": n["id"], "type": n["type"], "title": n.get("title") or "",
        "brief": (text_src[:90] + "…") if len(text_src) > 90 else text_src,
        "x": n["x"], "y": n["y"], "w": n["w"], "h": n["h"],
        "has_media": bool(n.get("asset")),
        "task_status": t.get("status") if t else "",
    }


def canvas_query(scope: str = "nodes", board_id: str = "", node_id: str = "",
                 query: str = "", detail: bool = False, limit: int = 30) -> str:
    st = get_canvas_store()
    limit = min(60, max(1, int(limit or 30)))
    if scope == "boards":
        boards = st.list_boards()
        return _dump({"boards": boards, "total": len(boards)})
    if scope == "templates":
        from yoai.canvas_chain import list_templates
        return _dump({"templates": list_templates()}, cap=6000)
    b = st.get_board(board_id)
    bid = b["id"]
    if node_id:
        n = next((x for x in b["nodes"] if x["id"] == node_id), None)
        if not n:
            return _dump({"error": f"画布 {b['title']} 中找不到卡片 {node_id}"})
        edges_in = [e for e in b["edges"] if e["to"] == node_id]
        edges_out = [e for e in b["edges"] if e["from"] == node_id]
        out = dict(n)
        if n.get("asset"):
            out["asset_abs_path"] = str(st.resolve_asset_path(n["asset"]))
        out["incoming_from"] = [{"id": e["from"], "label": e.get("label")} for e in edges_in]
        out["outgoing_to"] = [{"id": e["to"], "label": e.get("label")} for e in edges_out]
        return _dump({"board_id": bid, "board_title": b["title"], "node": out}, cap=5200)

    ns = b["nodes"]
    if query:
        q = query.lower()
        ns = [n for n in ns if q in (n.get("title", "") + n.get("text", "") + n.get("prompt", "")).lower()]
    ns_sorted = sorted(ns, key=lambda x: (x.get("y", 0), x.get("x", 0)))[:limit]
    return _dump({
        "board_id": bid, "board_title": b["title"],
        "total_nodes": len(b["nodes"]), "returned": len(ns_sorted),
        "nodes": [_summary_node(n) for n in ns_sorted],
        "edges": [{"from": e["from"], "to": e["to"], "label": e.get("label")} for e in b["edges"][:120]],
    })


def _canvas_gate(arguments: dict[str, Any], subject: Any = None) -> GateDecision:
    args = arguments or {}
    act = str(args.get("action") or "")
    if act == "node_delete" and not str(args.get("node_id") or "").strip():
        return GateDecision(reject="node_delete 需要指定 node_id")
    if act == "node_delete":
        return GateDecision(
            require_approval=True, reason="删除画布卡片不可恢复",
            prompt=f"确定删除画布卡片「{args.get('node_id')}」吗？卡片上的连线也会一并移除。",
            risk="medium", target=str(args.get("node_id")),
        )
    return GateDecision()


def canvas_action(action: str, board_id: str = "", node_id: str = "", target_id: str = "",
                  title: str = "", text: str = "", prompt: str = "", kind: str = "image",
                  x: float | None = None, y: float | None = None, key_ref: str = "",
                  base_url: str = "", model: str = "", size: str = "",
                  ref_ids: list[str] | None = None, params_json: str = "", wait: bool = False) -> str:
    st = get_canvas_store()
    eng = get_canvas_engine()
    extra_params: dict[str, Any] = {}
    if params_json:
        try:
            parsed = json.loads(params_json)
            if isinstance(parsed, dict):
                extra_params = parsed
        except json.JSONDecodeError as e:
            return _dump({"ok": False, "error": f"params_json 不是合法 JSON：{e}"})

    # 解析目标画布（不传则默认第一块）
    b = st.get_board(board_id)
    bid = b["id"]

    def _next_pos(w: float, h: float) -> tuple[float, float]:
        if x is not None and y is not None:
            return float(x), float(y)
        ns = st.get_board(bid)["nodes"]
        nx = (max((n["x"] + n["w"] for n in ns), default=40.0) + 40.0) if ns else 80.0
        ny = min((n["y"] for n in ns), default=80.0)
        if nx > 2200:
            nx, ny = 80.0, max((n["y"] + n["h"] for n in ns), default=80.0) + 40
        return nx, ny

    if action == "board_create":
        info = st.create_board(title or "新画布")
        return _dump({"ok": True, "board": info})

    if action == "node_note":
        w, h = 320.0, 200.0
        nx, ny = _next_pos(w, h)
        node = {
            "id": f"n_{__import__('uuid').uuid4().hex[:10]}", "type": "note",
            "title": title or "便签", "text": text, "x": nx, "y": ny, "w": w, "h": h, "meta": {},
        }
        saved = st.upsert_node(bid, node)
        return _dump({"ok": True, "board_id": bid, "node": _summary_node(saved)})

    if action == "node_prompt":
        meta = {k: v for k, v in {"key_ref": key_ref, "base_url": base_url, "model": model, "size": size}.items() if v}
        meta.update(extra_params)
        ref_list = list(ref_ids or [])
        if target_id and target_id not in ref_list:
            ref_list.append(target_id)
        if ref_list:
            meta["ref_ids"] = ref_list
        w, h = (360.0, 260.0) if kind == "image" else (380.0, 280.0)
        nx, ny = _next_pos(w, h)
        node = {
            "id": f"n_{__import__('uuid').uuid4().hex[:10]}", "type": "prompt",
            "title": title or ("3D 建模" if kind == "model3d" else ("AI 视频" if kind == "video" else "AI 生图")),
            "prompt": prompt or text, "text": "",
            "x": nx, "y": ny, "w": w, "h": h,
            "meta": {"kind": kind, **meta},
        }
        saved = st.upsert_node(bid, node)
        for rid in ref_list:
            try:
                st.add_edge(bid, rid, saved["id"], label="参考图")
            except ValueError:
                pass
        return _dump({"ok": True, "board_id": bid, "node": _summary_node(saved)})

    if action == "node_import":
        # node_import：导入本地文件路径（params_json.path 或 text）
        fpath = str(extra_params.get("path") or text or "").strip()
        if not fpath:
            return _dump({"ok": False, "error": "node_import 需要本地文件路径（放 params_json.path 或 text）"})
        imp = None
        ext = Path(fpath).suffix.lower()
        nx, ny = _next_pos(360, 280)
        if ext in (".obj", ".stl"):
            res_c = eng.run_sync(bid, "convert3d", "", {"input_path": str(Path(fpath).resolve()), "formats": ["glb"]}, timeout=240.0)
            first_id = (res_c.get("created_ids") or [""])[0]
            saved = st.get_board(bid)["nodes"]
            saved = next((x for x in saved if x["id"] == first_id), saved[-1] if saved else None)
            return _dump({"ok": True, "board_id": bid, "node": _summary_node(saved) if saved else None, "converted": True})
        imp = st.import_file(bid, fpath)
        ntype = "video" if ext in (".mp4", ".webm", ".mov", ".mkv") else ("model3d" if ext in (".glb", ".gltf") else "image")
        node = {
            "id": f"n_{__import__('uuid').uuid4().hex[:10]}", "type": ntype,
            "title": title or Path(fpath).stem, "asset": imp["asset"], "poster": imp.get("poster"),
            "x": nx, "y": ny, "w": 360.0, "h": 280.0, "prompt": prompt,
            "meta": ({"glb": imp["asset"], "blend": ""} if ntype == "model3d" else {"source_path": str(Path(fpath).resolve())}),
        }
        saved = st.upsert_node(bid, node)
        return _dump({"ok": True, "board_id": bid, "node": _summary_node(saved)})

    if action == "node_update":
        if not node_id:
            return _dump({"ok": False, "error": "node_update 需要 node_id"})
        patch: dict[str, Any] = {}
        for k, v in (("title", title), ("text", text), ("prompt", prompt)):
            if v:
                patch[k] = v
        for k, v in (("x", x), ("y", y)):
            if v is not None:
                patch[k] = v
        if extra_params:
            patch["meta"] = extra_params
        saved = st.patch_node(bid, node_id, patch)
        return _dump({"ok": True, "node": _summary_node(saved)})

    if action == "node_move":
        targets = ref_ids or ([node_id] if node_id else [])
        for tid in targets:
            st.patch_node(bid, tid, {"x": x, "y": y})
        return _dump({"ok": True, "moved": targets})

    if action == "node_delete":
        st.remove_node(bid, node_id)
        return _dump({"ok": True, "deleted": node_id})

    if action == "node_connect":
        src = node_id
        dst = target_id
        e = st.add_edge(bid, src, dst, label=str(extra_params.get("label") or "参考"))
        return _dump({"ok": True, "edge": e})

    if action == "node_disconnect":
        removed = []
        for e in b["edges"]:
            if (e["from"] == node_id and (not target_id or e["to"] == target_id)):
                st.remove_edge(bid, e["id"])
                removed.append(e["id"])
        return _dump({"ok": True, "removed_edges": removed})

    if action == "task_cancel":
        if not node_id and not str(extra_params.get("job_id") or ""):
            return _dump({"ok": False, "error": "task_cancel 需要 node_id 或 params_json.job_id"})
        res = eng.cancel(board_id=bid, node_id=node_id, job_id=str(extra_params.get("job_id") or ""))
        return _dump(res)

    if action == "task_retry":
        if not node_id:
            return _dump({"ok": False, "error": "task_retry 需要 node_id"})
        try:
            res = eng.retry(bid, node_id, extra_params)
            return _dump({"ok": True, "result": res})
        except Exception as exc:  # noqa: BLE001
            return _dump({"ok": False, "error": str(exc)[:300]})

    action_map = {
        "run_image": "generate_image",
        "run_model3d": "model3d",
        "run_video": "generate_video",
        "run_concat": "concat_video",
        "run_extract_frame": "extract_frame",
        "run_turntable": "turntable3d",
        "run_convert3d": "convert3d",
        "run_chain": "run_chain",
    }
    if action in action_map:
        eng_action = action_map[action]
        run_params = dict(extra_params)
        if prompt:
            run_params["prompt"] = prompt
        if key_ref:
            run_params["key_ref"] = key_ref
        if base_url:
            run_params["base_url"] = base_url
        if model:
            run_params["model"] = model
        if size:
            run_params["size"] = size
        if ref_ids:
            run_params["ref_ids"] = ref_ids
        # run_chain 的 node_id 只能是链控制器卡；ref_ids 只是参考素材，绝不能拿参考图当控制器卡（否则会污染其 meta.kind）
        use_node = "" if eng_action == "run_chain" else (node_id or (ref_ids[0] if ref_ids else ""))
        try:
            if wait:
                res = eng.run_sync(bid, eng_action, use_node, run_params, timeout=360.0)
            else:
                if eng_action == "run_chain":
                    from yoai.canvas_chain import prepare_chain_start
                    ctrl_id, run_params = prepare_chain_start(eng, bid, node_id, run_params)
                    use_node = ctrl_id
                res = eng.run_async(bid, eng_action, use_node, run_params)
            created_summaries = []
            for cid in res.get("created_ids") or []:
                board_now = st.get_board(bid)
                cn = next((n for n in board_now["nodes"] if n["id"] == cid), None)
                if cn:
                    s = _summary_node(cn)
                    if cn.get("asset"):
                        s["asset_abs_path"] = str(st.resolve_asset_path(cn["asset"]))
                    created_summaries.append(s)
            return _dump({"ok": True, "board_id": bid, "board_title": b["title"], "result": {**res, "nodes": created_summaries}})
        except Exception as exc:  # noqa: BLE001
            return _dump({"ok": False, "error": str(exc)[:400]})

    return _dump({"ok": False, "error": f"不支持的 action：{action}"})


def canvas_tool_specs(root: str | Path | None = None, data_dir: Any = None,
                      project_root: Any = None) -> list[Any]:
    q = build_spec(canvas_query)
    a = build_spec(canvas_action)

    q_schema = dict(q.input_schema)
    qp = {k: dict(v) for k, v in (q_schema.get("properties") or {}).items()}
    qp["scope"]["description"] = "boards=列出所有画布；nodes=查看某画布中的卡片列表（默认 nodes）；templates=查看可一键运行的创作链模板目录"
    qp["board_id"]["description"] = "画布 id（留空默认当前第一块画布）"
    qp["node_id"]["description"] = "指定卡片 id 时返回该卡完整详情、素材文件绝对路径与上下游血缘"
    qp["query"]["description"] = "按标题/文本/提示词关键词过滤卡片"
    qp["limit"]["description"] = "最多返回多少张卡片摘要（默认 30）"
    q_schema["properties"] = qp
    q_schema["required"] = []

    a_schema = dict(a.input_schema)
    ap = {k: dict(v) for k, v in (a_schema.get("properties") or {}).items()}
    ap["action"]["description"] = (
        "board_create / node_note / node_prompt / node_import / node_update / node_move / node_delete / "
        "node_connect / node_disconnect / run_image / run_model3d / run_video / run_concat / run_extract_frame / "
        "run_turntable（3D 模型 360° 转盘 MP4）/ run_convert3d（导出 STL/OBJ 或转换导入模型）/ run_chain（多步创作链）/ "
        "task_cancel（取消卡片上正在跑或排队的任务）/ task_retry（按上次参数重试失败或已取消任务）"
    )
    ap["kind"]["description"] = "node_prompt 的任务类型：image（生图）/ video（生视频）/ model3d（3D 建模）"
    ap["params_json"]["description"] = (
        "附加参数 JSON。model3d 可传 spec.parts（shape: box/cylinder/sphere/cone/torus/lathe/curve/extrude/text，"
        "另有 location/rotation_deg/scale/color/bevel/modifiers，挖孔 op='subtract'+target），不传 spec 时按 prompt 自动拼装；"
        "run_turntable/run_convert3d 传 node_ids 或 target 卡 node_id，run_convert3d 另支持 formats:[stl,obj] 或 asset 导入模型；"
        "run_chain 传 prompt 与可选 template（auto=智能选链；或 concept_variations/idea_to_3d_turntable/refine_and_3d_turntable/"
        "poster_pack/storyboard_video/refine_pack/image_to_video/product_ad_clip）或自定义 steps 数组（支持 image/edit_image/model3d/"
        "turntable3d/generate_video/storyboard/concat_video 步骤）；用 ref_ids 传入参考图卡片 id（会自动连线且不会被当作控制器卡）；"
        "可选 style 统一整套生图/分镜的画风关键词；"
        "run_concat 传 node_ids；run_extract_frame 传 at_sec；node_import 传 path"
    )
    ap["key_ref"]["description"] = "钥匙库中的钥匙名称或 id（生图/视频 API 密钥引用，明文绝不进对话；不填时自动优先用钥匙库魔搭免费生图钥匙）"
    ap["base_url"]["description"] = "可选：覆盖默认生图/视频接口地址（如火山 https://ark.cn-beijing.volces.com/api/v3）"
    ap["model"]["description"] = "可选：覆盖默认模型名（如 Qwen/Qwen-Image-2.1、Tongyi-MAI/Z-Image-Turbo、doubao-seedream-* 等）"
    ap["ref_ids"]["description"] = "参考图卡片 id 列表：会自动连线作为参考/首帧输入"
    ap["wait"]["description"] = "默认 False 后台异步执行（画布卡片会实时转圈显示进度）；True 则等待完成后直接返回新卡片路径"
    a_schema["properties"] = ap
    a_schema["required"] = ["action"]

    q_spec = _dc_replace(
        q,
        description=(
            "查询 YoAi 原生无限画布（创作画布）里的画布与卡片：图片、AI 生图任务、视频、3D 模型、便签、序列成片，"
            "以及它们之间的参考与派生连线关系。想读卡片详情或素材文件路径时用 node_id 指定单卡。"
        ),
        input_schema=q_schema,
        governance=ToolGovernance(timeout_ms=30000),
    )
    a_spec = _dc_replace(
        a,
        description=(
            "在 YoAi 原生无限画布上直接创作和操作（与用户界面实时同步）：新建便签/生图/建模任务卡、导入本地图片视频模型文件、"
            "连参考线、派生生图（OpenAI 兼容接口，连线自动带入参考图）、本机 Blender 无头建模出 3D 模型卡（自动渲染预览与 GLB）、"
            "云端视频生成、FFmpeg 图片序列拼接视频、视频抽帧回画布。密钥一律通过 key_ref 引用钥匙库。"
        ),
        input_schema=a_schema,
        governance=ToolGovernance(gate=_canvas_gate, timeout_ms=390000),
    )
    return [q_spec, a_spec]
