"""原生无限画布 IPC 命令处理（canvas.request / canvas.reply / canvas.changed）。

与 workbench 原生面板同构：
- 前端发送 {"type": "canvas.request", "ticket": ..., "op": ..., "args": {...}}
- runtime 在线程中执行 CanvasStore / CanvasEngine（与智能体 canvas_* 工具同一单例），不阻塞主循环
- 回 {"type": "canvas.reply", "ticket": ..., "op": ..., "ok": bool, ...}
- 任意来源修改画布或后台生成任务更新状态时广播 {"type": "canvas.changed", "board_id": ...}
"""
from __future__ import annotations

import asyncio
import base64
from typing import Any

from protocol import PROTOCOL_VERSION

_SILENT_OPS = {"board.save", "media.data", "board.get", "board.list", "capabilities.get"}


class RuntimeCanvasMixin:
    def _cv_store(self):
        from yoai.canvas_store import get_canvas_store
        return get_canvas_store()

    def _cv_engine(self):
        from yoai.canvas_engine import get_canvas_engine
        eng = get_canvas_engine()
        # 确保 store 与 engine 共享同一实例
        return eng

    def _cv_ensure_bridge(self) -> None:
        if getattr(self, "_cv_bridge_ready", False):
            return
        loop = asyncio.get_running_loop()
        self._cv_loop = loop
        self._cv_tasks = getattr(self, "_cv_tasks", set())
        st = self._cv_store()

        def _listener(board_id: str) -> None:
            def _spawn() -> None:
                async def _push() -> None:
                    try:
                        await self.send({"v": PROTOCOL_VERSION, "type": "canvas.changed", "board_id": board_id})
                    except Exception:  # noqa: BLE001
                        pass
                try:
                    task = asyncio.create_task(_push())
                    self._cv_tasks.add(task)
                    task.add_done_callback(self._cv_tasks.discard)
                except Exception:  # noqa: BLE001
                    pass
            try:
                loop.call_soon_threadsafe(_spawn)
            except RuntimeError:
                pass

        st.add_listener(_listener)
        self._cv_bridge_ready = True

    def _cv_capabilities(self, st) -> dict[str, Any]:
        from yoai.canvas_jobs import find_blender, find_ffmpeg
        blender_path, ffmpeg_path = "", ""
        try:
            blender_path = find_blender()
        except Exception:
            pass
        try:
            ffmpeg_path = find_ffmpeg()
        except Exception:
            pass
        # 默认生图渠道预填（优先魔搭免费额度，仅暴露钥匙 id/name，不暴露 key）
        default_image: dict[str, str] = {}
        try:
            keys = st_engine_keys(self)
            ms = next((k for k in keys if "魔搭" in str(k.get("name", ""))), None)
            if ms:
                from yoai.canvas_engine import DEFAULT_MODELSCOPE_BASE, DEFAULT_MODELSCOPE_MODEL
                default_image = {"key_ref": str(ms["id"]), "base_url": DEFAULT_MODELSCOPE_BASE,
                                 "model": DEFAULT_MODELSCOPE_MODEL}
        except Exception:
            pass
        return {
            "blender_available": bool(blender_path), "blender_path": blender_path,
            "ffmpeg_available": bool(ffmpeg_path), "ffmpeg_path": ffmpeg_path,
            "default_image": default_image,
        }

    def _cv_dispatch(self, op: str, args: dict[str, Any]) -> Any:
        st = self._cv_store()
        eng = self._cv_engine()
        args = args if isinstance(args, dict) else {}

        if op == "board.list":
            return {"boards": st.list_boards()}
        if op == "board.create":
            info = st.create_board(str(args.get("title") or "新画布"), starter=bool(args.get("starter")))
            return {"board": info}
        if op == "board.rename":
            return st.rename_board(str(args.get("board_id") or ""), str(args.get("title") or ""))
        if op == "board.delete":
            return st.delete_board(str(args.get("board_id") or ""))
        if op == "board.get":
            bid = str(args.get("board_id") or "")
            board = st.get_board(bid)
            return {
                "board": board,
                "key_options": eng._key_options(),
                "capabilities": self._cv_capabilities(st),
            }
        if op == "board.save":
            return st.save_board(str(args.get("board_id") or ""), args.get("board") or {}, replace=bool(args.get("replace")))
        if op == "board.restore":
            return st.restore_board(str(args.get("board_id") or ""), args.get("board") or {})
        if op == "node.upsert":
            return {"node": st.upsert_node(str(args.get("board_id") or ""), args.get("node") or {})}
        if op == "node.patch":
            return {"node": st.patch_node(
                str(args.get("board_id") or ""), str(args.get("node_id") or ""), args.get("patch") or {}
            )}
        if op == "node.delete":
            return st.remove_node(str(args.get("board_id") or ""), str(args.get("node_id") or ""))
        if op == "edge.add":
            return {"edge": st.add_edge(
                str(args.get("board_id") or ""), str(args.get("from_id") or ""),
                str(args.get("to_id") or ""), str(args.get("label") or ""),
            )}
        if op == "edge.delete":
            return st.remove_edge(str(args.get("board_id") or ""), str(args.get("edge_id") or ""))

        if op == "media.import_b64":
            b64 = str(args.get("data_b64") or "")
            # 兼容前端直接传完整 data URL 的情况
            if "," in b64 and b64.startswith("data:"):
                b64 = b64.split(",", 1)[1]
            raw = base64.b64decode(b64)
            imp = st.import_bytes(str(args.get("board_id") or ""), raw, str(args.get("filename") or "image.png"))
            poster = imp.get("poster")
            ext = (args.get("filename") or "").lower()
            if any(ext.endswith(e) for e in (".mp4", ".webm", ".mov", ".mkv")) and not poster:
                poster = st.poster_for_video(imp["asset"], at_sec=0.0)
                imp["poster"] = poster
            return imp
        if op == "media.import_path":
            imp = st.import_file(str(args.get("board_id") or ""), str(args.get("path") or ""))
            poster = imp.get("poster")
            if not poster and imp["asset"].lower().endswith((".mp4", ".webm", ".mov", ".mkv")):
                imp["poster"] = st.poster_for_video(imp["asset"], at_sec=0.0)
            return imp
        if op == "media.data":
            return st.media_data_url(str(args.get("asset") or ""), str(args.get("kind") or "thumb"))

        if op == "action.run":
            return eng.run_async(
                str(args.get("board_id") or ""), str(args.get("action") or ""),
                str(args.get("node_id") or ""), args.get("params") if isinstance(args.get("params"), dict) else {},
            )
        if op == "action.run_sync":
            return eng.run_sync(
                str(args.get("board_id") or ""), str(args.get("action") or ""),
                str(args.get("node_id") or ""), args.get("params") if isinstance(args.get("params"), dict) else {},
                timeout=float(args.get("timeout") or 300.0),
            )
        if op == "action.cancel":
            return eng.cancel(
                board_id=str(args.get("board_id") or ""),
                node_id=str(args.get("node_id") or ""),
                job_id=str(args.get("job_id") or ""),
            )
        if op == "action.retry":
            return eng.retry(
                str(args.get("board_id") or ""), str(args.get("node_id") or ""),
                args.get("params") if isinstance(args.get("params"), dict) else None,
            )
        if op == "chain.templates":
            from yoai.canvas_chain import list_templates
            return {"templates": list_templates()}
        if op == "chain.start":
            from yoai.canvas_chain import prepare_chain_start
            bid = str(args.get("board_id") or "")
            params = dict(args.get("params") or {}) if isinstance(args.get("params"), dict) else {}
            ctrl_id, resolved = prepare_chain_start(eng, bid, str(args.get("node_id") or ""), params)
            res = eng.run_async(bid, "run_chain", ctrl_id, resolved)
            return {**res, "ctrl_node_id": ctrl_id, "resolved_template": resolved.get("template")}
        if op == "queue.status":
            return eng.queue_snapshot()
        if op == "asset.reveal":
            return st.reveal_asset(str(args.get("asset") or args.get("path") or ""))
        if op == "path.reveal":
            import subprocess
            from pathlib import Path
            p = Path(str(args.get("path") or "")).expanduser().resolve()
            if not p.exists():
                raise ValueError(f"路径不存在：{p}")
            flags = int(getattr(subprocess, "CREATE_NO_WINDOW", 0) or 0)
            subprocess.Popen(["explorer.exe", "/select,", str(p)], creationflags=flags)
            return {"ok": True}
        if op == "board.prune_assets":
            return st.prune_assets(str(args.get("board_id") or ""))
        if op == "export.zip":
            from yoai.canvas_export import export_zip_package
            return export_zip_package(
                st, str(args.get("board_id") or ""),
                [str(x) for x in args["node_ids"]] if isinstance(args.get("node_ids"), list) else None,
            )
        if op == "export.memo":
            from yoai.canvas_export import archive_to_workbench_memo
            return archive_to_workbench_memo(
                st, str(args.get("board_id") or ""),
                [str(x) for x in args["node_ids"]] if isinstance(args.get("node_ids"), list) else None,
            )
        if op == "export.project":
            from yoai.canvas_export import archive_to_project
            ps = getattr(self, "projects", None)
            pid = str(args.get("project_id") or "")
            proj = ps.get(pid) if (ps is not None and pid) else None
            if proj is None:
                raise ValueError("请选择一个有效的项目（可在左侧「项目」旁 + 号先创建项目）")
            return archive_to_project(st, str(args.get("board_id") or ""),
                                      [str(x) for x in args["node_ids"]] if isinstance(args.get("node_ids"), list) else None,
                                      proj.path, proj.name)
        if op == "project.options":
            ps = getattr(self, "projects", None)
            if ps is None:
                return {"projects": []}
            return {"projects": [{"id": p.id, "name": p.name, "path": p.path} for p in ps.list_projects()]}
        raise ValueError(f"未知画布操作：{op}")

    async def _cv_run_request(self, ticket: str, op: str, args: dict[str, Any]) -> None:
        reply: dict[str, Any] = {"v": PROTOCOL_VERSION, "type": "canvas.reply", "ticket": ticket, "op": op}
        try:
            data = await asyncio.to_thread(self._cv_dispatch, op, args)
            reply["ok"] = True
            reply["data"] = data
        except Exception as exc:  # noqa: BLE001
            reply["ok"] = False
            reply["error"] = str(exc)[:400] or type(exc).__name__
        try:
            await self.send(reply)
        except Exception:  # noqa: BLE001
            pass

    async def _handle_canvas_commands(self, cmd: dict[str, Any], typ: str,
                                     task_id: str, run_id: str) -> bool | None:
        if typ != "canvas.request":
            return None
        self._cv_ensure_bridge()
        ticket = str(cmd.get("ticket") or "")
        op = str(cmd.get("op") or "").strip()
        args = cmd.get("args") if isinstance(cmd.get("args"), dict) else {}
        task = asyncio.create_task(self._cv_run_request(ticket, op, args))
        tasks = getattr(self, "_cv_tasks", None)
        if tasks is not None:
            tasks.add(task)
            task.add_done_callback(tasks.discard)
        return True


def st_engine_keys(host: Any) -> list[dict[str, Any]]:
    from yoai.workbench_store import get_workbench_store
    return get_workbench_store().keys_list(reveal=False)
