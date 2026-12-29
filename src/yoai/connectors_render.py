"""Render 部署平台连接器（API v1）：查服务、查部署状态/失败原因、拉线上运行日志与触发部署。

服务定位支持直接传 srv-xxx ID，或传服务名（如 yai-agent-core）自动匹配，模型和用户用起来更直观。
"""
from __future__ import annotations

from typing import Any

from yoai.connectors import BaseConnector, ConnectorError, HttpClient, register_connector

_API = "https://api.render.com/v1"


class RenderConnector(BaseConnector):
    service_id = "render"
    display_name = "Render"
    key_hints = ("render", "rnd_")
    description = "查询 Render 服务在线状态、部署记录、部署/构建结果与线上运行日志；支持触发部署、重启或暂停服务"
    auth_hint = "Render API Key（rnd_ 开头），在 Render Dashboard → Account Settings → API Keys 创建。"
    token_url = "https://dashboard.render.com/settings#api-keys"

    read_ops = ("test", "list_services", "get_service", "list_deploys", "get_deploy", "logs")
    write_ops = ("trigger_deploy", "restart_service", "suspend_service", "resume_service")

    def __init__(self) -> None:
        self._owner_id_cache = ""

    def _api(self, http: HttpClient, method: str, path: str, token: str,
             params: dict[str, Any] | None = None, body: Any = None) -> Any:
        if not token:
            raise ConnectorError("尚未配置 Render API Key，请前往「设置 → 工具与扩展 → 外部服务连接器」配置或从钥匙库导入。", code="config")
        return http.request(method, f"{_API}{path}", token=token, params=params, body=body, timeout=25).data

    def _owner_id(self, token: str, http: HttpClient) -> str:
        if self._owner_id_cache:
            return self._owner_id_cache
        data = self._api(http, "GET", "/owners", token, params={"limit": 10}) or []
        for item in data:
            ow = item.get("owner") if isinstance(item, dict) and item.get("owner") else item
            if isinstance(ow, dict) and ow.get("id"):
                self._owner_id_cache = str(ow["id"])
                return self._owner_id_cache
        raise ConnectorError("未能从 Render 账号获取工作区 Owner ID，请确认 API Key 有效且属于团队/个人空间。", code="not_found")

    def _all_services(self, token: str, http: HttpClient, limit: int = 50) -> list[dict[str, Any]]:
        data = self._api(http, "GET", "/services", token, params={"limit": min(100, max(1, limit))}) or []
        return [x.get("service") or x for x in data if isinstance(x, dict) and (x.get("service") or x.get("id"))]

    def _service_id(self, ref: Any, token: str, http: HttpClient) -> str:
        s = str(ref or "").strip()
        if not s:
            raise ConnectorError("请用 resource 或 target 指定 Render 服务 ID（srv-...）或服务名（如 yai-agent-core）。", code="bad_request")
        if s.startswith("srv-"):
            return s
        services = self._all_services(token, http, 100)
        low = s.lower()
        for svc in services:
            if str(svc.get("name") or "").lower() == low or str(svc.get("slug") or "").lower() == low:
                return str(svc.get("id"))
        names = [str(x.get("name")) for x in services[:12]]
        raise ConnectorError(f"未找到名为「{s}」的 Render 服务。可用服务：{names}", code="not_found")

    def test_connection(self, token: str, http: HttpClient) -> dict[str, Any]:
        t = str(token or "").strip()
        if not t:
            raise ConnectorError("Render API Key 为空。", code="config")
        services = self._all_services(t, http, 20)
        names = [f"{s.get('name')}({s.get('type')})" for s in services[:8]]
        return {
            "ok": True, "login": f"{len(services)} 个服务", "scopes": ["services:read"],
            "detail": f"Render 连接正常，当前可见 {len(services)} 个服务：{', '.join(names) if names else '(暂无服务)'}",
            "token_hint": f"rnd_****{t[-4:]}",
        }

    @staticmethod
    def _sum_service(s: dict[str, Any]) -> dict[str, Any]:
        sd = s.get("serviceDetails") or {}
        url = sd.get("url") or (sd.get("envSpecificDetails") or {}).get("url") or ""
        branch = s.get("branch") or (sd.get("envSpecificDetails") or {}).get("branch") or ""
        return {
            "id": s.get("id"), "name": s.get("name"), "type": s.get("type"), "suspended": s.get("suspended"),
            "url": url, "branch": branch, "repo": s.get("repo"), "plan": sd.get("plan"), "region": sd.get("region"),
            "updated_at": s.get("updatedAt"),
        }

    @staticmethod
    def _sum_deploy(d: dict[str, Any]) -> dict[str, Any]:
        commit = d.get("commit") or {}
        return {
            "id": d.get("id"), "status": d.get("status"), "trigger": d.get("trigger"),
            "commit_id": str(commit.get("id") or "")[:10], "commit_message": str(commit.get("message") or "").strip()[:180],
            "created_at": d.get("createdAt"), "started_at": d.get("startedAt"),
            "finished_at": d.get("finishedAt"), "updated_at": d.get("updatedAt"),
        }

    def query(self, op: str, params: dict[str, Any], token: str, http: HttpClient) -> Any:
        op = str(op or "").lower()
        if op == "test":
            return self.test_connection(token, http)
        if op == "list_services":
            services = self._all_services(token, http, min(100, max(1, int(params.get("limit") or 30))))
            q = str(params.get("query") or "").strip().lower()
            if q:
                services = [s for s in services if q in str(s.get("name") or "").lower() or q in str(s.get("id") or "").lower()]
            return {"count": len(services), "services": [self._sum_service(s) for s in services]}
        ref = params.get("resource") or params.get("target") or params.get("repo")
        sid = self._service_id(ref, token, http)
        if op == "get_service":
            d = self._api(http, "GET", f"/services/{sid}", token) or {}
            out = self._sum_service(d)
            sd = d.get("serviceDetails") or {}
            out["health_check_path"] = sd.get("healthCheckPath")
            out["runtime"] = sd.get("runtime") or (sd.get("envSpecificDetails") or {}).get("runtime")
            out["num_instances"] = sd.get("numInstances")
            # 附带最近一次部署状态，模型一次就能判断线上当前版本是否正常
            try:
                deploys = self._api(http, "GET", f"/services/{sid}/deploys", token, params={"limit": 1}) or []
                if deploys:
                    out["latest_deploy"] = self._sum_deploy(deploys[0].get("deploy") or {})
            except ConnectorError:
                pass
            return out
        if op == "list_deploys":
            lim = min(50, max(1, int(params.get("limit") or 10)))
            data = self._api(http, "GET", f"/services/{sid}/deploys", token, params={"limit": lim}) or []
            return {"service_id": sid, "deploys": [self._sum_deploy(x.get("deploy") or {}) for x in data if isinstance(x, dict)]}
        if op == "get_deploy":
            dep_id = str(params.get("path") or params.get("key") or params.get("number") or "").strip()
            if not dep_id or dep_id == "0":
                # 未指定具体部署时默认取最新一次（排障最常用）
                data = self._api(http, "GET", f"/services/{sid}/deploys", token, params={"limit": 1}) or []
                if not data:
                    raise ConnectorError(f"服务 {sid} 暂无部署记录。", code="not_found")
                dep_id = str((data[0].get("deploy") or {}).get("id") or "")
            d = self._api(http, "GET", f"/services/{sid}/deploys/{dep_id}", token) or {}
            out = self._sum_deploy(d)
            out["service_id"] = sid
            out["repo"] = (d.get("commit") or {}).get("repo")
            return out
        if op == "logs":
            lim = min(100, max(1, int(params.get("limit") or 30)))
            oid = self._owner_id(token, http)
            # 多拉一些本地按关键词/级别过滤后再截取，保证过滤结果够用
            fetch = min(200, max(lim, lim * 4 if (params.get("query") or params.get("state")) else lim))
            raw = self._api(http, "GET", "/logs", token,
                            params={"ownerId": oid, "resource": sid, "limit": fetch})
            rows = (raw or {}).get("logs") if isinstance(raw, dict) else (raw or [])
            rows = [r for r in (rows or []) if isinstance(r, dict)]
            kw = str(params.get("query") or "").strip().lower()
            lvl = str(params.get("state") or "").strip().lower()
            items = []
            for r in rows:
                labels = {str(l.get("name")): str(l.get("value")) for l in (r.get("labels") or []) if isinstance(l, dict)}
                message = str(r.get("message") or "")
                level = labels.get("level") or ""
                if kw and kw not in message.lower():
                    continue
                if lvl and lvl not in level.lower():
                    continue
                items.append({"timestamp": r.get("timestamp"), "level": level, "type": labels.get("type"), "message": message[:600]})
            # 优先返回最新日志（按时间戳倒序）
            items.sort(key=lambda x: str(x.get("timestamp") or ""), reverse=True)
            return {"service_id": sid, "count": len(items[:lim]), "logs": items[:lim]}
        raise ConnectorError(f"Render 不支持只读操作「{op}」。", code="bad_request")

    def action(self, op: str, params: dict[str, Any], token: str, http: HttpClient) -> Any:
        op = str(op or "").lower()
        if not str(token or "").strip():
            raise ConnectorError("尚未配置 Render API Key，无法执行写操作。", code="config")
        ref = params.get("resource") or params.get("target") or params.get("repo")
        sid = self._service_id(ref, token, http)
        if op == "trigger_deploy":
            body: dict[str, Any] = {}
            if str(params.get("state") or "").lower() in ("clear", "clear_cache"):
                body["clearCache"] = "clear"
            d = self._api(http, "POST", f"/services/{sid}/deploys", token, body=body) or {}
            return {"ok": True, "service_id": sid, "deploy": self._sum_deploy(d.get("deploy") or d)}
        if op == "restart_service":
            self._api(http, "POST", f"/services/{sid}/restart", token, body={})
            return {"ok": True, "service_id": sid, "detail": "已发起服务重启请求"}
        if op == "suspend_service":
            self._api(http, "POST", f"/services/{sid}/suspend", token, body={})
            return {"ok": True, "service_id": sid, "detail": "已暂停服务（线上访问将中断，需手动恢复）"}
        if op == "resume_service":
            self._api(http, "POST", f"/services/{sid}/resume", token, body={})
            return {"ok": True, "service_id": sid, "detail": "已恢复服务"}
        raise ConnectorError(f"Render 不支持写操作「{op}」。", code="bad_request")


render_connector = RenderConnector()
register_connector(render_connector)
