"""原版工作台界面的本地 API 分发器（无 HTTP 端口、无桥进程）。

保留原版界面的完整交互：原版前端通过 window.fetch 发起的 `/api/...` 请求
由前端桥脚本转为 postMessage -> 主 runtime IPC (`workbench.request` op="api")
进入本模块，直接调用 WorkbenchStore 与内嵌 wn 包的原版 Handler 处理。
"""
from __future__ import annotations

import base64
import io
import json
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlsplit

# 便利贴原版 API 路径前缀（wn.web.Handler 原生支持的路由）
_NOTES_API_PREFIXES = (
    "/api/posts", "/api/post-status", "/api/status", "/api/categories",
    "/api/notices", "/api/stats", "/api/license", "/api/notes",
    "/api/note-add", "/api/note-delete", "/api/note-resolve",
    "/api/run", "/api/notify-test", "/api/llm-config", "/api/llm-test",
    "/api/rooms",
)


class _Headers(dict):
    """大小写不敏感的请求头容器，模拟 email.message.Message 的 get 行为。"""

    def get(self, key: str, default: Any = None) -> Any:  # type: ignore[override]
        kl = str(key).lower()
        for k, v in self.items():
            if str(k).lower() == kl:
                return v
        return default


class WorkbenchApi:
    """把原版界面的 /api/... 请求映射到原生 WorkbenchStore / wn 内存 Handler。"""

    def __init__(self, store: Any) -> None:
        self.store = store
        self._notes_init_lock = threading.Lock()
        self._notes_call_lock = threading.RLock()
        self._notes_runtime: SimpleNamespace | None = None

    # ------------------------------------------------------------------ 入口

    def handle(self, method: str, path: str, body: Any = None) -> dict[str, Any]:
        method = str(method or "GET").upper()
        raw_path = str(path or "/")
        sp = urlsplit(raw_path)
        clean = sp.path
        qs = parse_qs(sp.query)

        payload: dict[str, Any] = {}
        if isinstance(body, dict):
            payload = body
        elif isinstance(body, str) and body.strip():
            try:
                parsed = json.loads(body)
                if isinstance(parsed, dict):
                    payload = parsed
            except Exception:  # noqa: BLE001
                payload = {}

        try:
            if clean == "/api/keys" and method == "GET":
                return self._json(self._keys_list())
            if clean == "/api/keys/save" and method == "POST":
                return self._json(self._keys_save(payload))
            if clean == "/api/keys/move" and method == "POST":
                return self._json(self._keys_move(payload))
            if clean == "/api/keys/delete" and method == "POST":
                return self._json(self._keys_delete(payload))

            if clean == "/api/memos" and method == "GET":
                return self._json(self._memos_list())
            if clean == "/api/memo/save" and method == "POST":
                return self._json(self._memo_save(payload))
            if clean == "/api/memo/delete" and method == "POST":
                return self._json(self._memo_delete(payload))
            if clean == "/api/memo/pin" and method == "POST":
                return self._json(self._memo_pin(payload))
            if clean == "/api/memo/pick" and method == "POST":
                return self._json(self._memo_pick())
            if clean == "/api/memo/import" and method == "POST":
                return self._json(self._memo_import(payload))

            if clean == "/api/traffic" and method == "GET":
                force = qs.get("force", [""])[0] in ("1", "true", "yes")
                platform = (qs.get("platform") or ["github"])[0].strip().lower()
                if platform == "gitee":
                    return self._json(self.store.traffic.cached(force=force, platform="gitee"))
                data = self.store.traffic.cached(force=force)
                return self._json(data)
            if clean == "/api/traffic/config" and method == "GET":
                platform = (qs.get("platform") or ["github"])[0].strip().lower()
                if platform == "gitee":
                    cv = dict(self.store.traffic.config_view(platform="gitee"))
                    cv.pop("token_masked", None)
                    return self._json(cv)
                cfg = self.store.traffic.load_config()
                return self._json({
                    "repos": list(cfg.get("repos") or []),
                    "token": str(cfg.get("token") or ""),
                    "refresh": int(cfg.get("refresh") or 300),
                })
            if clean == "/api/traffic/config" and method == "POST":
                return self._json(self._traffic_save_config(payload))
            if clean == "/api/traffic/snapshot" and method == "POST":
                return self._json(self._traffic_snapshot(payload))
            if clean == "/api/traffic/stars" and method == "GET":
                repo = (qs.get("repo") or [""])[0]
                platform = (qs.get("platform") or ["github"])[0].strip().lower()
                if platform == "gitee":
                    return self._json(self.store.traffic.stars_payload(repo, platform="gitee"))
                return self._json(self.store.traffic.stars_payload(repo))
            if clean == "/api/avatar" and method == "GET":
                url = (qs.get("u") or [""])[0]
                ctype, data = self.store.traffic.avatar_bytes(url)
                return {
                    "status": 200,
                    "ctype": ctype or "image/png",
                    "b64": base64.b64encode(data).decode("ascii"),
                }

            if any(clean == p or clean.startswith(p + "/") for p in _NOTES_API_PREFIXES):
                if not self.store.notes_enabled():
                    return self._json({"error": "微信便利贴已停用（请在设置页打开「微信便利贴」开关）"}, status=403)
                status, ctype, raw_bytes = self._notes_call(method, raw_path, payload)
                if "json" in (ctype or "").lower():
                    try:
                        data = json.loads(raw_bytes.decode("utf-8")) if raw_bytes else {}
                    except Exception:  # noqa: BLE001
                        data = {"raw": raw_bytes.decode("utf-8", errors="replace")}
                    if method == "POST" and 200 <= status < 300:
                        self.store._notify("notes")
                    return self._json(data, status=status)
                return {
                    "status": status,
                    "ctype": ctype or "application/octet-stream",
                    "b64": base64.b64encode(raw_bytes).decode("ascii"),
                }
        except ValueError as exc:
            return self._json({"ok": False, "error": str(exc)}, status=400)
        except Exception as exc:  # noqa: BLE001
            return self._json({"ok": False, "error": str(exc) or type(exc).__name__}, status=500)

        return self._json({"error": f"未知接口：{method} {clean}"}, status=404)

    @staticmethod
    def _json(data: Any, status: int = 200) -> dict[str, Any]:
        return {"status": int(status), "ctype": "application/json; charset=utf-8", "data": data}

    # ------------------------------------------------------------- 钥匙 keys

    def _keys_list(self) -> dict[str, Any]:
        st = self.store
        with st._keys_lock:
            items = [dict(x) for x in st._keys_read_unlocked()]
        out = []
        for it in items:
            k = str(it.get("key") or "")
            out.append({
                "id": str(it.get("id") or ""),
                "name": str(it.get("name") or ""),
                "service": str(it.get("service") or "未分组") or "未分组",
                "key": k,
                "note": str(it.get("note") or ""),
                "at": int(it.get("at") or 0),
            })
        return {"ok": True, "items": out}

    def _keys_save(self, body: dict[str, Any]) -> dict[str, Any]:
        st = self.store
        name = str(body.get("name") or "").strip()[:60]
        key = str(body.get("key") or "").strip()
        if not name:
            raise ValueError("填一下名称")
        if not key:
            raise ValueError("填一下钥匙本身")
        service = str(body.get("service") or "").strip()[:40] or "未分组"
        note = str(body.get("note") or "").strip()
        kid = str(body.get("id") or "").strip()
        with st._keys_lock:
            items = st._keys_read_unlocked()
            cur: dict[str, Any] | None = None
            if kid:
                cur = next((x for x in items if str(x.get("id")) == kid), None)
            if cur is None:
                kid = f"k{int(time.time() * 1000)}"
                cur = {"id": kid, "name": name, "key": key, "service": service, "note": note}
                items.insert(0, cur)
            else:
                cur.update({"name": name, "key": key, "service": service, "note": note})
                cur["at"] = int(time.time())
            st._keys_write_unlocked(items)
            saved_id = str(cur["id"])
        st._notify("keys")
        return {"ok": True, "id": saved_id}

    def _keys_move(self, body: dict[str, Any]) -> dict[str, Any]:
        st = self.store
        kid = str(body.get("id") or "")
        before = str(body.get("before") or "")
        after = str(body.get("after") or "")
        with st._keys_lock:
            items = st._keys_read_unlocked()
            idx = next((i for i, x in enumerate(items) if str(x.get("id")) == kid), -1)
            if idx >= 0:
                item = items.pop(idx)
                insert_at = len(items)
                if before:
                    for i, x in enumerate(items):
                        if str(x.get("id")) == before:
                            insert_at = i
                            break
                elif after:
                    for i, x in enumerate(items):
                        if str(x.get("id")) == after:
                            insert_at = i + 1
                            break
                items.insert(insert_at, item)
                st._keys_write_unlocked(items)
            ids = [str(x.get("id")) for x in items]
        st._notify("keys")
        return {"ok": True, "ids": ids}

    def _keys_delete(self, body: dict[str, Any]) -> dict[str, Any]:
        st = self.store
        kid = str(body.get("id") or "")
        with st._keys_lock:
            items = st._keys_read_unlocked()
            kept = [x for x in items if str(x.get("id")) != kid]
            if len(kept) != len(items):
                st._keys_write_unlocked(kept)
        st._notify("keys")
        return {"ok": True}

    # ------------------------------------------------------------- 备忘 memos

    def _memos_list(self) -> dict[str, Any]:
        st = self.store
        return {"ok": True, "items": st.memos_list(), "dir": str(st._memos_dir())}

    def _memo_save(self, body: dict[str, Any]) -> dict[str, Any]:
        st = self.store
        res = st.memo_save(
            title=body.get("title") if "title" in body else None,
            body=body.get("body") if "body" in body else None,
            tags=body.get("tags") if "tags" in body else None,
            pinned=body.get("pinned") if isinstance(body.get("pinned"), bool) else None,
            memo_id=str(body.get("id") or ""),
            source=body.get("source") if body.get("source") is not None else None,
        )
        mid = str(res.get("id") or "")
        full = st.memo_get(mid) or res
        return {
            "ok": True, "id": mid,
            "title": full.get("title", ""), "tags": full.get("tags", ""),
            "created": full.get("created", 0), "updated": full.get("updated", 0),
        }

    def _memo_delete(self, body: dict[str, Any]) -> dict[str, Any]:
        st = self.store
        mid = str(body.get("id") or "")
        try:
            st.memo_delete(mid)
        except ValueError:
            pass
        return {"ok": True}

    def _memo_pin(self, body: dict[str, Any]) -> dict[str, Any]:
        st = self.store
        mid = str(body.get("id") or "")
        pinned = bool(body.get("pinned"))
        res = st.memo_save(memo_id=mid, pinned=pinned)
        return {"ok": True, "pinned": bool(res.get("pinned", pinned))}

    def _memo_pick(self) -> dict[str, Any]:
        st = self.store
        selected = str(st.pick_directory() or "").strip()
        if not selected:
            return {"ok": False, "error": "没选"}
        files = st.memo_scan(selected)
        return {"ok": True, "dir": str(Path(selected)), "files": files}

    def _memo_import(self, body: dict[str, Any]) -> dict[str, Any]:
        st = self.store
        dirpath = str(body.get("dir") or "")
        names = [str(x) for x in (body.get("files") or [])]
        made = st.memo_import(dirpath, names)
        return {"ok": True, "made": made, "count": len(made), "imported": len(made)}

    # ------------------------------------------------------------ 流量 traffic

    def _traffic_save_config(self, body: dict[str, Any]) -> dict[str, Any]:
        st = self.store
        platform = str(body.get("platform") or "github").strip().lower()
        if platform == "gitee":
            saved = st.traffic.save_config(
                repos=body.get("repos"),
                token=body.get("token") if body.get("token") is not None else None,
                refresh=body.get("refresh"),
                platform="gitee",
            )
            st._notify("traffic")
            return {
                "ok": True,
                "platform": "gitee",
                "repos": list(saved.get("repos") or []),
                "refresh": int(saved.get("refresh") or 300),
                "token_source": saved.get("token_source") or "",
            }
        st.traffic.save_config(
            repos=body.get("repos"),
            token=body.get("token") if body.get("token") is not None else None,
            refresh=body.get("refresh"),
        )
        cfg = st.traffic.load_config()
        st._notify("traffic")
        return {
            "ok": True,
            "repos": list(cfg.get("repos") or []),
            "refresh": int(cfg.get("refresh") or 300),
        }

    def _traffic_snapshot(self, body: dict[str, Any]) -> dict[str, Any]:
        st = self.store
        repo = str(body.get("repo") or "")
        if str(body.get("platform") or "").strip().lower() == "gitee":
            res = st.traffic.snapshot_now(repo, platform="gitee")
        else:
            res = st.traffic.snapshot_now(repo)
        results = res.get("results") or []
        st._notify("traffic")
        if not results:
            return {"ok": False, "error": "没有可保存的仓库"}
        if len(results) == 1:
            r = results[0]
            out = {
                "ok": bool(r.get("ok")), "count": r.get("count"),
                "status": r.get("status"), "last": r.get("last"),
            }
            if r.get("error"):
                out["error"] = r["error"]
            return out
        ok_all = all(bool(r.get("ok")) for r in results)
        out: dict[str, Any] = {"ok": ok_all, "count": sum(int(r.get("count") or 0) for r in results if r.get("count") is not None), "results": results}
        return out

    # ------------------------------------------------------------ 便利贴 wn

    def _ensure_notes_runtime(self) -> SimpleNamespace:
        with self._notes_init_lock:
            if self._notes_runtime is not None:
                return self._notes_runtime
            notes_dir = Path(self.store.notes_dir)
            if not (notes_dir / "wn").is_dir():
                raise ValueError(f"便利贴源码目录不存在：{notes_dir}")
            notes_str = str(notes_dir)
            if notes_str not in sys.path:
                sys.path.insert(0, notes_str)

            from wn.categories import build_taxonomy  # noqa: PLC0415
            from wn.config import load_config  # noqa: PLC0415
            from wn.extract import Pipeline, PipelineConfig  # noqa: PLC0415
            from wn.license import License  # noqa: PLC0415
            from wn.llm import LLMClient  # noqa: PLC0415
            from wn.notify import Notifier  # noqa: PLC0415
            from wn.rulepack import RulePack  # noqa: PLC0415
            from wn.source import build_source  # noqa: PLC0415
            from wn.store import Store  # noqa: PLC0415
            from wn.web import WNApp, make_handler  # noqa: PLC0415

            cfg = load_config(str(notes_dir / "config.toml"))
            src_cfg = cfg.section("source")
            source = build_source(
                src_cfg.get("type", "wechat-db"),
                cfg.resolve(str(src_cfg.get("path", "./decrypted"))),
            )
            db_raw = cfg.get("database", default="./data/wn.db")
            if isinstance(db_raw, dict):
                db_raw = db_raw.get("path", "./data/wn.db")
            store = Store(cfg.resolve(str(db_raw)))

            llm_cfg = cfg.section("llm")
            llm = LLMClient.from_config(llm_cfg, store=store) if llm_cfg.get("enabled") else None
            lic = License.check(cfg)
            if not lic.valid or lic.plan != "pro":
                # 与原版一致：非有效授权关闭 AI 复核，本地规则功能不受影响
                if not lic.valid:
                    llm = None
            elif llm is not None and not llm.enabled:
                llm = None

            f = cfg.section("filter")
            pcfg = PipelineConfig(
                llm_enabled=bool(llm and llm.enabled and lic.valid),
                llm_review_issues=bool(llm_cfg.get("review_issues", True)),
                llm_min_confidence=float(llm_cfg.get("min_confidence", 0.5)),
                llm_max_calls_per_run=int(llm_cfg.get("max_calls_per_run", 50)),
                llm_budget_seconds=float(llm_cfg.get("budget_seconds", 20) or 20),
                llm_timeout=float(llm_cfg.get("timeout", 15) or 15),
                only_talkers=list(f.get("only_talkers", []) or []),
                skip_self=bool(f.get("skip_self", False)),
                skip_social=bool(f.get("skip_social", True)),
                skip_ads=bool(f.get("skip_ads", False)),
                post_similarity=float(f.get("post_similarity", 0.30)),
                rescan_days=max(0, int(f.get("rescan_days", 7))),
            )
            pack = RulePack.builtin()
            taxonomy = build_taxonomy(cfg.section("categories"), pack)
            pipeline = Pipeline(source, store, llm, pcfg, getattr(source, "room_names", {}), taxonomy)
            pipeline.rulepack = pack
            pipeline.license = lic
            notifier = Notifier(cfg.section("notify"))
            app = WNApp(pipeline, store, cfg, notifier=notifier, taxonomy=taxonomy)
            # 只作为本地内存后端：绝不启动 scheduler / reminder 后台循环、绝不开 HTTP socket
            app.token = ""
            handler_cls = make_handler(app)
            self._notes_runtime = SimpleNamespace(app=app, store=store, handler_cls=handler_cls)
            return self._notes_runtime

    def _notes_call(self, method: str, raw_path: str, payload: dict[str, Any]) -> tuple[int, str, bytes]:
        rt = self._ensure_notes_runtime()
        HandlerCls = rt.handler_cls
        with self._notes_call_lock:
            raw_body = json.dumps(payload, ensure_ascii=False).encode("utf-8") if method != "GET" else b""
            h = object.__new__(HandlerCls)
            h._extra_headers = []
            h.command = method
            h.path = raw_path
            h.headers = _Headers({"Content-Length": str(len(raw_body)), "Content-Type": "application/json"})
            h.rfile = io.BytesIO(raw_body)
            h.wfile = io.BytesIO()
            state = {"status": 200, "ctype": "application/json; charset=utf-8"}

            def _send_response(code: int, message: Any = None) -> None:  # noqa: ANN001
                state["status"] = int(code)

            def _send_header(k: str, v: str) -> None:
                if str(k).lower() == "content-type":
                    state["ctype"] = str(v)

            h.send_response = _send_response
            h.send_header = _send_header
            h.end_headers = lambda: None
            if method == "GET":
                h.do_GET()
            elif method == "POST":
                h.do_POST()
            else:
                return 405, "application/json; charset=utf-8", b'{"error":"method not allowed"}'
            return state["status"], state["ctype"], h.wfile.getvalue()


_API_SINGLETON: WorkbenchApi | None = None
_API_LOCK = threading.Lock()


def get_workbench_api(store: Any | None = None) -> WorkbenchApi:
    global _API_SINGLETON
    with _API_LOCK:
        if _API_SINGLETON is None or (store is not None and _API_SINGLETON.store is not store):
            from yoai.workbench_store import get_workbench_store  # noqa: PLC0415
            _API_SINGLETON = WorkbenchApi(store or get_workbench_store())
        return _API_SINGLETON
