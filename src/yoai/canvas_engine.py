"""无限画布共享任务引擎（canvas_engine）。

界面按钮（runtime_canvas）与 YoAi 本体工具（tools_canvas）调用同一实例：
- 后台线程执行任务（生图 / 建模 / 视频生成 / FFmpeg 拼接 / 抽帧），不阻塞聊天与 UI；
- 参考图连线即输入：连入 prompt 卡的 image 卡自动作为参考图；
- 新结果卡自动防重叠摆位，并自动连好「来源 → 结果」血缘线；
- 钥匙只通过 key_ref 在运行时从 WorkbenchStore 解析，明文不写画布文件。
"""
from __future__ import annotations

import json
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from yoai import canvas_jobs
from yoai.canvas_store import CanvasStore, get_canvas_store

_ENGINE_SINGLETON: "CanvasEngine | None" = None
_ENGINE_LOCK = threading.Lock()

DEFAULT_MODELSCOPE_BASE = "https://api-inference.modelscope.cn/v1"
DEFAULT_MODELSCOPE_MODEL = "Qwen/Qwen-Image"


def _rect_overlap(a: dict[str, Any], b: dict[str, Any], pad: float = 24.0) -> bool:
    return not (
        a["x"] + a["w"] + pad < b["x"]
        or b["x"] + b["w"] + pad < a["x"]
        or a["y"] + a["h"] + pad < b["y"]
        or b["y"] + b["h"] + pad < a["y"]
    )


def find_free_spot(existing: list[dict[str, Any]], x: float, y: float, w: float, h: float) -> tuple[float, float]:
    """自动错开已有卡片，避免生成的新卡互相叠在一起。"""
    cand = {"x": x, "y": y, "w": w, "h": h}
    for _ in range(80):
        hit = next((o for o in existing if _rect_overlap(cand, o)), None)
        if hit is None:
            return round(cand["x"], 1), round(cand["y"], 1)
        # 优先向下排，若偏移过远则向右换一列
        if cand["y"] - y > h * 2.2:
            cand["x"] += w * 0.45
            cand["y"] = y
        else:
            cand["y"] = hit["y"] + hit["h"] + 24
    return round(x, 1), round(y, 1)


class CanvasEngine:
    def __init__(self, store: CanvasStore | None = None) -> None:
        self.store = store or get_canvas_store()
        self._lock = threading.RLock()
        self._running_nodes: set[tuple[str, str]] = set()
        self._threads: list[threading.Thread] = []

    # ------------------------------------------------------------------
    # 钥匙与渠道解析
    # ------------------------------------------------------------------
    def _wb_store(self):
        from yoai.workbench_store import get_workbench_store
        return get_workbench_store()

    def _key_options(self) -> list[dict[str, Any]]:
        """给前端下拉框用的钥匙选项（绝无明文 key）。"""
        out = []
        for k in self._wb_store().keys_list(reveal=False):
            out.append({
                "id": str(k.get("id") or ""),
                "name": str(k.get("name") or ""),
                "service": str(k.get("service") or ""),
            })
        return out

    def resolve_channel(self, meta: dict[str, Any], kind: str = "image") -> tuple[str, str, str]:
        """根据卡片 meta 解析 (base_url, api_key, model)。

        meta 可传 key_ref（钥匙名称或 id）、base_url、model。
        未指定 key_ref 时：优先找名字含「魔搭」的免费生图钥匙（ModelScope 免费额度），
        其次找名字含「生图」的钥匙，再次尝试当前模型档案的 key/base_url。
        """
        wb = self._wb_store()
        meta = meta or {}
        key_ref = str(meta.get("key_ref") or "").strip()
        base_url = str(meta.get("base_url") or "").strip()
        model = str(meta.get("model") or "").strip()
        note = ""

        if key_ref:
            hit = wb.resolve_key(key_ref)
            api_key = str(hit.get("key") or "")
            note = str(hit.get("note") or "")
            if not base_url:
                urls = re.findall(r"https?://[^\s\"'<>，。,）)]+", note)
                base_url = urls[0] if urls else ""
            if not model:
                m = re.search(r"(?:model|模型)\s*[:=：]?\s*([A-Za-z0-9_.\-/]+)", note)
                if m:
                    model = m.group(1)
        else:
            keys = wb.keys_list(reveal=False)
            # 1) 优先魔搭免费渠道（有默认 base 与模型）
            ms = next((k for k in keys if "魔搭" in str(k.get("name", ""))), None)
            image_named = next((k for k in keys if "生图" in str(k.get("name", ""))), None)
            chosen = None
            if kind == "image" and not base_url:
                chosen = ms or image_named
            if chosen:
                api_key = str(wb.resolve_key("", key_id=str(chosen["id"])).get("key") or "")
                note = str(chosen.get("note") or "")
                if not base_url:
                    urls = re.findall(r"https?://[^\s\"'<>，。,）)]+", note)
                    base_url = urls[0] if urls else (DEFAULT_MODELSCOPE_BASE if ms else "")
                if not model:
                    model = DEFAULT_MODELSCOPE_MODEL if (ms and "modelscope" in base_url) else ""
            else:
                # 兜底：用当前模型配置的 api_key 与 base_url（很多中转站同一 key 下有生图模型）
                from yoai.model_config import ModelConfig
                data = ModelConfig(wb.app_data_dir).load()
                provs = data.get("providers") or []
                act_id = data.get("active_id")
                act = next((p for p in provs if p.get("id") == act_id), provs[0] if provs else {})
                api_key = str(act.get("api_key") or "")
                if not base_url:
                    base_url = str(act.get("base_url") or "")
        # 如果用户没给 model 但 base 指向 modelscope，补默认模型
        if not model and "modelscope" in base_url and kind == "image":
            model = DEFAULT_MODELSCOPE_MODEL
        return base_url, api_key, model

    # ------------------------------------------------------------------
    # 辅助：取参考图与摆位
    # ------------------------------------------------------------------
    def _node_by_id(self, board: dict[str, Any], node_id: str) -> dict[str, Any] | None:
        return next((n for n in board["nodes"] if n["id"] == node_id), None)

    def _incoming_images(self, board: dict[str, Any], node_id: str) -> list[dict[str, Any]]:
        incoming_ids = [e["from"] for e in board["edges"] if e["to"] == node_id]
        return [n for n in board["nodes"] if n["id"] in incoming_ids and n["type"] == "image" and n.get("asset")]

    def _collect_ref_bytes(self, board: dict[str, Any], ref_ids: list[str]) -> list[bytes]:
        out: list[bytes] = []
        for rid in ref_ids[:6]:
            n = self._node_by_id(board, rid)
            if n and n.get("asset"):
                p = self.store.resolve_asset_path(n["asset"])
                if p.is_file() and p.stat().st_size < 30 * 1024 * 1024:
                    out.append(p.read_bytes())
        return out

    def _new_node(self, ntype: str, title: str, x: float, y: float, w: float, h: float,
                  **extra: Any) -> dict[str, Any]:
        node = {
            "id": f"n_{uuid.uuid4().hex[:10]}",
            "type": ntype, "title": title[:120],
            "text": str(extra.get("text") or ""),
            "prompt": str(extra.get("prompt") or ""),
            "x": x, "y": y, "w": w, "h": h,
            "asset": extra.get("asset"), "poster": extra.get("poster"),
            "meta": extra.get("meta") if isinstance(extra.get("meta"), dict) else {},
            "task": extra.get("task"),
        }
        return node

    def _place_and_link(self, board_id: str, source_ids: list[str], node: dict[str, Any], label: str = "") -> dict[str, Any]:
        b = self.store.get_board(board_id)
        anchor = next((n for n in b["nodes"] if n["id"] in source_ids), None)
        if anchor:
            x0 = anchor["x"] + anchor["w"] + 56
            y0 = anchor["y"]
        else:
            x0, y0 = 80.0, 80.0
        nx, ny = find_free_spot(b["nodes"], x0, y0, node["w"], node["h"])
        node["x"], node["y"] = nx, ny
        saved = self.store.upsert_node(board_id, node)
        for sid in source_ids:
            try:
                self.store.add_edge(board_id, sid, saved["id"], label=label)
            except ValueError:
                pass
        return saved

    # ------------------------------------------------------------------
    # 任务调度
    # ------------------------------------------------------------------
    def run_async(self, board_id: str, action: str, node_id: str = "", params: dict[str, Any] | None = None) -> dict[str, Any]:
        params = dict(params or {})
        bid = self.store.get_board(board_id)["id"]
        with self._lock:
            if node_id and (bid, node_id) in self._running_nodes:
                return {"started": False, "message": "该卡片已有任务正在运行，请稍候"}
            if node_id:
                self._running_nodes.add((bid, node_id))
            if node_id:
                self.store.set_task(bid, node_id, "running", "任务已启动…")

        def _worker() -> None:
            try:
                res = self._execute(bid, action, node_id, params)
                if node_id:
                    self.store.set_task(bid, node_id, "done", str(res.get("summary") or "已完成"))
            except Exception as exc:  # noqa: BLE001
                msg = str(exc) or type(exc).__name__
                if node_id:
                    self.store.set_task(bid, node_id, "error", msg[:280])
            finally:
                with self._lock:
                    self._running_nodes.discard((bid, node_id))

        t = threading.Thread(target=_worker, name=f"yoai-canvas-{action}", daemon=True)
        with self._lock:
            self._threads.append(t)
            self._threads = [x for x in self._threads if x.is_alive() or x is t]
        t.start()
        return {"started": True, "board_id": bid, "node_id": node_id, "action": action}

    def run_sync(self, board_id: str, action: str, node_id: str = "", params: dict[str, Any] | None = None,
                 timeout: float = 300.0) -> dict[str, Any]:
        """同步执行（供智能体工具 wait=True 或内部直接调用），返回产出卡片摘要。"""
        bid = self.store.get_board(board_id)["id"]
        if node_id:
            self.store.set_task(bid, node_id, "running", "执行中…")
        try:
            result = self._execute(bid, action, node_id, dict(params or {}))
            if node_id:
                self.store.set_task(bid, node_id, "done", result.get("summary") or "已完成")
            return result
        except Exception as exc:
            if node_id:
                self.store.set_task(bid, node_id, "error", str(exc)[:280])
            raise

    # ------------------------------------------------------------------
    # 具体任务实现
    # ------------------------------------------------------------------
    def _execute(self, board_id: str, action: str, node_id: str, params: dict[str, Any]) -> dict[str, Any]:
        board = self.store.get_board(board_id)
        src = self._node_by_id(board, node_id) if node_id else None

        if action == "generate_image":
            meta = dict(src.get("meta") or {}) if src else {}
            meta.update({k: v for k, v in params.items() if v not in (None, "") and k not in ("prompt", "ref_ids")})
            prompt = str(params.get("prompt") or (src.get("prompt") if src else "") or (src.get("text") if src else "") or "").strip()
            if not prompt:
                raise ValueError("请填写生图提示词")
            base_url, api_key, model = self.resolve_channel(meta, kind="image")
            if not model:
                model = DEFAULT_MODELSCOPE_MODEL if "modelscope" in base_url else "gpt-image-1"
            if not base_url:
                raise ValueError("未确定生图接口 Base URL，请在卡片里填写接口地址或选择带接口备注的钥匙")
            ref_ids = [str(x) for x in (params.get("ref_ids") or meta.get("ref_ids") or [])]
            # 连线即输入：所有连入源 prompt 卡的图片卡也作为参考图
            for im_node in self._incoming_images(board, node_id):
                if im_node["id"] not in ref_ids:
                    ref_ids.append(im_node["id"])
            ref_bytes = self._collect_ref_bytes(board, ref_ids)
            extra = meta.get("extra") if isinstance(meta.get("extra"), dict) else None
            images = canvas_jobs.generate_images(
                prompt=prompt, base_url=base_url, api_key=api_key, model=model,
                size=str(meta.get("size") or ""), ref_images=ref_bytes, extra=extra,
            )
            adir = self.store.asset_dir(board_id)
            b = self.store.get_board(board_id)
            created_ids = []
            anchor_ids = ([node_id] if src else []) + ref_ids
            label = "参考改图" if ref_bytes else "生图"
            for i, raw in enumerate(images):
                fname = f"gen_{int(time.time())}_{uuid.uuid4().hex[:6]}.png"
                imp = self.store.import_bytes(board_id, raw, filename=fname)
                w0, h0 = imp.get("width") or 1024, imp.get("height") or 1024
                card_w = 360.0
                card_h = round(card_w * min(1.5, max(0.66, h0 / max(1, w0)))) + 92.0
                nx, ny = find_free_spot(
                    [n for n in b["nodes"] if n["id"] not in created_ids],
                    (src["x"] + src["w"] + 56) if src else (120 + i * 380),
                    (src["y"] + i * 30) if src else (120 + i * 30),
                    card_w, card_h,
                )
                out_node = self._new_node(
                    "image", f"生图 · {model.split('/')[-1][:18]}", nx, ny, card_w, card_h,
                    asset=imp["asset"], poster=imp.get("poster"), prompt=prompt,
                    meta={"prompt": prompt, "model": model, "base_url": base_url, "size": meta.get("size") or "",
                          "ref_ids": ref_ids, "width": w0, "height": h0},
                    task={"status": "done", "message": "已生成", "started_at": int(time.time()), "updated_at": int(time.time())},
                )
                saved = self.store.upsert_node(board_id, out_node)
                created_ids.append(saved["id"])
                # 血缘：prompt/源卡 → 新图卡，以及每张参考图 → 新图卡
                link_from = list(dict.fromkeys(([node_id] if src and src["type"] == "prompt" else []) + ref_ids))
                if not link_from and src:
                    link_from = [src["id"]]
                for fid in link_from:
                    self.store.add_edge(board_id, fid, saved["id"], label=label)
                b = self.store.get_board(board_id)
            return {"summary": f"生成 {len(created_ids)} 张图片", "created_ids": created_ids, "model": model}

        if action == "model3d":
            spec = params.get("spec") if isinstance(params.get("spec"), dict) else None
            if spec is None and src:
                spec = src.get("meta", {}).get("spec") if isinstance(src.get("meta"), dict) else None
            if spec is None:
                raw_json = params.get("params_json") or (src.get("text") if src and src["type"] == "note" else "") or (src.get("meta", {}).get("spec_json") if src else "") or ""
                if isinstance(raw_json, str) and raw_json.strip():
                    try:
                        spec = json.loads(raw_json)
                    except json.JSONDecodeError as e:
                        raise ValueError(f"建模参数不是合法 JSON：{e}") from None
            if not isinstance(spec, dict):
                # 默认兜底一个小示例模型，方便空卡直接点「建模」也能立刻看到效果
                spec = {
                    "name": params.get("title") or (src.get("title") if src else "示例模型") or "示例模型",
                    "parts": [
                        {"shape": "box", "size": [3.2, 3.2, 0.4], "location": [0, 0, 0.2], "bevel": 0.06, "color": [0.24, 0.28, 0.36]},
                        {"shape": "cylinder", "radius": 0.9, "depth": 1.8, "location": [0, 0, 1.3], "bevel": 0.05, "color": [0.86, 0.46, 0.2]},
                        {"shape": "sphere", "radius": 0.8, "location": [0, 0, 2.7], "color": [0.3, 0.62, 0.88]},
                    ],
                }
            adir = self.store.asset_dir(board_id)
            run_spec = dict(spec)
            run_spec["_dest_dir"] = str(adir)
            prompt_label = str(params.get("prompt") or spec.get("name") or (src.get("prompt") if src else "") or "3D 模型")
            copied = canvas_jobs.run_blender_scene(run_spec, timeout=float(params.get("timeout") or 240.0))
            canvas_jobs.cleanup_temp_dir(copied.get("work_dir") or "", str(adir))
            glb_rel = self.store.rel_path(copied["glb"]) if copied.get("glb") else None
            renders = copied.get("renders") or []
            thumbs = [self.store._make_image_thumb(self.store.rel_path(r)) for r in renders]
            thumbs = [t for t in thumbs if t]
            iso_rel = self.store.rel_path(renders[0]) if renders else None
            card_w, card_h = 380.0, 360.0
            out_node = self._new_node(
                "model3d", prompt_label[:28] or "3D 模型", 0, 0, card_w, card_h,
                asset=glb_rel, poster=thumbs[0] if thumbs else None,
                prompt=prompt_label,
                meta={
                    "spec": {k: v for k, v in spec.items() if k != "_dest_dir"},
                    "glb": glb_rel,
                    "blend": self.store.rel_path(copied["blend"]) if copied.get("blend") else "",
                    "renders": [self.store.rel_path(r) for r in renders],
                    "preview_thumbs": thumbs,
                    "bbox_size": (copied.get("report") or {}).get("bbox_size"),
                    "parts": (copied.get("report") or {}).get("parts"),
                    "warnings": (copied.get("report") or {}).get("warnings") or [],
                    "view_index": 0,
                },
                task={"status": "done", "message": "建模完成", "started_at": int(time.time()), "updated_at": int(time.time())},
            )
            saved = self._place_and_link(board_id, [node_id] if src else [], out_node, label="3D 建模")
            return {"summary": f"完成 3D 建模（{saved['meta']['parts']} 个部件，含 {len(thumbs)} 视角预览）", "created_ids": [saved["id"]]}

        if action == "concat_video":
            ids = [str(x) for x in (params.get("node_ids") or [])]
            b = self.store.get_board(board_id)
            nodes = [n for n in b["nodes"] if n["id"] in ids] if ids else []
            if not nodes and src:
                # 取连入 src 或 src 连出的图片卡
                related_ids = {e["from"] for e in b["edges"] if e["to"] == src["id"]} | {e["to"] for e in b["edges"] if e["from"] == src["id"]}
                nodes = [n for n in b["nodes"] if n["id"] in related_ids and n["type"] == "image"]
            nodes = [n for n in nodes if n["type"] == "image" and n.get("asset")]
            if not nodes:
                raise ValueError("拼接视频需要先选择至少 1 张图片卡（把图片连线到拼接卡，或指定 node_ids）")
            imgs = [self.store.resolve_asset_path(n["asset"]) for n in nodes]
            dur = float(params.get("duration") or (src.get("meta", {}).get("duration") if src and isinstance(src.get("meta"), dict) else 2.0) or 2.0)
            adir = self.store.asset_dir(board_id)
            out_mp4 = adir / f"seq_{uuid.uuid4().hex[:10]}.mp4"
            canvas_jobs.concat_images_to_video(imgs, [dur] * len(imgs), out_mp4)
            mp4_rel = self.store.rel_path(out_mp4)
            poster_rel = self.store.poster_for_video(mp4_rel, at_sec=0.0)
            out_node = self._new_node(
                "video", f"序列成片（{len(imgs)} 张 × {dur:g}s）", 0, 0, 420.0, 310.0,
                asset=mp4_rel, poster=poster_rel, prompt=str(params.get("prompt") or "图片序列合成"),
                meta={"duration": round(len(imgs) * dur, 2), "source_ids": [n["id"] for n in nodes]},
            )
            saved = self._place_and_link(board_id, ([node_id] if src else []) or [n["id"] for n in nodes], out_node, label="序列合成")
            # 额外把每张来源图片连到成片上（血缘可追溯）
            for n in nodes:
                try:
                    self.store.add_edge(board_id, n["id"], saved["id"], label="素材")
                except ValueError:
                    pass
            return {"summary": f"已合成 {len(imgs)} 段素材为 {out_node['meta']['duration']:g}s 视频", "created_ids": [saved["id"]]}

        if action == "extract_frame":
            if not src or src["type"] != "video" or not src.get("asset"):
                raise ValueError("请对视频卡执行截取当前帧")
            at_sec = float(params.get("at_sec") or 0.0)
            adir = self.store.asset_dir(board_id)
            tmp_png = adir / f"frame_{uuid.uuid4().hex[:8]}.png"
            canvas_jobs.extract_video_frame(self.store.resolve_asset_path(src["asset"]), tmp_png, at_sec=at_sec)
            imp_rel = self.store.rel_path(tmp_png)
            thumb = self.store._make_image_thumb(imp_rel)
            out_node = self._new_node(
                "image", f"视频截帧 · {at_sec:.1f}s", 0, 0, 360.0, 280.0,
                asset=imp_rel, poster=thumb, prompt=src.get("prompt") or "",
                meta={"source_video": src["id"], "at_sec": round(at_sec, 2)},
            )
            saved = self._place_and_link(board_id, [src["id"]], out_node, label="截帧")
            return {"summary": "已从视频截取当前帧", "created_ids": [saved["id"]]}

        if action == "generate_video":
            meta = dict(src.get("meta") or {}) if src else {}
            meta.update({k: v for k, v in params.items() if v not in (None, "") and k != "ref_ids"})
            prompt = str(params.get("prompt") or (src.get("prompt") if src else "") or "").strip()
            if not prompt:
                raise ValueError("请填写视频生成提示词")
            base_url, api_key, model = self.resolve_channel(meta, kind="video")
            if not base_url or not model:
                raise ValueError("请填写视频接口 Base URL、模型名（如火山 Seedance 模型 ID）并选择对应钥匙")
            ref_ids = [str(x) for x in (params.get("ref_ids") or meta.get("ref_ids") or [])]
            if src and src["type"] == "image" and src["id"] not in ref_ids:
                ref_ids.insert(0, src["id"])
            for im_node in self._incoming_images(board, node_id):
                if im_node["id"] not in ref_ids:
                    ref_ids.append(im_node["id"])
            first_bytes = None
            if ref_ids:
                first_node = self._node_by_id(board, ref_ids[0])
                if first_node and first_node.get("asset"):
                    first_bytes = self.store.resolve_asset_path(first_node["asset"]).read_bytes()

            def _prog(st: str) -> None:
                if node_id:
                    self.store.set_task(board_id, node_id, "running", f"视频生成中：{st}")

            mp4 = canvas_jobs.generate_video_volc(
                prompt=prompt, base_url=base_url, api_key=api_key, model=model,
                first_frame=first_bytes, duration=int(meta.get("duration") or 5),
                ratio=str(meta.get("ratio") or "16:9"), progress_cb=_prog,
            )
            adir = self.store.asset_dir(board_id)
            out_mp4 = adir / f"vid_{uuid.uuid4().hex[:10]}.mp4"
            out_mp4.write_bytes(mp4)
            mp4_rel = self.store.rel_path(out_mp4)
            poster_rel = self.store.poster_for_video(mp4_rel)
            out_node = self._new_node(
                "video", f"AI 视频 · {model[:20]}", 0, 0, 420.0, 300.0,
                asset=mp4_rel, poster=poster_rel, prompt=prompt,
                meta={"prompt": prompt, "model": model, "base_url": base_url, "ref_ids": ref_ids},
            )
            link_from = ([node_id] if src and src["type"] == "prompt" else []) + ref_ids
            if not link_from and src:
                link_from = [src["id"]]
            saved = self._place_and_link(board_id, list(dict.fromkeys(link_from)), out_node, label="生视频")
            return {"summary": "视频生成完成", "created_ids": [saved["id"]]}

        raise ValueError(f"不支持的画布动作：{action}")


def get_canvas_engine() -> CanvasEngine:
    global _ENGINE_SINGLETON
    with _ENGINE_LOCK:
        if _ENGINE_SINGLETON is None:
            _ENGINE_SINGLETON = CanvasEngine(get_canvas_store())
        return _ENGINE_SINGLETON
