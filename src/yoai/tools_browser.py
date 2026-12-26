"""DOM 级浏览器自动化工具（合并为单工具 `browser_ctl`，基于本机 Edge/Chrome CDP，2026-12-26）。

不依赖 Playwright / Selenium、不下载额外浏览器内核：直接用内嵌 Python 已有的
websockets.sync.client 通过 Chrome DevTools Protocol 控制本机 Edge / Chrome。
特性：
- 独立持久化 user-data-dir（cookie 登录态保留）与独立调试端口，不影响用户日常主浏览器。
- 浏览器 GUI 窗口正常显示（用户可扫码/登录/人工过验证码），但不产生额外 cmd 黑窗。
- 文本快照（带 ref 编号的可交互元素列表 + 正文摘要）供模型按编号点击/填写，不靠像素猜位置；
  click/type 执行后自动返回最新快照，节省模型轮次。
"""
from __future__ import annotations

import base64
import json
import shutil
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from yai_core import build_spec

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_HTTP_TIMEOUT = 4.0
_DEFAULT_PORT = 19222
_STATE: dict[str, Any] = {"target_id": None, "ws_url": None}
_LOCK = threading.RLock()


def _find_browser_exe() -> str | None:
    import os
    env = os.environ.get("YOAI_BROWSER_EXE")
    if env and Path(env).exists():
        return env
    candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ]
    for c in candidates:
        if Path(c).exists():
            return c
    for name in ("msedge", "chrome"):
        p = shutil.which(name)
        if p:
            return p
    return None


def _http_json(port: int, endpoint: str, method: str = "GET", timeout: float = _HTTP_TIMEOUT) -> Any:
    req = urllib.request.Request(f"http://127.0.0.1:{port}{endpoint}", method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        return json.loads(raw) if raw.strip() else {}


def _ensure_browser(port: int, profile_dir: Path) -> dict[str, Any]:
    try:
        return _http_json(port, "/json/version", timeout=1.5)
    except Exception:
        pass
    exe = _find_browser_exe()
    if not exe:
        raise RuntimeError("未找到本机 Edge 或 Chrome 浏览器，无法启动浏览器自动化")
    profile_dir.mkdir(parents=True, exist_ok=True)
    cmd = [
        exe,
        f"--remote-debugging-port={port}",
        f"--user-data-dir={profile_dir}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-blink-features=AutomationControlled",
        "--start-maximized",
        "about:blank",
    ]
    subprocess.Popen(cmd, creationflags=_NO_WINDOW)
    deadline = time.time() + 15
    while time.time() < deadline:
        try:
            return _http_json(port, "/json/version", timeout=1.5)
        except Exception:
            time.sleep(0.4)
    raise RuntimeError(f"浏览器已尝试启动但 CDP 端口 {port} 未就绪（可能被其它进程占用）")


def _page_targets(port: int) -> list[dict[str, Any]]:
    items = _http_json(port, "/json/list")
    if isinstance(items, list):
        return [t for t in items if t.get("type") == "page"]
    return []


def _resolve_ws_url(port: int, target_id: str | None = None) -> str:
    targets = _page_targets(port)
    if not targets:
        # 主动新建一个空白页
        info = _http_json(port, "/json/new?about:blank", method="PUT")
        if not info.get("webSocketDebuggerUrl"):
            raise RuntimeError("浏览器无可用标签页，新建空白页失败")
        _STATE["target_id"] = info.get("id")
        _STATE["ws_url"] = info["webSocketDebuggerUrl"]
        return _STATE["ws_url"]
    chosen = None
    want = target_id or _STATE.get("target_id")
    if want:
        for t in targets:
            if t.get("id") == want:
                chosen = t
                break
    if chosen is None:
        # 优先选择非 about:blank 的已有业务页面，否则第一个
        for t in targets:
            if not str(t.get("url", "")).startswith("about:"):
                chosen = t
                break
        chosen = chosen or targets[0]
    _STATE["target_id"] = chosen.get("id")
    _STATE["ws_url"] = chosen["webSocketDebuggerUrl"]
    return _STATE["ws_url"]


def _cdp_call(ws_url: str, commands: list[tuple[str, dict[str, Any]]], timeout_s: float = 15.0) -> list[Any]:
    """在同一页面会话内顺序执行若干 CDP 命令，返回结果列表。"""
    from websockets.sync.client import connect

    results: list[Any] = []
    with connect(ws_url, max_size=32 * 1024 * 1024, open_timeout=timeout_s, close_timeout=3) as ws:
        for cid, (method, params) in enumerate(commands, start=1):
            ws.send(json.dumps({"id": cid, "method": method, "params": params}))
            deadline = time.time() + timeout_s
            while True:
                remaining = deadline - time.time()
                if remaining <= 0:
                    raise TimeoutError(f"CDP {method} 响应超时")
                msg = json.loads(ws.recv(timeout=remaining))
                if msg.get("id") != cid:
                    continue  # 忽略事件推送
                if "error" in msg:
                    raise RuntimeError(f"CDP {method} 返回错误：{msg['error']}")
                results.append(msg.get("result", {}))
                break
    return results


_SNAPSHOT_JS = r"""
(function() {
  const selector = "a[href], button, input:not([type=hidden]), textarea, select, summary, [role='button'], [role='link'], [contenteditable='true']";
  const all = Array.from(document.querySelectorAll(selector));
  const vis = [];
  for (const el of all) {
    const r = el.getBoundingClientRect();
    const st = window.getComputedStyle(el);
    if ((r.width > 0 || r.height > 0) && st.visibility !== 'hidden' && st.display !== 'none') {
      vis.push(el);
    }
    if (vis.length >= 160) break;
  }
  window.__yoaiEls = vis;
  const items = vis.map((el, idx) => {
    const tag = el.tagName.toLowerCase();
    const type = el.getAttribute('type') || '';
    let text = (el.innerText || el.value || el.getAttribute('placeholder') || el.getAttribute('aria-label') || el.getAttribute('title') || '').trim();
    if (text.length > 60) text = text.slice(0, 60) + '…';
    const href = tag === 'a' ? (el.getAttribute('href') || '').slice(0, 90) : '';
    const o = {ref: idx + 1, tag: tag + (type ? ':' + type : ''), text: text};
    if (href) o.href = href;
    return o;
  });
  const bodyText = (document.body ? document.body.innerText : '') || '';
  return {title: document.title || '', url: location.href, elements: items,
          text: bodyText.slice(0, __MAX_TEXT__), total_elements: all.length, shown_elements: items.length};
})()
"""


def _snapshot_cmd(max_text: int) -> tuple[str, dict[str, Any]]:
    js = _SNAPSHOT_JS.replace("__MAX_TEXT__", str(max_text))
    return ("Runtime.evaluate", {"expression": js, "returnByValue": True})


def _extract_eval_value(res: dict[str, Any]) -> Any:
    result = res.get("result", {})
    if result.get("subtype") == "error":
        raise RuntimeError(f"页面脚本执行出错：{result.get('description', '')[:200]}")
    return result.get("value")


def _safe_url(url: str) -> str:
    u = (url or "").strip()
    if not u:
        return "about:blank"
    if u == "about:blank":
        return u
    parsed = urllib.parse.urlparse(u)
    # Windows 盘符绝对路径（如 E:\daily\cat.html）会被 urlparse 误判为 scheme='e'：自动转 file://
    if len(u) >= 3 and u[1] == ":" and u[0].isalpha() or u.startswith("\\\\"):
        u = __import__("pathlib").Path(u).resolve().as_uri()
        parsed = urllib.parse.urlparse(u)
    if parsed.scheme not in ("http", "https"):
        if parsed.scheme == "file":
            from pathlib import Path
            raw_path = urllib.parse.unquote(parsed.path or "")
            if raw_path.startswith("/") and len(raw_path) >= 3 and raw_path[2] == ":":
                raw_path = raw_path[1:]
            p = Path(raw_path)
            if not p.is_file():
                raise ValueError(f"本地预览文件不存在：{p}")
            from yoai.tools_shell import _LOCAL_PREVIEW_EXTS
            if p.suffix.lower() not in _LOCAL_PREVIEW_EXTS:
                raise ValueError(f"仅支持 http/https 或白名单本地预览文件（svg/html/图片/pdf/txt/md），不支持该后缀：{p.suffix}")
            return p.resolve().as_uri()
        raise ValueError(f"browser_ctl 只允许打开 http/https 链接或本地预览文件 file://，收到：{u}")
    return u


def browser_tool_specs(
    root: str | Path | None = None,
    data_dir: Any = None,
    project_root: str | Path | None = None,
    cdp_port: int | None = None,
) -> list[Any]:
    import os

    base_root = Path(root or Path.cwd()).resolve()
    base_root.mkdir(parents=True, exist_ok=True)
    roots = [base_root]
    if project_root:
        pr = Path(project_root).resolve()
        if pr.exists() and pr not in roots:
            roots.append(pr)

    port = int(cdp_port or os.environ.get("YOAI_BROWSER_CDP_PORT") or _DEFAULT_PORT)
    if data_dir:
        profile_dir = Path(data_dir) / "browser_profile"
    else:
        profile_dir = base_root.parent / "browser_profile"

    def _out_file(raw: str) -> Path:
        p = Path(raw.strip())
        rp = p.resolve() if p.is_absolute() else (base_root / p).resolve()
        if not any(rp.is_relative_to(r) for r in roots):
            raise ValueError(f"截图保存路径 {rp} 不在允许工作目录内")
        if rp.suffix.lower() != ".png":
            rp = rp.with_suffix(".png")
        return rp

    def browser_ctl(
        action: str,
        url: str = "",
        ref: int = 0,
        text: str = "",
        submit: bool = False,
        key: str = "",
        direction: str = "down",
        path: str = "",
        target_id: str = "",
        max_chars: int = 3500,
    ) -> str:
        """控制本机浏览器执行网页操作（DOM 级，不猜像素坐标，结果自动附带最新页面快照）。

        工作流程：open(url) 打开网页 → 返回的元素列表里每个可点击/可输入元素都有 ref 编号 →
        用 click(ref=编号) 或 type(ref=编号, text="要输入的文字", submit=True 是否回车提交) 操作，
        每次操作后会自动返回最新页面快照，无需重复 snapshot。找不到目标元素时再调用 snapshot 刷新编号。
        action 取值：open(打开 url，支持 http/https 及本地 HTML/SVG/图片 file:/// 路径预览渲染) / snapshot(刷新当前页快照) /
        click(点 ref) / type(向 ref 输入 text，submit 是否回车) / press(按键盘 key，如 Enter/Escape/Tab) /
        scroll(direction: down/up/top/bottom) / screenshot(保存截图到工作区 path，可配合 open 截图检查 SVG/网页渲染效果) /
        tabs(列出所有标签页) / switch(切换标签页 target_id)。
        """
        try:
            act = (action or "").strip().lower()
            cap = max(500, min(int(max_chars or 3500), 12000))
            # 先做无副作用的参数/落点校验，避免无效参数触发拉起浏览器窗口
            safe_open_url = _safe_url(url or "about:blank") if act == "open" else ""
            pre_out_file = _out_file(path or f"browser_screenshot_{int(time.time())}.png") if act == "screenshot" else None
            with _LOCK:
                _ensure_browser(port, profile_dir)

                if act == "open":
                    safe = safe_open_url
                    try:
                        info = _http_json(port, f"/json/new?{urllib.parse.quote(safe, safe=':/?#[]@!$&()*+,;=%')}", method="PUT")
                    except Exception:
                        info = _http_json(port, f"/json/new?{urllib.parse.quote(safe, safe=':/?#[]@!$&()*+,;=%')}")
                    ws_url = info.get("webSocketDebuggerUrl") or _resolve_ws_url(port, info.get("id"))
                    _STATE["target_id"] = info.get("id")
                    _STATE["ws_url"] = ws_url
                    time.sleep(1.8)
                    res = _cdp_call(ws_url, [("Page.enable", {}), _snapshot_cmd(cap)], timeout_s=15)
                    snap = _extract_eval_value(res[-1]) or {}
                    return json.dumps({"ok": True, "action": act, "target_id": _STATE["target_id"], **snap}, ensure_ascii=False)

                ws_url = _resolve_ws_url(port, target_id or None)

                if act == "tabs":
                    tabs = [{"target_id": t.get("id"), "title": t.get("title", ""), "url": t.get("url", ""),
                             "active": t.get("id") == _STATE.get("target_id")} for t in _page_targets(port)]
                    return json.dumps({"ok": True, "action": act, "tabs": tabs}, ensure_ascii=False)

                if act == "switch":
                    if not target_id:
                        return json.dumps({"ok": False, "error": "switch 需要传 target_id（先调 action='tabs' 获取）"}, ensure_ascii=False)
                    ws_url = _resolve_ws_url(port, target_id)

                if act in ("snapshot", "switch"):
                    res = _cdp_call(ws_url, [("Page.enable", {}), _snapshot_cmd(cap)], timeout_s=15)
                    snap = _extract_eval_value(res[-1]) or {}
                    return json.dumps({"ok": True, "action": act, "target_id": _STATE["target_id"], **snap}, ensure_ascii=False)

                if act == "click":
                    if int(ref) < 1:
                        return json.dumps({"ok": False, "error": "click 需要传元素编号 ref（来自 snapshot 的 ref 字段）"}, ensure_ascii=False)
                    js = (
                        f"(function(){{const el=(window.__yoaiEls||[])[{int(ref)-1}];"
                        "if(!el) return {found:false};"
                        "el.scrollIntoView({block:'center',behavior:'instant'});el.click();"
                        "return {found:true, tag:el.tagName};})()"
                    )
                    res = _cdp_call(ws_url, [("Runtime.evaluate", {"expression": js, "returnByValue": True})])
                    clicked = _extract_eval_value(res[0]) or {}
                    if not clicked.get("found"):
                        return json.dumps({"ok": False, "error": f"找不到 ref={ref} 的元素（页面可能已变化），请先调 action='snapshot' 刷新编号"}, ensure_ascii=False)
                    time.sleep(1.3)
                    # 点击可能触发页面跳转，重新解析活动页再取快照
                    ws_url2 = _resolve_ws_url(port, _STATE["target_id"])
                    try:
                        res2 = _cdp_call(ws_url2, [_snapshot_cmd(cap)], timeout_s=15)
                        snap = _extract_eval_value(res2[0]) or {}
                    except Exception:
                        time.sleep(1.0)
                        ws_url3 = _resolve_ws_url(port, None)
                        res3 = _cdp_call(ws_url3, [_snapshot_cmd(cap)], timeout_s=15)
                        snap = _extract_eval_value(res3[0]) or {}
                    return json.dumps({"ok": True, "action": act, "clicked_ref": int(ref), **snap}, ensure_ascii=False)

                if act == "type":
                    if int(ref) < 1:
                        return json.dumps({"ok": False, "error": "type 需要传输入框编号 ref"}, ensure_ascii=False)
                    js = (
                        f"(function(){{const el=(window.__yoaiEls||[])[{int(ref)-1}];"
                        "if(!el) return {found:false};el.focus();el.scrollIntoView({block:'center'});"
                        f"const val={json.dumps(text)};"
                        "if(el.isContentEditable){el.innerText=val;}else{"
                        "const proto=el.tagName==='TEXTAREA'?window.HTMLTextAreaElement.prototype:window.HTMLInputElement.prototype;"
                        "const desc=Object.getOwnPropertyDescriptor(proto,'value');if(desc&&desc.set){desc.set.call(el,val);}else{el.value=val;}}"
                        "el.dispatchEvent(new Event('input',{bubbles:true}));el.dispatchEvent(new Event('change',{bubbles:true}));"
                        "return {found:true};})()"
                    )
                    res = _cdp_call(ws_url, [("Runtime.evaluate", {"expression": js, "returnByValue": True})])
                    typed = _extract_eval_value(res[0]) or {}
                    if not typed.get("found"):
                        return json.dumps({"ok": False, "error": f"找不到 ref={ref} 的输入元素，请先 snapshot 刷新编号"}, ensure_ascii=False)
                    if submit:
                        _press_enter(ws_url)
                        time.sleep(1.5)
                    else:
                        time.sleep(0.4)
                    res2 = _cdp_call(ws_url, [_snapshot_cmd(cap)], timeout_s=15)
                    snap = _extract_eval_value(res2[0]) or {}
                    return json.dumps({"ok": True, "action": act, "typed_ref": int(ref), "submitted": bool(submit), **snap}, ensure_ascii=False)

                if act == "press":
                    k = (key or "Enter").strip()
                    _press_key_cdp(ws_url, k)
                    time.sleep(1.0)
                    res2 = _cdp_call(ws_url, [_snapshot_cmd(cap)], timeout_s=15)
                    snap = _extract_eval_value(res2[0]) or {}
                    return json.dumps({"ok": True, "action": act, "key": k, **snap}, ensure_ascii=False)

                if act == "scroll":
                    d = (direction or "down").strip().lower()
                    if d in ("top", "bottom"):
                        js = f"window.scrollTo(0, {0 if d == 'top' else 'document.documentElement.scrollHeight'}); 'scrolled'"
                    else:
                        dy = -800 if d == "up" else 800
                        js = f"window.scrollBy(0, {dy}); 'scrolled'"
                    _cdp_call(ws_url, [("Runtime.evaluate", {"expression": js, "returnByValue": True})])
                    time.sleep(0.6)
                    res2 = _cdp_call(ws_url, [_snapshot_cmd(cap)], timeout_s=15)
                    snap = _extract_eval_value(res2[0]) or {}
                    return json.dumps({"ok": True, "action": act, "direction": d, **snap}, ensure_ascii=False)

                if act == "screenshot":
                    out = pre_out_file
                    out.parent.mkdir(parents=True, exist_ok=True)
                    res = _cdp_call(ws_url, [("Page.captureScreenshot", {"format": "png", "fromSurface": True})], timeout_s=20)
                    b64 = res[0].get("data", "")
                    out.write_bytes(base64.b64decode(b64))
                    return json.dumps({"ok": True, "action": act, "path": str(out), "bytes": out.stat().st_size}, ensure_ascii=False)

            return json.dumps({
                "ok": False,
                "error": f"未知 action={action!r}。支持：open / snapshot / click / type / press / scroll / screenshot / tabs / switch",
            }, ensure_ascii=False)
        except Exception as exc:  # noqa: BLE001
            return json.dumps({
                "ok": False, "action": action,
                "error": f"{type(exc).__name__}: {exc}",
                "hint": "若页面或标签页已关闭/跳转，先调 action='tabs' 查看或 action='open' 重新打开目标 URL。",
            }, ensure_ascii=False)

    spec = build_spec(browser_ctl)
    from dataclasses import replace as _dc_replace
    schema = dict(spec.input_schema)
    props = {k: dict(v) for k, v in (schema.get("properties") or {}).items()}
    param_hints = {
        "action": "操作：open(打开url) / snapshot(快照) / click(点ref) / type(输入text,可submit回车) / press(按键key) / scroll(direction) / screenshot(截图存path) / tabs / switch(target_id)",
        "url": "open 目标：http(s) 网址，或本地 HTML/SVG/图片绝对路径（自动转 file:// 预览渲染）",
        "ref": "click/type 的元素编号（来自快照列表）",
        "text": "type 要输入的文字",
        "submit": "type 后是否回车提交",
        "key": "press 的按键名，如 Enter/Escape/Tab",
        "direction": "scroll 方向：down/up/top/bottom",
        "path": "screenshot 截图保存路径（工作区内）",
        "target_id": "switch 的目标标签页 id",
        "max_chars": "快照最大字符数，默认 3500",
    }
    for k, txt in param_hints.items():
        if k in props:
            props[k]["description"] = txt
    schema["properties"] = props
    return [_dc_replace(
        spec,
        description=(
            "控制本机浏览器执行网页操作（DOM 级，不猜像素坐标，结果自动附带最新页面快照）。"
            "open 可打开网页或本地 HTML/SVG/图片预览，screenshot 可截图检查渲染效果。"
        ),
        input_schema=schema,
    )]


def _press_enter(ws_url: str) -> None:
    _press_key_cdp(ws_url, "Enter")


def _press_key_cdp(ws_url: str, key: str) -> None:
    mapping = {
        "enter": ("Enter", "Enter", 13, "\r"),
        "tab": ("Tab", "Tab", 9, ""),
        "escape": ("Escape", "Escape", 27, ""),
        "backspace": ("Backspace", "Backspace", 8, ""),
        "arrowup": ("ArrowUp", "ArrowUp", 38, ""),
        "arrowdown": ("ArrowDown", "ArrowDown", 40, ""),
        "arrowleft": ("ArrowLeft", "ArrowLeft", 37, ""),
        "arrowright": ("ArrowRight", "ArrowRight", 39, ""),
        " ": (" ", "Space", 32, " "),
    }
    k, code, vk, text = mapping.get(key.lower(), (key, key, ord(key[0]) if len(key) == 1 else 0, key if len(key) == 1 else ""))
    params_down: dict[str, Any] = {"type": "keyDown", "key": k, "code": code, "windowsVirtualKeyCode": vk}
    if text:
        params_down["text"] = text
    params_up = {"type": "keyUp", "key": k, "code": code, "windowsVirtualKeyCode": vk}
    _cdp_call(ws_url, [("Input.dispatchKeyEvent", params_down), ("Input.dispatchKeyEvent", params_up)], timeout_s=10)
