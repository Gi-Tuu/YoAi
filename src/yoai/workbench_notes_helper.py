"""便利贴子进程执行脚本（仅由 WorkbenchStore 以子进程方式调用，不直接面向用户）。

设计要点：
- 只 import 标准库 + 外部 wechat-notice 的 wn 包（wn 零第三方依赖）；
- 内部所有 print 全部重定向吞掉，只往真实 stdout 输出一行结果 JSON，绝不污染协议；
- 不调用 app.start_background()（不起后台定时线程），改完状态立即关库退出；
- 同步/采集时禁用 _announce_new，避免模型或面板同步触发外部企微/邮件推送骚扰；
- 写操作返回 {ok, result, board}，让调用方一次拿到操作结果与最新面板数据。
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import time
from pathlib import Path

_REAL_STDOUT = sys.stdout


def _build_app(wn_dir: str, need_source_dir: bool = False):
    wn_path = Path(wn_dir).resolve()
    if not wn_path.is_dir():
        raise FileNotFoundError(f"便利贴目录不存在：{wn_dir}")
    os.chdir(str(wn_path))
    if str(wn_path) not in sys.path:
        sys.path.insert(0, str(wn_path))
    from wn.config import load_config
    from wn.cli import _build
    from wn.web import WNApp

    cfg = load_config(str(wn_path / "config.toml"))
    # 读列表/改状态/写便签只操作 wn.db 与本地规则，不读解密后的微信库文件。
    # 若解密目录暂时不存在，指向 wn 根目录兜底，避免纯读写便利贴被 build_source 拦截。
    src_cfg = cfg.data.get("source") if isinstance(cfg.data.get("source"), dict) else None
    if src_cfg is not None:
        raw_src = str(src_cfg.get("path") or "./decrypted")
        resolved_src = cfg.resolve(raw_src)
        if not resolved_src.exists():
            if need_source_dir:
                raise FileNotFoundError(
                    f"解密目录不存在：{resolved_src}。请先点「同步微信库」拉取最新数据，或检查 config.toml 的 source.path")
            src_cfg["path"] = str(wn_path)

    source, store, llm, pipeline, notifier, tax = _build(cfg)
    app = WNApp(pipeline, store, cfg, notifier=notifier, taxonomy=tax)
    app.rulepack = getattr(pipeline, "rulepack", None)
    return app, store


def _board(app, include_dismissed: bool = True) -> dict:
    posts = app.posts_payload(include_dismissed=include_dismissed)
    notes = app.store.all_notes()
    by_cat: dict[str, int] = {}
    for p in posts:
        if p.get("dismissed"):
            continue
        k = p.get("label") or p.get("category") or "其他"
        by_cat[k] = by_cat.get(k, 0) + 1
    active = [p for p in posts if not p.get("dismissed")]
    stats = {
        "total": len(active),
        "notices": app.store.count(),
        "todo": len([p for p in active if p.get("needs_action")
                     and p.get("status") == "pending" and not p.get("expired")]),
        "incomplete": len([p for p in active if p.get("issues")
                           and p.get("status") == "pending"]),
        "expired": len([p for p in active if p.get("expired")
                        and p.get("status") == "pending"]),
        "done": len([p for p in active if p.get("status") == "done"]),
        "dismissed": len([p for p in posts if p.get("dismissed")]),
        "by_category": by_cat,
    }
    try:
        raw_cats = app.taxonomy.to_dict()
        if isinstance(raw_cats, dict):
            categories = {
                "categories": [
                    {k: c.get(k) for k in ("key", "label", "icon", "action", "priority")}
                    for c in (raw_cats.get("categories") or []) if isinstance(c, dict)
                ]
            }
        else:
            categories = {}
    except Exception:  # noqa: BLE001
        categories = {}
    return {
        "posts": posts,
        "notes": notes,
        "stats": stats,
        "categories": categories,
        "ts": time.time(),
    }


def _set_status(app, item_id: str, status: str) -> dict:
    if status not in ("pending", "done", "dismissed"):
        raise ValueError(f"不支持的状态：{status}（应为 pending/done/dismissed）")
    item_id = str(item_id or "").strip()
    if not item_id:
        raise ValueError("缺少便利贴 id")
    store = app.store
    post = store.get_post(item_id)
    if post is None:
        post = app._find_dismissed_post(item_id)
    if post is not None:
        pid = post["id"]
        with app._lock:
            store.set_post_status(pid, status)
            for mid in post.get("member_ids") or []:
                store.set_status(mid, status)
            app._rebuild_posts_locked()
        return {"scope": "post", "id": pid, "status": status,
                "title": post.get("title") or "", "members": len(post.get("member_ids") or [])}
    # 兼容传单条通知 id
    n = store.get(item_id)
    if n is not None:
        with app._lock:
            store.set_status(item_id, status)
            app._rebuild_posts_locked()
        return {"scope": "notice", "id": item_id, "status": status}
    raise ValueError(f"找不到便利贴或通知：{item_id}")


def _run(payload: dict) -> dict:
    action = str(payload.get("action") or "board")
    wn_dir = str(payload.get("wn_dir") or "")
    args = payload.get("args") or {}
    need_source = action == "sync" and not bool(args.get("refresh_db", False))
    app, store = _build_app(wn_dir, need_source_dir=need_source)
    try:
        if action == "board":
            b = _board(app, include_dismissed=bool(args.get("include_dismissed", True)))
            return {"ok": True, "data": b}

        if action == "status":
            r = _set_status(app, str(args.get("id") or ""), str(args.get("status") or ""))
            return {"ok": True, "result": r, "board": _board(app)}

        if action == "note_add":
            pid = str(args.get("post_id") or "").strip()
            text = str(args.get("text") or "").strip()
            kind = str(args.get("kind") or "note").strip() or "note"
            if kind not in ("note", "ask"):
                kind = "note"
            if not pid or not text:
                raise ValueError("补充便签需要 post_id 和非空 text")
            note = store.add_note(pid, text, kind, author=str(args.get("author") or "YoAi"))
            return {"ok": True, "result": {"note": note, "post_id": pid}, "board": _board(app)}

        if action == "note_resolve":
            nid = str(args.get("id") or "").strip()
            if not nid:
                raise ValueError("缺少便签 id")
            resolved = bool(args.get("resolved", True))
            store.resolve_note(nid, resolved)
            return {"ok": True, "result": {"id": nid, "resolved": resolved}, "board": _board(app)}

        if action == "note_delete":
            nid = str(args.get("id") or "").strip()
            if not nid:
                raise ValueError("缺少便签 id")
            store.delete_note(nid)
            return {"ok": True, "result": {"id": nid, "deleted": True}, "board": _board(app)}

        if action == "sync":
            full = bool(args.get("full", False))
            refresh_db = bool(args.get("refresh_db", False))
            # 不向外推送新帖通知（不骚扰企微/邮件）
            app._announce_new = lambda: None  # type: ignore[method-assign]
            if refresh_db:
                from wn.refresh import build_runner
                runner = build_runner(app.config, cwd=str(Path(wn_dir).resolve()))
                res, stats = app.refresh_once(runner, force=True)
                if not getattr(res, "ok", False):
                    msg = getattr(res, "message", "") or "刷新明文库失败（请确认微信已登录）"
                    return {"ok": False, "error": str(msg), "board": _board(app)}
                out_stats = stats if isinstance(stats, dict) else {}
            else:
                # 只扫描已解密明文库，不跑外部解密命令，稳定不挑微信登录状态
                out_stats = app.run_once(full=full)
            return {"ok": True, "result": {"stats": out_stats}, "board": _board(app)}

        raise ValueError(f"未知便利贴操作：{action}")
    finally:
        try:
            store.close()
        except Exception:  # noqa: BLE001
            pass


def main() -> None:
    try:
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        _REAL_STDOUT.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        pass

    def _emit(obj: dict) -> None:
        _REAL_STDOUT.buffer.write((json.dumps(obj, ensure_ascii=False, default=str) + "\n").encode("utf-8"))
        _REAL_STDOUT.buffer.flush()

    try:
        raw = sys.stdin.buffer.read().decode("utf-8", "replace")
        payload = json.loads(raw or "{}")
    except Exception as e:  # noqa: BLE001
        _emit({"ok": False, "error": f"请求解析失败：{e}"})
        return

    buf = io.StringIO()
    err_buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err_buf):
            result = _run(payload)
    except BaseException as e:  # noqa: BLE001  包含内部 sys.exit 抛出的 SystemExit
        import traceback
        tb = traceback.format_exc(limit=6)
        tail = buf.getvalue()[-300:] + err_buf.getvalue()[-300:]
        result = {"ok": False, "error": f"{type(e).__name__}: {e}" + (f" | 内部日志: {tail}" if tail else ""),
                  "trace": tb[-800:]}
    _emit(result)


if __name__ == "__main__":
    main()
