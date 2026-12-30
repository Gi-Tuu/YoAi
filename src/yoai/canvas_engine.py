"""无限画布共享任务引擎（canvas_engine）。

界面按钮（runtime_canvas）与 YoAi 本体工具（tools_canvas）调用同一实例：
- 后台线程执行任务（生图 / 建模 / 视频生成 / FFmpeg 拼接 / 抽帧），不阻塞聊天与 UI；
- 参考图连线即输入：连入 prompt 卡的 image 卡自动作为参考图；
- 新结果卡自动防重叠摆位，并自动连好「来源 → 结果」血缘线；
- 钥匙只通过 key_ref 在运行时从 WorkbenchStore 解析，明文不写画布文件。
"""
from __future__ import annotations

import collections
import json
import os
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
DEFAULT_MODELSCOPE_MODEL = "Qwen/Qwen-Image-2.1"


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
        self._cv = threading.Condition(self._lock)
        self._running_nodes: set[tuple[str, str]] = set()
        self._max_concurrent = max(1, min(8, int(os.environ.get("YOAI_CANVAS_MAX_CONCURRENT", "3") or 3)))
        self._exec_sem = threading.BoundedSemaphore(self._max_concurrent)
        self._pending: collections.deque[str] = collections.deque()
        self._jobs: dict[str, dict[str, Any]] = {}
        self._workers_started = False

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
            elif kind == "video":
                # 视频任务优先匹配钥匙库里的火山/Ark/Seedance/视频钥匙，避免拿聊天模型的 key 去调火山
                def _is_video_key(k: dict[str, Any]) -> bool:
                    blob = f"{k.get('name', '')} {k.get('service', '')} {k.get('note', '')}".lower()
                    return any(t in blob for t in ("火山", "volces", "ark.cn", "seedance", "视频")) and not ("modelscope" in blob)

                chosen = next((k for k in keys if _is_video_key(k)), None)
            if chosen:
                api_key = str(wb.resolve_key("", key_id=str(chosen["id"])).get("key") or "")
                note = str(chosen.get("note") or "")
                if not base_url:
                    urls = re.findall(r"https?://[^\s\"'<>，。,）)]+", note)
                    if urls:
                        base_url = urls[0]
                    elif kind == "video":
                        base_url = "https://ark.cn-beijing.volces.com/api/v3"
                    else:
                        base_url = DEFAULT_MODELSCOPE_BASE if ms else ""
                if not model:
                    if kind == "video":
                        m = re.search(r"(?:model|模型)\s*[:=：]?\s*([A-Za-z0-9_.\-/]+)", note)
                        model = m.group(1) if m else ""
                    else:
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
    # 任务调度（有界并发队列 + 取消 + 重试）
    # ------------------------------------------------------------------
    def _ensure_workers_locked(self) -> None:
        if self._workers_started:
            return
        self._workers_started = True
        for i in range(self._max_concurrent):
            t = threading.Thread(target=self._worker_loop, name=f"yoai-canvas-worker-{i}", daemon=True)
            t.start()

    def _worker_loop(self) -> None:
        while True:
            with self._cv:
                while not self._pending:
                    self._cv.wait(timeout=5.0)
                jid = self._pending.popleft()
                job = self._jobs.get(jid)
                if not job or job.get("status") != "queued":
                    continue
                job["status"] = "running"
                self._update_queued_positions_locked()
            self._execute_job(job)

    def _update_queued_positions_locked(self) -> None:
        for idx, qid in enumerate(list(self._pending)):
            j = self._jobs.get(qid)
            if j and j.get("status") == "queued" and j.get("node_id"):
                self.store.set_task(
                    j["board_id"], j["node_id"], "queued",
                    f"排队中（第 {idx + 1} 位，前面还有任务在跑）…",
                    extra={"job_id": qid, "action": j["action"], "params": j["params"]},
                )

    def _register_proc(self, job_id: str, proc: Any) -> None:
        with self._lock:
            j = self._jobs.get(job_id)
            if j is not None:
                j["procs"].add(proc)

    def _execute_job(self, job: dict[str, Any]) -> None:
        bid, nid, jid, act = job["board_id"], job["node_id"], job["job_id"], job["action"]
        extra = {"job_id": jid, "action": act, "params": job["params"]}
        try:
            canvas_jobs.check_cancel(job["cancel_event"])
            with self._exec_sem:
                canvas_jobs.check_cancel(job["cancel_event"])
                res = self._execute(bid, act, nid, dict(job["params"]), job_id=jid, cancel_event=job["cancel_event"])
            canvas_jobs.check_cancel(job["cancel_event"])
            job["status"] = "done"
            if nid:
                self.store.set_task(bid, nid, "done", str(res.get("summary") or "已完成"), extra=extra)
        except canvas_jobs.CanvasTaskCancelled:
            job["status"] = "cancelled"
            if nid:
                self.store.set_task(bid, nid, "cancelled", "已取消", extra=extra)
        except Exception as exc:  # noqa: BLE001
            msg = str(exc) or type(exc).__name__
            if job["cancel_event"].is_set():
                job["status"] = "cancelled"
                if nid:
                    self.store.set_task(bid, nid, "cancelled", "已取消", extra=extra)
            else:
                job["status"] = "error"
                if nid:
                    self.store.set_task(bid, nid, "error", msg[:280], extra=extra)
        finally:
            with self._lock:
                if nid:
                    self._running_nodes.discard((bid, nid))

    def run_async(self, board_id: str, action: str, node_id: str = "", params: dict[str, Any] | None = None) -> dict[str, Any]:
        params = dict(params or {})
        bid = self.store.get_board(board_id)["id"]
        jid = f"job_{uuid.uuid4().hex[:10]}"
        extra = {"job_id": jid, "action": action, "params": params}
        with self._cv:
            if node_id and (bid, node_id) in self._running_nodes:
                return {"started": False, "job_id": "", "message": "该卡片已有任务正在运行或排队，可先取消或等它完成"}
            self._ensure_workers_locked()
            if node_id:
                self._running_nodes.add((bid, node_id))
            self._jobs[jid] = {
                "job_id": jid, "board_id": bid, "node_id": node_id, "action": action,
                "params": params, "cancel_event": threading.Event(), "procs": set(),
                "status": "queued", "created_at": time.time(),
            }
            self._pending.append(jid)
            pos = sum(1 for j in self._jobs.values() if j.get("status") == "queued")
            if node_id:
                self.store.set_task(bid, node_id, "queued", f"已加入队列（排队中，第 {pos} 位）…", extra=extra)
            else:
                # 无源卡任务也立即标记为 running，避免前端无反馈
                pass
            self._cv.notify()
        self._cleanup_old_jobs()
        return {"started": True, "job_id": jid, "status": "queued", "board_id": bid, "node_id": node_id, "action": action, "queue_position": pos}

    def _cleanup_old_jobs(self) -> None:
        with self._lock:
            if len(self._jobs) < 200:
                return
            now = time.time()
            stale = [k for k, j in self._jobs.items()
                     if j.get("status") in ("done", "error", "cancelled") and now - j.get("created_at", now) > 3600]
            for k in stale[:100]:
                self._jobs.pop(k, None)

    def run_sync(self, board_id: str, action: str, node_id: str = "", params: dict[str, Any] | None = None,
                 timeout: float = 300.0) -> dict[str, Any]:
        """同步执行（供智能体工具 wait=True 或内部直接调用），同样计入全局并发与取消管理。"""
        params = dict(params or {})
        bid = self.store.get_board(board_id)["id"]
        jid = f"job_{uuid.uuid4().hex[:10]}"
        job = {
            "job_id": jid, "board_id": bid, "node_id": node_id, "action": action,
            "params": params, "cancel_event": threading.Event(), "procs": set(),
            "status": "running", "created_at": time.time(),
        }
        extra = {"job_id": jid, "action": action, "params": params}
        with self._lock:
            if node_id and (bid, node_id) in self._running_nodes:
                raise RuntimeError("该卡片已有任务正在运行，请稍候")
            if node_id:
                self._running_nodes.add((bid, node_id))
            self._jobs[jid] = job
        if node_id:
            self.store.set_task(bid, node_id, "running", "执行中…", extra=extra)
        try:
            with self._exec_sem:
                result = self._execute(bid, action, node_id, params, job_id=jid, cancel_event=job["cancel_event"])
            canvas_jobs.check_cancel(job["cancel_event"])
            job["status"] = "done"
            if node_id:
                self.store.set_task(bid, node_id, "done", result.get("summary") or "已完成", extra=extra)
            return result
        except canvas_jobs.CanvasTaskCancelled:
            job["status"] = "cancelled"
            if node_id:
                self.store.set_task(bid, node_id, "cancelled", "已取消", extra=extra)
            raise
        except Exception as exc:
            job["status"] = "cancelled" if job["cancel_event"].is_set() else "error"
            if node_id:
                if job["cancel_event"].is_set():
                    self.store.set_task(bid, node_id, "cancelled", "已取消", extra=extra)
                else:
                    self.store.set_task(bid, node_id, "error", str(exc)[:280], extra=extra)
            raise
        finally:
            with self._lock:
                if node_id:
                    self._running_nodes.discard((bid, node_id))

    def cancel(self, board_id: str = "", node_id: str = "", job_id: str = "") -> dict[str, Any]:
        """取消匹配的任务：排队中的直接移出队列，运行中的发出取消信号并立即终止 Blender/FFmpeg 子进程。"""
        cancelled: list[str] = []
        with self._cv:
            for jid, j in list(self._jobs.items()):
                if job_id and jid != job_id:
                    continue
                if not job_id:
                    if board_id and j.get("board_id") != board_id:
                        continue
                    if node_id and j.get("node_id") != node_id:
                        continue
                if j.get("status") not in ("queued", "running"):
                    continue
                j["cancel_event"].set()
                if j["status"] == "queued":
                    try:
                        self._pending.remove(jid)
                    except ValueError:
                        pass
                    j["status"] = "cancelled"
                    if j.get("node_id"):
                        self._running_nodes.discard((j["board_id"], j["node_id"]))
                        self.store.set_task(j["board_id"], j["node_id"], "cancelled", "已取消（未开始执行）",
                                           extra={"job_id": jid, "action": j["action"], "params": j["params"]})
                else:
                    for p in list(j.get("procs") or set()):
                        canvas_jobs._terminate_proc(p)
                    # 立即刷新界面状态，线程收尾时也会再次确认 cancelled
                    if j.get("node_id"):
                        self.store.set_task(j["board_id"], j["node_id"], "cancelled", "正在取消…",
                                           extra={"job_id": jid, "action": j["action"], "params": j["params"]})
                cancelled.append(jid)
            self._update_queued_positions_locked()
            self._cv.notify_all()

        # 兜底：界面本地补丁把卡片置成了 running 但引擎未记录任务时，也能一键解除卡住状态
        if board_id and node_id and not cancelled:
            b = self.store.get_board(board_id)
            n = self._node_by_id(b, node_id)
            t = (n or {}).get("task") if n else None
            if isinstance(t, dict) and t.get("status") in ("running", "queued"):
                with self._lock:
                    self._running_nodes.discard((board_id, node_id))
                self.store.set_task(board_id, node_id, "cancelled", "已取消卡住的任务状态",
                                   extra={"job_id": t.get("job_id") or "", "action": t.get("action") or ""})
                cancelled.append(str(t.get("job_id") or "local_stuck"))
        return {"ok": True, "cancelled": len(cancelled), "job_ids": cancelled}

    def retry(self, board_id: str, node_id: str, params_override: dict[str, Any] | None = None) -> dict[str, Any]:
        """按节点上次记录的 action/params 重新执行任务。"""
        b = self.store.get_board(board_id)
        n = self._node_by_id(b, node_id)
        if not n:
            raise ValueError("找不到要重试的卡片")
        t = n.get("task") if isinstance(n.get("task"), dict) else {}
        act = str((params_override or {}).get("action") or t.get("action") or "").strip()
        params = dict(t.get("params") or {}) if isinstance(t.get("params"), dict) else {}
        for k, v in (params_override or {}).items():
            if k != "action" and v is not None:
                params[k] = v
        if not act and n["type"] == "prompt":
            kind = str((n.get("meta") or {}).get("kind") or "image")
            act = {"model3d": "model3d", "video": "generate_video", "image": "generate_image"}.get(kind, "generate_image")
        if not act:
            raise ValueError("这张卡片没有可重试的原任务，请对生成它的源任务卡点重试")
        return self.run_async(board_id, act, node_id, params)

    def queue_snapshot(self) -> dict[str, Any]:
        with self._lock:
            items = [
                {"job_id": j["job_id"], "board_id": j["board_id"], "node_id": j["node_id"],
                 "action": j["action"], "status": j["status"]}
                for j in self._jobs.values() if j.get("status") in ("queued", "running")
            ]
            running = sum(1 for x in items if x["status"] == "running")
            queued = sum(1 for x in items if x["status"] == "queued")
            return {"running": running, "queued": queued, "max_concurrent": self._max_concurrent, "items": items}

    # ------------------------------------------------------------------
    # 具体任务实现
    # ------------------------------------------------------------------
    def run_model3d_core(
        self, board_id: str, spec: dict[str, Any], *, label: str, prompt_label: str,
        cancel_event: Any = None, on_proc: Any = None, visual_check: bool = False,
        data_dir: str = "", extra_source_ids: list[str] | None = None,
        export_formats: list[str] | None = None, progress_cb: Any = None,
    ) -> tuple[dict[str, Any], list[str], dict[str, Any]]:
        """参数化建模核心（供 model3d action 与创作链复用，不重复获取并发信号量）。

        视觉自检最多触发 1 轮修正重跑，产出 v1 -> v2 血缘连线；视觉自检异常一律 skipped 不阻塞。
        返回 (主模型卡(带 _chain_all_ids), 全部模型卡 id 列表, review_info)。
        """
        from yoai.canvas_chain import visual_review

        adir = self.store.asset_dir(board_id)
        src_links = list(dict.fromkeys(str(x) for x in (extra_source_ids or []) if x))

        def _one_pass(sp: dict[str, Any], tag: str, links: list[str], link_label: str) -> dict[str, Any]:
            if progress_cb:
                progress_cb(f"Blender 正在建模渲染{tag}（约 10~20 秒）…")
            run_spec = dict(sp)
            run_spec["_dest_dir"] = str(adir)
            if export_formats:
                run_spec["export_formats"] = export_formats
            copied = canvas_jobs.run_blender_scene(run_spec, timeout=240.0, cancel_event=cancel_event, on_proc=on_proc)
            canvas_jobs.check_cancel(cancel_event)
            canvas_jobs.cleanup_temp_dir(copied.get("work_dir") or "", str(adir))
            glb_rel = self.store.rel_path(copied["glb"]) if copied.get("glb") else None
            renders = copied.get("renders") or []
            thumbs = [self.store._make_image_thumb(self.store.rel_path(r)) for r in renders]
            thumbs = [t for t in thumbs if t]
            extra_ex = copied.get("extra_exports") or {}
            qa_meta = dict((copied.get("report") or {}).get("qa") or {})
            qa_meta["render_stddevs"] = copied.get("render_stddevs")
            out_node = self._new_node(
                "model3d", (prompt_label[:24] or "3D 模型") + tag, 0, 0, 380.0, 360.0,
                asset=glb_rel, poster=thumbs[0] if thumbs else None, prompt=prompt_label,
                meta={
                    "spec": {k: v for k, v in sp.items() if k != "_dest_dir"},
                    "glb": glb_rel,
                    "blend": self.store.rel_path(copied["blend"]) if copied.get("blend") else "",
                    "stl": self.store.rel_path(extra_ex["stl"]) if extra_ex.get("stl") else "",
                    "obj": self.store.rel_path(extra_ex["obj"]) if extra_ex.get("obj") else "",
                    "renders": [self.store.rel_path(r) for r in renders],
                    "preview_thumbs": thumbs,
                    "bbox_size": (copied.get("report") or {}).get("bbox_size"),
                    "parts": (copied.get("report") or {}).get("parts"),
                    "warnings": (copied.get("report") or {}).get("warnings") or [],
                    "qa": qa_meta,
                    "view_index": 0,
                },
                task={"status": "done", "message": "建模完成" + (f"（{tag}）" if tag else ""), "started_at": int(time.time()), "updated_at": int(time.time())},
            )
            saved = self._place_and_link(board_id, links, out_node, label=link_label)
            saved["_raw_render_paths"] = renders
            return saved

        base_links = list(dict.fromkeys(src_links + ([src_links[0]] if src_links else [])))
        v1 = _one_pass(spec, "" if not visual_check else " v1", base_links, "3D 建模")
        all_ids = [v1["id"]]
        primary = v1
        review_info: dict[str, Any] = {}

        if visual_check and data_dir:
            if progress_cb:
                progress_cb("正在让模型看一眼首版渲染图做几何/造型自检…")
            review = visual_review(data_dir, prompt_label, v1.get("_raw_render_paths") or [], spec)
            review_info = {"verdict": review.get("verdict"), "reason": review.get("reason") or ""}
            if review.get("verdict") == "revise" and isinstance(review.get("spec"), dict):
                v2 = _one_pass(review["spec"], " v2", [v1["id"]], "视觉自检修正 v2")
                for extra_l in base_links:
                    if extra_l != v1["id"]:
                        try:
                            self.store.add_edge(board_id, extra_l, v2["id"], label="修正版输入")
                        except ValueError:
                            pass
                all_ids.append(v2["id"])
                primary = v2
                m2 = dict(primary.get("meta") or {})
                q2 = dict(m2.get("qa") or {})
                q2["visual_review"] = {**review_info, "applied": True}
                m2["qa"] = q2
                primary["meta"] = m2
                primary = self.store.upsert_node(board_id, primary)
            else:
                m1 = dict(v1.get("meta") or {})
                q1 = dict(m1.get("qa") or {})
                q1["visual_review"] = {**review_info, "applied": False}
                m1["qa"] = q1
                v1 = self.store.upsert_node(board_id, dict(v1, meta=m1))
                primary = v1 if primary["id"] == v1["id"] else primary

        out_main = dict(primary)
        out_main.pop("_raw_render_paths", None)
        out_main["_chain_all_ids"] = list(all_ids)
        return out_main, all_ids, review_info

    def _execute(self, board_id: str, action: str, node_id: str, params: dict[str, Any],
                 job_id: str = "", cancel_event: Any = None) -> dict[str, Any]:
        def _on_proc(p: Any) -> None:
            if job_id:
                self._register_proc(job_id, p)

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
                cancel_event=cancel_event,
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
            mprompt = str(params.get("prompt") or (src.get("prompt") if src else "") or "").strip()
            spec_info: dict[str, Any] = {}
            if not isinstance(spec, dict) and mprompt and params.get("auto_spec", True) is not False:
                from yoai.canvas_chain import spec_from_text
                spec, spec_info = spec_from_text(str(self._wb_store().app_data_dir), mprompt)
            if not isinstance(spec, dict):
                spec = {
                    "name": params.get("title") or (src.get("title") if src else "示例模型") or "示例模型",
                    "parts": [
                        {"shape": "box", "size": [3.2, 3.2, 0.4], "location": [0, 0, 0.2], "bevel": 0.06, "color": [0.24, 0.28, 0.36]},
                        {"shape": "cylinder", "radius": 0.9, "depth": 1.8, "location": [0, 0, 1.3], "bevel": 0.05, "color": [0.86, 0.46, 0.2]},
                        {"shape": "sphere", "radius": 0.8, "location": [0, 0, 2.7], "color": [0.3, 0.62, 0.88]},
                    ],
                }
            label = str(params.get("label") or mprompt or spec.get("name") or "3D 模型")
            prompt_label = mprompt or label
            m_saved, all_ids, _rv = self.run_model3d_core(
                board_id, spec, label=label, prompt_label=prompt_label,
                cancel_event=cancel_event, on_proc=_on_proc,
                visual_check=bool(params.get("visual_check", False)),
                data_dir=str(self._wb_store().app_data_dir),
                extra_source_ids=[node_id] if node_id else [],
                export_formats=[str(x) for x in (params.get("export_formats") or [])] or None,
            )
            return {
                "summary": f"完成 3D 建模（{m_saved['meta'].get('parts')} 个部件，含 {len(m_saved['meta'].get('preview_thumbs') or [])} 视角预览）",
                "created_ids": all_ids,
            }

        if action == "turntable3d":
            from yoai.canvas_3d import render_turntable_3d
            b_now = self.store.get_board(board_id)
            target_id = str(params.get("node_id") or node_id or "")
            m_node = self._node_by_id(b_now, target_id) if target_id else None
            if not m_node or m_node["type"] != "model3d":
                # 兼容传源 prompt 卡时：找最近连出的 model3d 卡
                ms = [n for n in b_now["nodes"] if n["type"] == "model3d"]
                m_node = ms[-1] if ms else None
            if not m_node:
                raise ValueError("请先选中一张 3D 模型卡再生成 360° 转盘视频")
            m_meta = m_node.get("meta") or {}
            src_path = ""
            if m_meta.get("blend"):
                src_path = str(self.store.resolve_asset_path(m_meta["blend"]))
            elif m_node.get("asset"):
                src_path = str(self.store.resolve_asset_path(m_node["asset"]))
            if not src_path or not Path(src_path).is_file():
                raise ValueError("这张 3D 模型卡缺少本地 .blend 或 .glb 模型文件，无法渲染转盘")
            self.store.set_task(board_id, m_node["id"], "running", "正在渲染 360° 转盘序列帧（Blender 本地渲染，可取消）…",
                                extra={"action": "turntable3d", "params": {"node_id": m_node["id"], **{k: v for k, v in params.items() if k != "action"}}})
            adir = self.store.asset_dir(board_id)
            res_tt = render_turntable_3d(src_path, adir, frames=int(params.get("frames") or 36),
                                         fps=int(params.get("fps") or 12), cancel_event=cancel_event, on_proc=_on_proc)
            mp4_rel = self.store.rel_path(res_tt["mp4"])
            poster_rel = self.store.poster_for_video(mp4_rel, at_sec=0.2)
            out_node = self._new_node(
                "video", f"360° 转盘 · {m_node['title'][:18]}", 0, 0, 420.0, 340.0,
                asset=mp4_rel, poster=poster_rel, prompt=m_node.get("prompt") or "",
                meta={"model": "Blender 本地渲染", "duration": round(int(params.get("frames") or 36) / max(4, int(params.get("fps") or 12)), 2),
                      "source_model": m_node["id"], "frame_count": res_tt.get("frame_count")},
                task={"status": "done", "message": "360° 转盘视频已生成", "started_at": int(time.time()), "updated_at": int(time.time())},
            )
            saved = self._place_and_link(board_id, [m_node["id"]], out_node, label="360° 转盘")
            return {"summary": f"已生成 360° 转盘视频（{res_tt.get('frame_count')} 帧本地渲染，零 API 费用）", "created_ids": [saved["id"]]}

        if action == "convert3d":
            from yoai.canvas_3d import convert_model_file
            formats = [str(x).lower() for x in (params.get("formats") or ["stl", "obj"])]
            adir = self.store.asset_dir(board_id)
            in_asset = str(params.get("asset") or params.get("input_asset") or "")
            in_path = str(params.get("input_path") or "")
            if in_asset:
                in_path = str(self.store.resolve_asset_path(in_asset))
            if in_path and Path(in_path).is_file():
                # 外部模型文件导入并转为 GLB + 预览图落画布
                res_c = convert_model_file(in_path, adir, input_kind="file", formats=list(dict.fromkeys(["glb"] + formats)),
                                           render_preview=True, slug="import3d", cancel_event=cancel_event, on_proc=_on_proc)
                glb_rel = self.store.rel_path(res_c["glb"]) if res_c.get("glb") else None
                p_rel = self.store.rel_path(res_c["preview"]) if res_c.get("preview") else (self.store.rel_path(res_c["renders"][0]) if res_c.get("renders") else None)
                out_node = self._new_node(
                    "model3d", f"导入模型 · {Path(in_path).stem[:20]}", 0, 0, 380.0, 360.0,
                    asset=glb_rel, poster=p_rel, prompt=str(params.get("prompt") or Path(in_path).name),
                    meta={"glb": glb_rel, "stl": self.store.rel_path(res_c["stl"]) if res_c.get("stl") else "",
                          "obj": self.store.rel_path(res_c["obj"]) if res_c.get("obj") else "",
                          "renders": [self.store.rel_path(r) for r in res_c.get("renders") or []],
                          "preview_thumbs": [p_rel] if p_rel else [], "qa": res_c.get("qa"),
                          "bbox_size": (res_c.get("qa") or {}).get("bbox_size"), "source_file": in_path},
                    task={"status": "done", "message": "模型导入并转换完成", "started_at": int(time.time()), "updated_at": int(time.time())},
                )
                saved = self._place_and_link(board_id, [node_id] if src else [], out_node, label="导入转换 3D")
                return {"summary": f"已把 {Path(in_path).name} 转为 GLB 并渲染预览（面数 {(res_c.get('qa') or {}).get('faces', '?')}）", "created_ids": [saved["id"]]}
            # 已有 model3d 卡导出额外格式：直接写回该卡 meta.stl / meta.obj，不额外堆卡
            target_id = str(params.get("node_id") or node_id or "")
            b_now = self.store.get_board(board_id)
            m_node = self._node_by_id(b_now, target_id) if target_id else None
            if not m_node or m_node["type"] != "model3d":
                raise ValueError("请对一张 3D 模型卡执行导出 STL/OBJ，或提供要导入的模型文件")
            m_meta = dict(m_node.get("meta") or {})
            src_path = str(self.store.resolve_asset_path(m_meta["blend"])) if m_meta.get("blend") else (str(self.store.resolve_asset_path(m_node["asset"])) if m_node.get("asset") else "")
            res_c = convert_model_file(src_path, adir, input_kind="blend" if m_meta.get("blend") else "file",
                                       formats=formats, render_preview=False, slug="export3d",
                                       cancel_event=cancel_event, on_proc=_on_proc)
            exported_names = []
            for k_f in ("stl", "obj", "glb"):
                if res_c.get(k_f):
                    m_meta[k_f] = self.store.rel_path(res_c[k_f])
                    exported_names.append(f"{k_f.upper()} ({Path(m_meta[k_f]).name})")
            m_node["meta"] = m_meta
            self.store.upsert_node(board_id, m_node)
            return {"summary": f"已导出 {'、'.join(exported_names) or '模型'} 到素材目录（点模型卡「位置」或右键「在文件夹中打开」查看）", "created_ids": []}

        if action == "run_chain":
            from yoai.canvas_chain import run_chain as _run_chain
            return _run_chain(self, board_id, node_id, params, cancel_event=cancel_event, on_proc=_on_proc)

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
            canvas_jobs.concat_images_to_video(imgs, [dur] * len(imgs), out_mp4,
                                               cancel_event=cancel_event, on_proc=_on_proc)
            canvas_jobs.check_cancel(cancel_event)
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
            canvas_jobs.extract_video_frame(self.store.resolve_asset_path(src["asset"]), tmp_png, at_sec=at_sec,
                                            cancel_event=cancel_event, on_proc=_on_proc)
            canvas_jobs.check_cancel(cancel_event)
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
                cancel_event=cancel_event,
            )
            canvas_jobs.check_cancel(cancel_event)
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
