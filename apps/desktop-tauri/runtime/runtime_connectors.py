"""外部服务连接器 IPC 命令处理（与智能体工具共用同一加密凭据库）。

协议：
- 前端发送 {"type": "connectors.request", "ticket": ..., "op": ..., "args": {...}}
- runtime 在线程池执行（不阻塞 asyncio 主循环），回 {"type": "connectors.reply", "ticket": ..., "op": ..., "ok": ..., "data"/"error"}
- 所有回包绝不包含 Token 明文（仅掩码 ****末4位）。
"""
from __future__ import annotations

import asyncio
from typing import Any

from protocol import PROTOCOL_VERSION
from runtime_helpers import runtime_data_dir


class RuntimeConnectorMixin:
    def _conn_dispatch(self, op: str, args: dict[str, Any]) -> Any:
        from yoai.connectors import ConnectorError, ConnectorStore, HttpClient, get_connector
        import yoai.connectors_github  # noqa: F401  确保内置连接器均已注册
        import yoai.connectors_gitee  # noqa: F401
        import yoai.connectors_render  # noqa: F401
        import yoai.notify_telegram  # noqa: F401  确保 telegram 服务注册
        import yoai.connectors_r2  # noqa: F401

        store = ConnectorStore.shared(runtime_data_dir())
        http = HttpClient(default_timeout=20)
        sid = str(args.get("service") or "github").strip().lower()
        conn = get_connector(sid)

        if op == "list":
            return {"connectors": store.status_view()}

        if conn is None:
            raise ConnectorError(f"暂不支持的外部服务：{sid}", code="config")

        if op == "save_token":
            token = conn.encode_credential(args)
            if not token:
                raise ConnectorError("请先填入完整凭据再保存。", code="config")
            # 保存前在线验证，避免把无效凭据存进去误导用户
            test_res = conn.test_connection(token, http)
            meta = {"login": test_res.get("login"), "scopes": test_res.get("scopes")}
            if test_res.get("token_hint"):
                meta["token_hint"] = test_res["token_hint"]
            info = store.save_token(sid, token, meta=meta)
            return {"info": info, "test": test_res}

        if op == "test":
            new_token = conn.encode_credential(args) if (args.get("token") or args.get("endpoint") or args.get("access_key_id")) else ""
            token = new_token or store.get_token(sid)
            if not token:
                raise ConnectorError("尚未配置凭据，请先填入并保存。", code="config")
            test_res = conn.test_connection(token, http)
            if not new_token:
                meta: dict[str, Any] = {"login": test_res.get("login"), "scopes": test_res.get("scopes")}
                store.update_meta(sid, meta)
            return {"test": test_res, "info": store.get_token_info(sid)}

        if op == "clear":
            return {"info": store.clear_token(sid), "connectors": store.status_view()}

        if op in ("enable", "disable"):
            enabled = True if op == "enable" else bool(args.get("enabled"))
            return {"info": store.set_enabled(sid, enabled), "connectors": store.status_view()}

        if op == "import_from_keys":
            # 从私人工作台「钥匙」库导入已有凭据（全程本机内存传递，不外显明文；按各连接器规则匹配）
            from yoai.workbench_store import get_workbench_store
            items = get_workbench_store().keys_list(reveal=True)
            matched = conn.candidates_from_keys(items)
            if not matched:
                raise ConnectorError(
                    f"工作台「钥匙」库里没有找到 {conn.display_name} 的可用凭据"
                    + ("（需要 R2-account id / R2-access key id / R2-secret access key 三项齐全）。" if sid == "r2" else "。"),
                    code="config",
                )
            last_err: Exception | None = None
            for k in matched[:6]:
                try:
                    test_res = conn.test_connection(k, http)
                    meta = {"login": test_res.get("login"), "scopes": test_res.get("scopes")}
                    if test_res.get("token_hint"):
                        meta["token_hint"] = test_res["token_hint"]
                    info = store.save_token(sid, k, meta=meta)
                    return {"info": info, "test": test_res, "imported": True, "connectors": store.status_view()}
                except Exception as exc:  # noqa: BLE001
                    last_err = exc
            raise ConnectorError(f"钥匙库中的 {conn.display_name} 凭据测试连接未通过：{last_err}", code="auth")

        raise ConnectorError(f"不支持的连接器管理操作：{op}")

    async def _conn_run_request(self, ticket: str, op: str, args: dict[str, Any]) -> None:
        reply: dict[str, Any] = {"v": PROTOCOL_VERSION, "type": "connectors.reply", "ticket": ticket, "op": op}
        try:
            data = await asyncio.to_thread(self._conn_dispatch, op, args)
            reply["ok"] = True
            reply["data"] = data
        except Exception as exc:  # noqa: BLE001
            reply["ok"] = False
            # 异常消息里若意外含敏感内容已在底层脱敏，这里再截断长度保护界面
            reply["error"] = str(exc)[:400] or type(exc).__name__
        try:
            await self.send(reply)
        except Exception:  # noqa: BLE001
            pass

    async def _handle_connector_commands(self, cmd: dict[str, Any], typ: str,
                                         task_id: str, run_id: str) -> bool | None:
        if typ != "connectors.request":
            return None
        ticket = str(cmd.get("ticket") or "")
        op = str(cmd.get("op") or "").strip()
        args = cmd.get("args") if isinstance(cmd.get("args"), dict) else {}
        if op.lower().startswith("notify."):
            from runtime_notify import dispatch_notify_ipc
            try:
                data = await dispatch_notify_ipc(self, op, args)
                await self.send({"type": "connectors.reply", "ticket": ticket, "ok": True, "data": data})
            except Exception as exc:  # noqa: BLE001
                code = exc.code if isinstance(exc, ConnectorError) else "error"
                await self.send({"type": "connectors.reply", "ticket": ticket, "ok": False,
                                 "error": str(exc)[:400], "code": code})
            return True
        task = asyncio.create_task(self._conn_run_request(ticket, op, args))
        tasks = getattr(self, "_conn_tasks", None)
        if tasks is not None:
            tasks.add(task)
            task.add_done_callback(tasks.discard)
        else:
            self._conn_tasks = {task}
            task.add_done_callback(self._conn_tasks.discard)
        return True
