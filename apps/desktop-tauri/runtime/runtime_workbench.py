"""原生工作台 IPC 命令处理（流量 / 便利贴 / 钥匙 / 备忘）。

替代旧的 iframe + workbench_bridge.py 独立桥进程方案：
- 前端发送 {"type": "workbench.request", "ticket": ..., "op": ..., "args": {...}}
- runtime 在线程池里执行 WorkbenchStore（与智能体工具共用同一单例与同一把锁），不阻塞主循环
- 回 {"type": "workbench.reply", "ticket": ..., "op": ..., "ok": bool, "data": ... / "error": ...}
- 任何来源（界面或智能体工具）修改数据都会广播 {"type": "workbench.changed", "scope": ...}
"""
from __future__ import annotations

import asyncio
from typing import Any

from protocol import PROTOCOL_VERSION

_NOTES_WRITE_ACTIONS = {"status", "note_add", "note_resolve", "note_delete", "sync"}


class RuntimeWorkbenchMixin:
    def _wb_store(self):
        from yoai.workbench_store import get_workbench_store
        return get_workbench_store()

    def _wb_ensure_bridge(self) -> None:
        if getattr(self, "_wb_bridge_ready", False):
            return
        loop = asyncio.get_running_loop()
        self._wb_loop = loop
        self._wb_tasks = getattr(self, "_wb_tasks", set())
        st = self._wb_store()

        def _schedule(coro_func) -> None:
            def _spawn() -> None:
                try:
                    task = asyncio.create_task(coro_func())
                    self._wb_tasks.add(task)
                    task.add_done_callback(self._wb_tasks.discard)
                except Exception:  # noqa: BLE001
                    pass
            try:
                loop.call_soon_threadsafe(_spawn)
            except RuntimeError:
                pass  # 事件循环已关闭

        async def _push_changed(scope: str) -> None:
            try:
                await self.send({"v": PROTOCOL_VERSION, "type": "workbench.changed", "scope": scope})
            except Exception:  # noqa: BLE001
                pass

        async def _rebuild_model() -> None:
            try:
                rebuild = getattr(self, "_rebuild_main_model", None)
                if rebuild is not None:
                    await rebuild()
            except Exception:  # noqa: BLE001
                pass

        st.add_listener(lambda scope: _schedule(lambda s=scope: _push_changed(s)))
        st.set_model_config_hook(lambda: _schedule(_rebuild_model))
        self._wb_bridge_ready = True

    def _wb_dispatch(self, op: str, args: dict[str, Any]) -> Any:
        st = self._wb_store()
        args = args if isinstance(args, dict) else {}

        # ---- 原版界面本地 API 桥（无 HTTP 端口） ----
        if op == "api":
            from yoai.workbench_api import get_workbench_api
            return get_workbench_api(st).handle(
                str(args.get("method") or "GET"),
                str(args.get("path") or "/"),
                args.get("body"),
            )

        # ---- 钥匙 keys ----
        if op == "keys.list":
            return {"items": st.keys_list(reveal=True)}
        if op == "keys.save":
            return st.key_save(
                name=str(args.get("name") or ""),
                key=args.get("key") if args.get("key") is not None else None,
                service=str(args.get("service") or ""),
                note=args.get("note") if args.get("note") is not None else None,
                key_id=str(args.get("key_id") or ""),
            )
        if op == "keys.move":
            return {"items": st.key_move(
                str(args.get("key_id") or ""),
                before=str(args.get("before") or ""),
                after=str(args.get("after") or ""),
            )}
        if op == "keys.delete":
            return st.key_delete(str(args.get("key_id") or ""))
        if op == "keys.apply_model":
            return st.key_apply_to_model(
                query=str(args.get("query") or ""),
                key_id=str(args.get("key_id") or ""),
                provider_id=str(args.get("provider_id") or ""),
                base_url=str(args.get("base_url") or ""),
                model=str(args.get("model") or ""),
                name=str(args.get("name") or ""),
                activate=bool(args.get("activate", True)),
            )
        if op == "models.providers":
            from yoai.model_config import ModelConfig
            data = ModelConfig(st.app_data_dir).load()
            return {
                "active_id": str(data.get("active_id") or ""),
                "items": [
                    {
                        "id": str(p.get("id") or ""),
                        "name": str(p.get("name") or p.get("id") or ""),
                        "base_url": str(p.get("base_url") or ""),
                        "model": str(p.get("model") or ""),
                    }
                    for p in (data.get("providers") or []) if isinstance(p, dict)
                ],
            }

        # ---- 备忘 memos ----
        if op == "memos.list":
            return {"items": st.memos_list()}
        if op == "memos.save":
            body = args.get("body") if "body" in args else None
            return st.memo_save(
                title=args.get("title") if "title" in args else None,
                body=None if body is None else str(body),
                tags=args.get("tags") if "tags" in args else None,
                pinned=args.get("pinned") if isinstance(args.get("pinned"), bool) else None,
                memo_id=str(args.get("memo_id") or args.get("id") or ""),
            )
        if op == "memos.delete":
            return st.memo_delete(str(args.get("memo_id") or args.get("id") or ""))
        if op == "memos.scan":
            return {"items": st.memo_scan(str(args.get("path") or ""))}
        if op == "memos.import":
            names = [str(x) for x in (args.get("names") or [])]
            return {"items": st.memo_import(str(args.get("path") or ""), names)}
        if op == "memos.pick_dir":
            return {"path": st.pick_directory()}

        # ---- 流量 traffic ----
        if op == "traffic.overview":
            platform = str(args.get("platform") or "github").lower()
            if platform == "gitee":
                data = st.traffic_overview(force=bool(args.get("force")), platform="gitee")
                cfg = st.traffic.config_view(platform="gitee")
                cfg.pop("token", None)
                data["config"] = cfg
                return data
            data = st.traffic_overview(force=bool(args.get("force")))
            cfg = st.traffic.config_view()
            cfg.pop("token", None)
            data["config"] = cfg
            return data
        if op == "traffic.config":
            if str(args.get("platform") or "").lower() == "gitee":
                cfg = st.traffic.config_view(platform="gitee")
            else:
                cfg = st.traffic.config_view()
            cfg.pop("token", None)
            return cfg
        if op == "traffic.save_config":
            platform = str(args.get("platform") or "github").lower()
            if platform == "gitee":
                st.traffic.save_config(
                    repos=args.get("repos"),
                    token=args.get("token") if args.get("token") is not None else None,
                    refresh=args.get("refresh"),
                    platform="gitee",
                )
            else:
                st.traffic.save_config(
                    repos=args.get("repos"),
                    token=args.get("token") if args.get("token") is not None else None,
                    refresh=args.get("refresh"),
                )
            st._notify("traffic")
            data = st.traffic_overview(force=False, platform="gitee") if platform == "gitee" else st.traffic_overview(force=False)
            cfg = st.traffic.config_view(platform="gitee") if platform == "gitee" else st.traffic.config_view()
            cfg.pop("token", None)
            data["config"] = cfg
            return data
        if op == "traffic.snapshot":
            if str(args.get("platform") or "").lower() == "gitee":
                res = st.traffic.snapshot_now(str(args.get("repo") or ""), platform="gitee")
            else:
                res = st.traffic.snapshot_now(str(args.get("repo") or ""))
            st._notify("traffic")
            return res
        if op == "traffic.stars":
            if str(args.get("platform") or "").lower() == "gitee":
                return st.traffic.stars_payload(
                    str(args.get("repo") or ""), force=bool(args.get("force")), platform="gitee")
            return st.traffic.stars_payload(
                str(args.get("repo") or ""), force=bool(args.get("force")))
        if op == "traffic.avatar":
            url = str(args.get("url") or "").strip()
            if not (url.startswith("https://avatars.githubusercontent.com/") or url.startswith("https://gitee.com/") or url.startswith("https://foruda.gitee.com/")):
                return {"data_url": ""}
            try:
                return {"data_url": st.traffic_avatar_data_url(url)}
            except Exception:  # noqa: BLE001
                return {"data_url": ""}

        # ---- 便利贴 notes ----
        if op == "notes.board":
            if not st.notes_enabled():
                return {"enabled": False, "posts": [], "notes": [], "stats": {}}
            board = st.notes_board(force=bool(args.get("force")))
            board["enabled"] = True
            return board
        if op == "notes.action":
            if not st.notes_enabled():
                raise ValueError("微信便利贴未开启（请在设置页打开「微信便利贴」开关）")
            action = str(args.get("action") or "").strip()
            if action not in _NOTES_WRITE_ACTIONS:
                raise ValueError(f"不支持的便利贴操作：{action}")
            sub_args = args.get("args") if isinstance(args.get("args"), dict) else {}
            res = st.notes_action(action, sub_args)
            if not res.get("ok"):
                raise ValueError(str(res.get("error") or "便利贴操作失败"))
            board = res.get("board") or st.notes_board(force=False)
            if isinstance(board, dict):
                board["enabled"] = True
            return {"ok": True, "result": res.get("result"), "board": board}

        raise ValueError(f"未知的工作台操作：{op}")

    async def _wb_run_request(self, ticket: str, op: str, args: dict[str, Any]) -> None:
        reply: dict[str, Any] = {"v": PROTOCOL_VERSION, "type": "workbench.reply", "ticket": ticket, "op": op}
        try:
            data = await asyncio.to_thread(self._wb_dispatch, op, args)
            reply["ok"] = True
            reply["data"] = data
        except Exception as exc:  # noqa: BLE001
            reply["ok"] = False
            reply["error"] = str(exc)[:400] or type(exc).__name__
        try:
            await self.send(reply)
        except Exception:  # noqa: BLE001
            pass

    async def _handle_workbench_commands(self, cmd: dict[str, Any], typ: str,
                                         task_id: str, run_id: str) -> bool | None:
        if typ != "workbench.request":
            return None
        self._wb_ensure_bridge()
        ticket = str(cmd.get("ticket") or "")
        op = str(cmd.get("op") or "").strip()
        args = cmd.get("args") if isinstance(cmd.get("args"), dict) else {}
        task = asyncio.create_task(self._wb_run_request(ticket, op, args))
        tasks = getattr(self, "_wb_tasks", None)
        if tasks is not None:
            tasks.add(task)
            task.add_done_callback(tasks.discard)
        return True
