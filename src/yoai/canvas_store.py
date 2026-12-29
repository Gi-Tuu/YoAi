"""YoAi 原生无限画布存储层（canvas_store）。

设计原则：
- 画布工程为本地 JSON（boards/<id>.json），图片/视频/3D 模型等媒体二进制统一存放在 assets/<board_id>/，
  绝不把 base64 塞进画布 JSON；
- 与私人工作台一致：界面（runtime_canvas）与智能体原生工具（tools_canvas）共用同一单例与同一把 RLock，
  任何变更通过监听器广播 canvas.changed；
- 密钥只存引用（key_ref id/name），画布文件里永不落密钥明文。
"""
from __future__ import annotations

import base64
import io
import json
import mimetypes
import os
import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

_STORE_SINGLETON: "CanvasStore | None" = None
_STORE_LOCK = threading.Lock()
_STORE_PROVIDER: Callable[[], "CanvasStore"] | None = None

_ALLOWED_NODE_TYPES = {"note", "prompt", "image", "video", "model3d", "sequence"}
# 画布内可接受导入的媒体扩展名（白名单）
_ALLOWED_MEDIA_EXTS = {
    ".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp",
    ".mp4", ".webm", ".mov", ".mkv",
    ".glb", ".gltf", ".obj", ".stl",
}


def default_canvas_dir(data_dir: str | Path | None = None) -> Path:
    env = os.environ.get("YOAI_CANVAS_DIR", "").strip()
    if env:
        return Path(env).expanduser().resolve()
    if data_dir:
        return (Path(data_dir).expanduser() / "canvas").resolve()
    roaming = os.environ.get("APPDATA", "").strip()
    if roaming:
        return (Path(roaming) / "com.yoai.desktop" / "data" / "canvas").resolve()
    return (Path.home() / ".config" / "yoai" / "data" / "canvas").resolve()


def _now() -> float:
    return time.time()


def _uid(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def _safe_float(v: Any, default: float) -> float:
    try:
        f = float(v)
        if f != f or f in (float("inf"), float("-inf")):
            return default
        return f
    except (TypeError, ValueError):
        return default


def _atomic_write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".{uuid.uuid4().hex[:6]}.tmp")
    data = json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def _norm_node(raw: dict[str, Any]) -> dict[str, Any]:
    ntype = str(raw.get("type") or "note")
    if ntype not in _ALLOWED_NODE_TYPES:
        ntype = "note"
    w = min(960.0, max(180.0, _safe_float(raw.get("w"), 320.0)))
    h = min(900.0, max(120.0, _safe_float(raw.get("h"), 220.0)))
    task = raw.get("task") if isinstance(raw.get("task"), dict) else None
    meta = raw.get("meta") if isinstance(raw.get("meta"), dict) else {}
    return {
        "id": str(raw.get("id") or _uid("n")),
        "type": ntype,
        "title": str(raw.get("title") or "")[:200],
        "text": str(raw.get("text") or "")[:20000],
        "prompt": str(raw.get("prompt") or "")[:8000],
        "x": round(_safe_float(raw.get("x"), 0.0), 2),
        "y": round(_safe_float(raw.get("y"), 0.0), 2),
        "w": round(w, 2),
        "h": round(h, 2),
        "asset": str(raw["asset"]) if raw.get("asset") else None,
        "poster": str(raw["poster"]) if raw.get("poster") else None,
        "meta": meta,
        "task": task,
    }


def _norm_edge(raw: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(raw.get("id") or _uid("e")),
        "from": str(raw.get("from") or ""),
        "to": str(raw.get("to") or ""),
        "label": str(raw.get("label") or "")[:120],
    }


class CanvasStore:
    def __init__(self, root: str | Path | None = None, data_dir: str | Path | None = None) -> None:
        self.root = default_canvas_dir(data_dir) if root is None else Path(root).expanduser().resolve()
        self.boards_dir = self.root / "boards"
        self.assets_dir = self.root / "assets"
        self.thumbs_dir = self.root / ".thumbs"
        self.boards_dir.mkdir(parents=True, exist_ok=True)
        self.assets_dir.mkdir(parents=True, exist_ok=True)
        self.thumbs_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._listeners: list[Callable[[str], None]] = []

    # ------------------------------------------------------------------
    # 监听与通知
    # ------------------------------------------------------------------
    def add_listener(self, fn: Callable[[str], None]) -> None:
        with self._lock:
            if fn not in self._listeners:
                self._listeners.append(fn)

    def remove_listener(self, fn: Callable[[str], None]) -> None:
        with self._lock:
            if fn in self._listeners:
                self._listeners.remove(fn)

    def _notify(self, board_id: str) -> None:
        for fn in list(self._listeners):
            try:
                fn(board_id)
            except Exception:
                pass

    # ------------------------------------------------------------------
    # 路径与索引
    # ------------------------------------------------------------------
    def _board_path(self, board_id: str) -> Path:
        bid = str(board_id or "").strip()
        if not bid or not bid.replace("_", "").isalnum():
            raise ValueError(f"非法画布 id：{bid!r}")
        return self.boards_dir / f"{bid}.json"

    def _index_path(self) -> Path:
        return self.root / "index.json"

    def _read_index(self) -> list[dict[str, Any]]:
        p = self._index_path()
        if not p.exists():
            return []
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            return [x for x in data if isinstance(x, dict) and x.get("id")] if isinstance(data, list) else []
        except Exception:
            return []

    def _write_index(self, items: list[dict[str, Any]]) -> None:
        _atomic_write_json(self._index_path(), items)

    def _touch_index(self, board_id: str, title: str | None = None) -> None:
        items = self._read_index()
        now = int(_now())
        found = False
        for it in items:
            if it.get("id") == board_id:
                it["updated_at"] = now
                if title is not None:
                    it["title"] = title[:120] or "未命名画布"
                found = True
                break
        if not found:
            items.append({"id": board_id, "title": (title or "未命名画布")[:120], "created_at": now, "updated_at": now})
        items.sort(key=lambda x: int(x.get("updated_at") or 0), reverse=True)
        self._write_index(items)

    def resolve_asset_path(self, asset_rel: str) -> Path:
        """把画布内相对路径解析为绝对路径，严格限制在本画布存储根目录内（防目录穿越）。"""
        rel = str(asset_rel or "").replace("\\", "/").lstrip("/")
        if not rel or ".." in rel.split("/"):
            raise ValueError("非法素材路径")
        p = (self.root / rel).resolve()
        if not str(p).startswith(str(self.root.resolve()) + os.sep):
            raise ValueError("素材路径越界")
        return p

    # ------------------------------------------------------------------
    # 画布 CRUD
    # ------------------------------------------------------------------
    def list_boards(self) -> list[dict[str, Any]]:
        with self._lock:
            items = self._read_index()
            valid_ids = {p.stem for p in self.boards_dir.glob("*.json")}
            filtered = [it for it in items if it.get("id") in valid_ids]
            known = {it["id"] for it in filtered}
            for vid in valid_ids - known:
                filtered.append({"id": vid, "title": vid, "created_at": 0, "updated_at": 0})
            if not items and not filtered:
                # 首次使用自动建一块带轻引导的画布
                return [self._create_board_unlocked("我的创作画布", starter=True)]
            filtered.sort(key=lambda x: int(x.get("updated_at") or 0), reverse=True)
            return filtered

    def create_board(self, title: str = "未命名画布", starter: bool = False) -> dict[str, Any]:
        with self._lock:
            info = self._create_board_unlocked(title or "未命名画布", starter=starter)
            self._notify("index")
            return info

    def _create_board_unlocked(self, title: str, starter: bool = False) -> dict[str, Any]:
        bid = _uid("b")
        now = int(_now())
        board = {
            "id": bid,
            "title": title[:120] or "未命名画布",
            "created_at": now,
            "updated_at": now,
            "viewport": {"x": 60.0, "y": 40.0, "k": 1.0},
            "nodes": [],
            "edges": [],
        }
        if starter:
            board["nodes"] = [
                _norm_node({
                    "id": _uid("n"), "type": "note", "title": "欢迎来到创作画布",
                    "text": "这里是放作品的地方，不是节点编辑器。\n\n· 双击空白处新建便签，右键或顶部按钮新建生图 / 建模任务\n· 把图片、视频文件直接拖进画布\n· 从卡片右缘的小圆点拉线到另一张卡，表示「参考来源」",
                    "x": 40, "y": 40, "w": 330, "h": 210,
                }),
                _norm_node({
                    "id": _uid("n"), "type": "note", "title": "一句话指挥 YoAi",
                    "text": "你也可以直接在聊天里跟我说：\n「在画布上建一个机械臂 3D 模型」\n「把画布左边那张参考图改成赛博朋克夜景」\n我会直接在同一张画布上放结果。",
                    "x": 410, "y": 40, "w": 320, "h": 210,
                }),
            ]
        _atomic_write_json(self._board_path(bid), board)
        self._touch_index(bid, board["title"])
        return {"id": bid, "title": board["title"], "created_at": now, "updated_at": now}

    def rename_board(self, board_id: str, title: str) -> dict[str, Any]:
        with self._lock:
            b = self.get_board(board_id)
            b["title"] = (title or "未命名画布").strip()[:120] or "未命名画布"
            b["updated_at"] = int(_now())
            _atomic_write_json(self._board_path(b["id"]), b)
            self._touch_index(b["id"], b["title"])
            self._notify(b["id"])
            return {"id": b["id"], "title": b["title"]}

    def delete_board(self, board_id: str) -> dict[str, Any]:
        with self._lock:
            p = self._board_path(board_id)
            bid = p.stem
            if p.exists():
                p.unlink()
            items = [it for it in self._read_index() if it.get("id") != bid]
            self._write_index(items)
            # 同步清理该画布专属素材目录（严格限定在 assets_dir 子路径下）
            adir = (self.assets_dir / bid).resolve()
            if str(adir).startswith(str(self.assets_dir.resolve()) + os.sep) and adir.exists():
                shutil.rmtree(adir, ignore_errors=True)
            for t in self.thumbs_dir.glob(f"{bid}_*"):
                try:
                    t.unlink()
                except OSError:
                    pass
            self._notify("index")
            self._notify(bid)
            return {"deleted": bid}

    def get_board(self, board_id: str = "") -> dict[str, Any]:
        with self._lock:
            bid = str(board_id or "").strip()
            if not bid:
                items = self.list_boards()
                bid = items[0]["id"]
            p = self._board_path(bid)
            if not p.exists():
                # 前端带着旧 id 请求但画布被删了：建一块同 id 新画布兜底（仅当 id 合法）
                self._board_path(bid)
                now = int(_now())
                board = {"id": bid, "title": "创作画布", "created_at": now, "updated_at": now,
                         "viewport": {"x": 60.0, "y": 40.0, "k": 1.0}, "nodes": [], "edges": []}
                _atomic_write_json(p, board)
                self._touch_index(bid, board["title"])
            data = json.loads(p.read_text(encoding="utf-8"))
            data.setdefault("viewport", {"x": 0.0, "y": 0.0, "k": 1.0})
            data["nodes"] = [_norm_node(n) for n in data.get("nodes") or [] if isinstance(n, dict)]
            ids = {n["id"] for n in data["nodes"]}
            data["edges"] = [_norm_edge(e) for e in data.get("edges") or []
                             if isinstance(e, dict) and e.get("from") in ids and e.get("to") in ids]
            return data

    def save_board(self, board_id: str, board: dict[str, Any]) -> dict[str, Any]:
        """整体保存画布布局（前端防抖持久化用）。

        合并策略：若后台某节点任务正在 running，而前端传来的旧快照不是 running，
        保留服务端最新 task 字段，防止后台任务状态被旧快照覆盖。
        """
        with self._lock:
            cur = self.get_board(board_id)
            cur_task = {n["id"]: n.get("task") for n in cur["nodes"]}
            nodes = [_norm_node(n) for n in (board.get("nodes") or []) if isinstance(n, dict)]
            for n in nodes:
                ct = cur_task.get(n["id"])
                if isinstance(ct, dict) and ct.get("status") == "running":
                    nt = n.get("task")
                    if not (isinstance(nt, dict) and nt.get("status") == "running"):
                        n["task"] = ct
            # 防并发覆盖：用户删卡/删连线均走 remove_node/remove_edge 直接改服务端。
            # 因此服务端存在、而前端防抖快照里缺失的节点与连线，属于前端尚未拉到的新增内容
            # （例如 agent 刚建的卡），合并保留而不是被旧快照抹掉。
            for old_n in cur["nodes"]:
                if old_n["id"] not in {n["id"] for n in nodes}:
                    nodes.append(old_n)
            ids = {n["id"] for n in nodes}
            vp = board.get("viewport") if isinstance(board.get("viewport"), dict) else cur["viewport"]
            merged_edges: dict[str, dict[str, Any]] = {}
            for e in list(cur.get("edges") or []) + list(board.get("edges") or []):
                if isinstance(e, dict):
                    ne = _norm_edge(e)
                    if ne["from"] in ids and ne["to"] in ids and not (
                        ne["from"] == ne["to"]
                    ):
                        key = ne["id"] if ne.get("id") else f"{ne['from']}->{ne['to']}"
                        if not any(x["from"] == ne["from"] and x["to"] == ne["to"] for x in merged_edges.values()):
                            merged_edges[key] = ne
            edges = list(merged_edges.values())
            merged = {
                "id": cur["id"],
                "title": str(board.get("title") or cur["title"])[:120],
                "created_at": cur["created_at"],
                "updated_at": int(_now()),
                "viewport": {
                    "x": round(_safe_float(vp.get("x"), 0.0), 2),
                    "y": round(_safe_float(vp.get("y"), 0.0), 2),
                    "scale": min(3.0, max(0.15, _safe_float(vp.get("scale") if vp.get("scale") is not None else vp.get("k"), 1.0))),
                    "k": min(3.0, max(0.15, _safe_float(vp.get("scale") if vp.get("scale") is not None else vp.get("k"), 1.0))),
                },
                "nodes": nodes,
                "edges": edges,
            }
            _atomic_write_json(self._board_path(cur["id"]), merged)
            self._touch_index(cur["id"], merged["title"])
            return {"ok": True, "updated_at": merged["updated_at"]}

    # ------------------------------------------------------------------
    # 节点与连线细粒度操作（agent 工具与单动作复用）
    # ------------------------------------------------------------------
    def upsert_node(self, board_id: str, node: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            b = self.get_board(board_id)
            norm = _norm_node(node)
            replaced = False
            for i, old in enumerate(b["nodes"]):
                if old["id"] == norm["id"]:
                    b["nodes"][i] = norm
                    replaced = True
                    break
            if not replaced:
                b["nodes"].append(norm)
            b["updated_at"] = int(_now())
            _atomic_write_json(self._board_path(b["id"]), b)
            self._touch_index(b["id"])
            self._notify(b["id"])
            return norm

    def patch_node(self, board_id: str, node_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            b = self.get_board(board_id)
            hit = next((n for n in b["nodes"] if n["id"] == node_id), None)
            if hit is None:
                raise ValueError(f"画布中找不到卡片 {node_id}")
            for k in ("title", "text", "prompt"):
                if k in patch and patch[k] is not None:
                    hit[k] = str(patch[k])
            for k in ("x", "y", "w", "h"):
                if k in patch and patch[k] is not None:
                    hit[k] = round(_safe_float(patch[k], hit[k]), 2)
            for k in ("asset", "poster"):
                if k in patch:
                    hit[k] = str(patch[k]) if patch[k] else None
            if isinstance(patch.get("meta"), dict):
                hit["meta"].update(patch["meta"])
            if isinstance(patch.get("task"), dict) or patch.get("task") is None and "task" in patch:
                hit["task"] = patch["task"]
            b["updated_at"] = int(_now())
            _atomic_write_json(self._board_path(b["id"]), b)
            self._notify(b["id"])
            return hit

    def remove_node(self, board_id: str, node_id: str) -> dict[str, Any]:
        with self._lock:
            b = self.get_board(board_id)
            before = len(b["nodes"])
            b["nodes"] = [n for n in b["nodes"] if n["id"] != node_id]
            b["edges"] = [e for e in b["edges"] if e["from"] != node_id and e["to"] != node_id]
            b["updated_at"] = int(_now())
            _atomic_write_json(self._board_path(b["id"]), b)
            self._notify(b["id"])
            return {"removed": before != len(b["nodes"]), "id": node_id}

    def add_edge(self, board_id: str, from_id: str, to_id: str, label: str = "") -> dict[str, Any]:
        with self._lock:
            if from_id == to_id:
                raise ValueError("不能连接卡片自身")
            b = self.get_board(board_id)
            ids = {n["id"] for n in b["nodes"]}
            if from_id not in ids or to_id not in ids:
                raise ValueError("连线的两端卡片必须都在当前画布上")
            for e in b["edges"]:
                if e["from"] == from_id and e["to"] == to_id:
                    return e
            edge = _norm_edge({"id": _uid("e"), "from": from_id, "to": to_id, "label": label})
            b["edges"].append(edge)
            b["updated_at"] = int(_now())
            _atomic_write_json(self._board_path(b["id"]), b)
            self._notify(b["id"])
            return edge

    def remove_edge(self, board_id: str, edge_id: str) -> dict[str, Any]:
        with self._lock:
            b = self.get_board(board_id)
            b["edges"] = [e for e in b["edges"] if e["id"] != edge_id]
            b["updated_at"] = int(_now())
            _atomic_write_json(self._board_path(b["id"]), b)
            self._notify(b["id"])
            return {"removed": edge_id}

    def set_task(self, board_id: str, node_id: str, status: str, message: str = "") -> None:
        with self._lock:
            b = self.get_board(board_id)
            hit = next((n for n in b["nodes"] if n["id"] == node_id), None)
            if hit is None:
                return
            prev = hit.get("task") if isinstance(hit.get("task"), dict) else {}
            hit["task"] = {
                "status": status,
                "message": message[:300],
                "started_at": prev.get("started_at") or int(_now()),
                "updated_at": int(_now()),
            }
            _atomic_write_json(self._board_path(b["id"]), b)
            self._notify(b["id"])

    # ------------------------------------------------------------------
    # 媒体导入、缩略图与读取（供前端 base64 上传与后台生成产物落盘）
    # ------------------------------------------------------------------
    def asset_dir(self, board_id: str) -> Path:
        return self._board_asset_dir(board_id)

    def rel_path(self, abs_path: str | Path) -> str:
        return Path(abs_path).resolve().relative_to(self.root.resolve()).as_posix()

    def _board_asset_dir(self, board_id: str) -> Path:
        bid = self._board_path(board_id).stem
        d = (self.assets_dir / bid).resolve()
        d.mkdir(parents=True, exist_ok=True)
        return d

    def import_bytes(self, board_id: str, data: bytes, filename: str = "image.png",
                     make_thumb: bool = True) -> dict[str, Any]:
        if not isinstance(data, (bytes, bytearray)) or not data:
            raise ValueError("导入内容为空")
        ext = Path(filename or "").suffix.lower() or ".png"
        if ext not in _ALLOWED_MEDIA_EXTS:
            ext = ".png"
        with self._lock:
            adir = self._board_asset_dir(board_id)
            fname = f"{_uid('m')}{ext}"
            fpath = adir / fname
            fpath.write_bytes(bytes(data))
            rel = fpath.relative_to(self.root).as_posix()
            width, height, poster_rel = None, None, None
            if ext in {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}:
                try:
                    from PIL import Image
                    with Image.open(fpath) as im:
                        width, height = im.size
                except Exception:
                    pass
                if make_thumb:
                    poster_rel = self._make_image_thumb(rel)
            return {"asset": rel, "poster": poster_rel, "width": width, "height": height, "size": len(data)}

    def import_file(self, board_id: str, src_path: str | Path, make_thumb: bool = True) -> dict[str, Any]:
        src = Path(src_path).expanduser().resolve()
        if not src.is_file():
            raise ValueError(f"文件不存在：{src}")
        ext = src.suffix.lower()
        if ext not in _ALLOWED_MEDIA_EXTS:
            raise ValueError(f"不支持的媒体类型 {ext}（支持图片 / mp4 等视频 / glb 等模型）")
        return self.import_bytes(board_id, src.read_bytes(), filename=src.name, make_thumb=make_thumb)

    def _make_image_thumb(self, asset_rel: str, max_side: int = 640) -> str | None:
        """为图片 asset 生成 .jpg 缩略图（缓存到 .thumbs 目录），返回相对 canvas root 的路径。"""
        try:
            from PIL import Image
            src = self.resolve_asset_path(asset_rel)
            thumb_name = f"{src.parent.name}_{src.stem}_{max_side}.jpg"
            tpath = self.thumbs_dir / thumb_name
            if not tpath.exists() or tpath.stat().st_mtime < src.stat().st_mtime:
                with Image.open(src) as im:
                    im = im.convert("RGB")
                    im.thumbnail((max_side, max_side))
                    im.save(tpath, format="JPEG", quality=84, optimize=True)
            return tpath.relative_to(self.root).as_posix()
        except Exception:
            return None

    def poster_for_video(self, asset_rel: str, at_sec: float = 0.0) -> str | None:
        """用 ffmpeg 给视频抽一帧并转为缓存缩略图 asset。"""
        from yoai.canvas_jobs import extract_video_frame
        src = self.resolve_asset_path(asset_rel)
        bid = src.parent.name
        tmp_jpg = self.thumbs_dir / f"{bid}_{src.stem}_raw.jpg"
        try:
            extract_video_frame(src, tmp_jpg, at_sec=at_sec, width=640)
            thumb_name = f"{bid}_{src.stem}_poster.jpg"
            tpath = self.thumbs_dir / thumb_name
            from PIL import Image
            with Image.open(tmp_jpg) as im:
                im.convert("RGB").save(tpath, format="JPEG", quality=84, optimize=True)
            return tpath.relative_to(self.root).as_posix()
        except Exception:
            return None
        finally:
            try:
                tmp_jpg.unlink(missing_ok=True)
            except OSError:
                pass

    def media_data_url(self, asset_rel: str, kind: str = "thumb", max_bytes: int = 120 * 1024 * 1024) -> dict[str, Any]:
        """读取素材并返回 data URL（thumb 走缓存缩略图，full 返回原文件；安全限制路径与大小）。"""
        target_rel = asset_rel
        if kind in ("thumb", "poster"):
            thumb = self._make_image_thumb(asset_rel) if kind == "thumb" else asset_rel
            if thumb:
                target_rel = thumb
        p = self.resolve_asset_path(target_rel)
        if not p.is_file():
            raise ValueError(f"素材文件不存在：{target_rel}")
        size = p.stat().st_size
        if size > max_bytes:
            raise ValueError(f"文件过大（{size / 1048576:.1f} MB），请通过本地文件夹打开")
        raw = p.read_bytes()
        mime = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        if p.suffix.lower() == ".glb":
            mime = "model/gltf-binary"
        b64 = base64.b64encode(raw).decode("ascii")
        return {"data_url": f"data:{mime};base64,{b64}", "size": size, "mime": mime}


def get_canvas_store() -> CanvasStore:
    global _STORE_SINGLETON
    if _STORE_PROVIDER is not None:
        return _STORE_PROVIDER()
    with _STORE_LOCK:
        if _STORE_SINGLETON is None:
            _STORE_SINGLETON = CanvasStore()
        return _STORE_SINGLETON


def set_canvas_store_provider(fn: Callable[[], CanvasStore] | None) -> None:
    global _STORE_PROVIDER
    _STORE_PROVIDER = fn
