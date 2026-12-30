"""画布作品导出与归档（zip 作品包 / 项目目录 / 工作台备忘录）。

安全约束：
- 只复制画布存储根目录内已登记的素材文件；
- 导出的清单与说明里绝不包含 API Key 明文，key_ref 只还原为钥匙名称展示。
"""
from __future__ import annotations

import json
import re
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any

from yoai.canvas_store import CanvasStore

_SENS_RE = re.compile(r"(api[_-]?key|secret|token|password|passwd|authorization|access[_-]?key|private[_-]?key|credential)", re.I)


def _key_names() -> dict[str, str]:
    try:
        from yoai.workbench_store import get_workbench_store
        return {str(k.get("id")): str(k.get("name") or "") for k in get_workbench_store().keys_list(reveal=False)}
    except Exception:
        return {}


def _redact_text(s: str) -> str:
    return re.sub(r"(?:sk-|ghp_|gho_|xox[bap]-)[A-Za-z0-9_\-]{10,}", "[REDACTED_KEY]", s)


def _clean_value(v: Any, key_map: dict[str, str]) -> Any:
    if isinstance(v, dict):
        return _clean_meta(v, key_map)
    if isinstance(v, list):
        return [_clean_value(x, key_map) for x in v]
    if isinstance(v, str):
        return _redact_text(v)
    return v


def _clean_meta(meta: dict[str, Any], key_map: dict[str, str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in (meta or {}).items():
        kl = str(k).lower()
        if (_SENS_RE.search(str(k)) or kl in ("key", "auth", "monkey_key")) and kl != "monkey":
            continue
        if k == "key_ref" and v:
            out["channel_key_name"] = key_map.get(str(v), str(v))
            continue
        out[k] = _clean_value(v, key_map)
    return out


def _collect_targets(board: dict[str, Any], node_ids: list[str] | None) -> list[dict[str, Any]]:
    if node_ids:
        want = set(str(x) for x in node_ids)
        ns = [n for n in board["nodes"] if n["id"] in want]
    else:
        ns = list(board["nodes"])
    # 若选中的包含分组框，自动带上分组内的卡片
    ids = {n["id"] for n in ns}
    for n in list(ns):
        if n["type"] == "group":
            mids = (n.get("meta") or {}).get("member_ids")
            if isinstance(mids, list):
                ids.update(str(x) for x in mids)
    ns = [n for n in board["nodes"] if n["id"] in ids and n["type"] != "group"]
    return sorted(ns, key=lambda n: (n["x"], n["y"]))


def _safe_name(s: str, fallback: str = "item") -> str:
    t = re.sub(r'[\\/:*?"<>|\r\n]+', "_", str(s or "").strip()).strip(". ")
    return (t[:48] or fallback)


def export_zip_package(store: CanvasStore, board_id: str, node_ids: list[str] | None = None) -> dict[str, Any]:
    b = store.get_board(board_id)
    targets = _collect_targets(b, node_ids)
    if not targets:
        raise ValueError("没有可导出的卡片（请先选中卡片，或确认画布不为空）")
    key_map = _key_names()
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    exp_dir = store.root / "exports"
    exp_dir.mkdir(parents=True, exist_ok=True)
    zip_name = f"{_safe_name(b['title'], 'canvas')}_{ts}.zip"
    zip_path = exp_dir / zip_name

    copied_map: dict[str, str] = {}  # src abs str -> zip internal rel
    node_files: dict[str, list[str]] = {}
    counter = 0

    def _add_file(zf: zipfile.ZipFile, abs_path: Path, category: str) -> str:
        nonlocal counter
        key = str(abs_path.resolve())
        if key in copied_map:
            return copied_map[key]
        counter += 1
        arc = f"{category}/{counter:03d}_{_safe_name(abs_path.stem, 'file')}{abs_path.suffix.lower()}"
        zf.write(abs_path, arc)
        copied_map[key] = arc
        return arc

    manifest_nodes = []
    lines_md = [f"# {b['title']} · 作品导出包", "", f"导出时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}", f"卡片数量：{len(targets)}", ""]
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for n in targets:
            entry: dict[str, Any] = {
                "id": n["id"], "type": n["type"], "title": n.get("title") or "",
                "prompt": n.get("prompt") or "", "note": n.get("text") or "",
                "meta": _clean_meta(n.get("meta") or {}, key_map), "files": [],
            }
            cand: list[tuple[str, Any]] = [(n.get("asset") or "", n["type"])]
            m = n.get("meta") or {}
            for k in ("blend", "stl", "obj"):
                if m.get(k):
                    cand.append((m[k], "model3d"))
            if isinstance(m.get("renders"), list):
                for r in m["renders"]:
                    cand.append((r, "image"))

            added: list[str] = []
            seen_rel: set[str] = set()
            for rel, ntype in cand:
                if not rel or not isinstance(rel, str) or rel in seen_rel:
                    continue
                seen_rel.add(rel)
                try:
                    p = store.resolve_asset_path(rel)
                except Exception:
                    continue
                if not p.is_file():
                    continue
                ext = p.suffix.lower()
                cat = "models3d" if ext in (".glb", ".gltf", ".blend", ".stl", ".obj") else ("videos" if ext in (".mp4", ".webm", ".mov", ".mkv") else "images")
                added.append(_add_file(zf, p, cat))
            entry["files"] = added
            node_files[n["id"]] = added
            manifest_nodes.append(entry)
            lines_md.append(f"## {entry['title']}（{entry['type']}）")
            if entry["prompt"]:
                lines_md.append(f"- 提示词：{entry['prompt']}")
            if entry["note"]:
                lines_md.append(f"- 备注：{entry['note']}")
            for f in added:
                lines_md.append(f"- 文件：`{f}`")
            lines_md.append("")

        id_set = {n["id"] for n in targets}
        edges = [{"from": e["from"], "to": e["to"], "label": e.get("label") or ""} for e in b["edges"] if e["from"] in id_set and e["to"] in id_set]
        lines_md.append("## 血缘关系（来源 → 产物）")
        title_by_id = {n["id"]: n["title"] for n in targets}
        for e in edges:
            lines_md.append(f"- {title_by_id.get(e['from'], e['from'])} → {title_by_id.get(e['to'], e['to'])}" + (f"（{e['label']}）" if e["label"] else ""))

        manifest = {
            "format": "yoai-canvas-export/v1",
            "board_id": b["id"], "board_title": b["title"],
            "exported_at": datetime.now().isoformat(timespec="seconds"),
            "node_count": len(targets), "nodes": manifest_nodes, "edges": edges,
        }
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        zf.writestr("作品说明.md", "\n".join(lines_md))

    return {"ok": True, "zip_path": str(zip_path), "node_count": len(targets), "file_count": len(copied_map), "size": zip_path.stat().st_size}


def archive_to_project(store: CanvasStore, board_id: str, node_ids: list[str] | None, project_path: str, project_name: str = "") -> dict[str, Any]:
    proj_dir = Path(project_path).expanduser().resolve()
    if not proj_dir.is_dir():
        raise ValueError(f"项目目录不存在：{project_path}")
    b = store.get_board(board_id)
    targets = _collect_targets(b, node_ids)
    if not targets:
        raise ValueError("没有可归档的卡片")
    folder_name = f"{_safe_name(b['title'], 'canvas')}_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    out_dir = proj_dir / "canvas-assets" / folder_name
    out_dir.mkdir(parents=True, exist_ok=True)

    key_map = _key_names()
    items_out = []
    lines_md = [f"# 画布作品归档 · {b['title']}", "", f"来源画布：{b['title']}（{b['id']}）", f"归档时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}", f"目标项目：{project_name or proj_dir.name}", ""]
    seen_src: set[str] = set()
    for n in targets:
        copied: list[str] = []
        rels = [n.get("asset")] + [ (n.get("meta") or {}).get(k) for k in ("blend", "stl", "obj") ]
        for rel in rels:
            if not rel or not isinstance(rel, str):
                continue
            try:
                src = store.resolve_asset_path(rel)
            except Exception:
                continue
            key_s = str(src)
            if not src.is_file() or key_s in seen_src:
                continue
            seen_src.add(key_s)
            dst = out_dir / src.name
            if dst.exists():
                dst = out_dir / f"{src.stem}_{len(copied)}{src.suffix}"
            dst.write_bytes(src.read_bytes())
            copied.append(dst.name)
        meta_clean = _clean_meta(n.get("meta") or {}, key_map)
        items_out.append({"id": n["id"], "type": n["type"], "title": n.get("title") or "", "prompt": n.get("prompt") or "", "note": n.get("text") or "", "files": copied, "meta": meta_clean})
        lines_md.append(f"- **{n.get('title') or n['type']}**：{n.get('prompt') or n.get('text') or ''} → {', '.join(copied) or '纯文本卡片'}")

    (out_dir / "manifest.json").write_text(json.dumps({"board_id": b["id"], "board_title": b["title"], "items": items_out}, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "README.md").write_text("\n".join(lines_md) + "\n", encoding="utf-8")
    return {"ok": True, "dir": str(out_dir), "project_name": project_name or proj_dir.name, "item_count": len(items_out)}


def archive_to_workbench_memo(store: CanvasStore, board_id: str, node_ids: list[str] | None) -> dict[str, Any]:
    b = store.get_board(board_id)
    targets = _collect_targets(b, node_ids)
    if not targets:
        raise ValueError("没有可归档的卡片")
    key_map = _key_names()
    lines = [
        f"来源画布：{b['title']}（board_id={b['id']}）",
        f"归档时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        "",
    ]
    for n in targets:
        m = _clean_meta(n.get("meta") or {}, key_map)
        ap = ""
        if n.get("asset"):
            try:
                ap = str(store.resolve_asset_path(n["asset"]))
            except Exception:
                ap = str(n["asset"])
        lines.append(f"### {n.get('title') or n['type']} [{n['type']}]")
        if n.get("prompt"):
            lines.append(f"提示词：{n['prompt']}")
        if n.get("text"):
            lines.append(f"备注：{n['text'][:300]}")
        if m.get("model"):
            lines.append(f"模型：{m['model']}")
        if ap:
            lines.append(f"本地文件：{ap}")
        lines.append("")
    from yoai.workbench_store import get_workbench_store
    memo = get_workbench_store().memo_save(title=f"画布作品 · {b['title']}（{len(targets)} 项）", body="\n".join(lines))
    return {"ok": True, "memo_id": str((memo or {}).get("id") or (memo or {}).get("meta", {}).get("id") or ""), "item_count": len(targets), "memo": memo}
