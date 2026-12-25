"""YoAi 内嵌私人工作台（流量 / 便利贴 / 钥匙 / 备忘）的本地桥。

直接复用 E:/daily/小工具/Workbench/app.py 的后端接口与数据目录，
只起 127.0.0.1 随机端口的 HTTP 服务，不创建 pywebview 窗口。
启动后向 stdout 打印一行 http://127.0.0.1:PORT，供 Rust 宿主读取。
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import shutil
import socket
import sys
import types
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

# Workbench 的 app.py 顶部 import webview；YoAi 的 Python 环境可能没有装，
# 这里用空模块顶替。我们只调用 HTTP Handler 与数据函数，不需要窗口。
try:  # pragma: no cover - 取决于运行环境
    import webview  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["webview"] = types.ModuleType("webview")


def find_workbench() -> Path:
    """优先用 YoAi 自带的内置包；外部目录只作为旧版开发回退。"""
    candidates = [
        os.environ.get("YOAI_WORKBENCH_DIR", ""),
        Path(__file__).resolve().parent / "workbench_bundle",
        r"E:\daily\小工具\Workbench",
        r"D:\Codex-Projects\Workbench",
    ]
    for item in candidates:
        if not item:
            continue
        path = Path(item)
        if (path / "app.py").is_file() and (path / "ui" / "index.html").is_file():
            return path
    raise SystemExit("找不到内置私人工作台模块（workbench_bundle）")


def legacy_data_dir() -> Path | None:
    for item in (
        os.environ.get("YOAI_WORKBENCH_LEGACY_DATA", ""),
        r"E:\daily\小工具\Workbench\data",
        r"D:\Codex-Projects\Workbench\data",
    ):
        if item and Path(item).is_dir():
            return Path(item)
    return None


def prepare_data_dir() -> Path:
    """数据放到 YoAi 自己的用户目录；首次启动时把旧工作台数据迁过来。"""
    custom = os.environ.get("YOAI_WORKBENCH_DATA")
    local = os.environ.get("LOCALAPPDATA")
    if custom:
        target = Path(custom)
    elif local:
        target = Path(local) / "YoAi" / "workbench-data"
    else:
        target = Path.home() / ".local" / "share" / "yoai" / "workbench-data"
    target.mkdir(parents=True, exist_ok=True)
    (target / "memos").mkdir(exist_ok=True)
    marker = target / ".migrated-from-workbench"
    legacy = legacy_data_dir()
    if legacy and legacy.resolve() != target.resolve() and not marker.exists():
        for item in legacy.iterdir():
            dest = target / item.name
            if dest.exists():
                continue
            try:
                if item.is_dir():
                    shutil.copytree(item, dest)
                elif item.name != "wb-url.txt":
                    shutil.copy2(item, dest)
            except Exception:  # noqa: BLE001
                pass
        try:
            marker.write_text("migrated", encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass
    return target


def load_workbench(wb_dir: Path):
    if str(wb_dir) not in sys.path:
        sys.path.insert(0, str(wb_dir))
    spec = importlib.util.spec_from_file_location("yoai_workbench_app", wb_dir / "app.py")
    if spec is None or spec.loader is None:
        raise SystemExit("无法加载私人工作台 app.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


EMBED_CSS = """
<style id="yoai-embed-style">
  .psb, #sidebar, #cosmos, #boot { display: none !important; }
  html, body { height: 100%; margin: 0; }
  body { width: 100vw; height: 100vh; overflow: hidden; background: var(--paper); }
  main { width: 100%; height: 100%; min-width: 0; }
  main.rise { animation: none !important; opacity: 1 !important; transform: none !important; }
  .view { height: 100%; padding: clamp(10px, 3.6vw, 24px) !important; scrollbar-width: auto !important; }
  #agDrawerBody { scrollbar-width: auto !important; }
  *::-webkit-scrollbar { width: 16px; height: 16px; }
  .view::-webkit-scrollbar, .chat::-webkit-scrollbar, #agDrawerBody::-webkit-scrollbar {
    width: 16px !important; height: 16px !important;
  }
  *::-webkit-scrollbar-track { background: transparent; }
  *::-webkit-scrollbar-button { display: none; width: 0; height: 0; }
  *::-webkit-scrollbar-corner { background: transparent; }
  *::-webkit-scrollbar-thumb {
    background: transparent url("/embed/scroll-light.svg") center / 14px 14px no-repeat;
    border: 0; border-radius: 0;
  }
  html[data-theme="dark"] *::-webkit-scrollbar-thumb {
    background-image: url("/embed/scroll-dark.svg"); background-size: 16px 16px;
  }
  *::-webkit-scrollbar-thumb:hover { background-size: 16px 16px; }
  /* Compact YoAi panels. Keep the standalone workbench untouched. */
  html:not([data-theme="dark"]) {
    --paper:#f9f8f2;--paper2:#f0f0e8;--ink:#202c2a;--dim:#53635f;--weak:#5d6965;
    --brick:#a33829;--rule:#d5d9cf;--sel:#f4e7df;
  }
  html {--num:var(--sans);--soft:color-mix(in srgb,var(--brick) 12%,var(--paper));color-scheme:light}
  html[data-theme="dark"] {color-scheme:dark}
  main .view {line-height:1.55;overflow-wrap:anywhere}
  .view .ph {flex-wrap:wrap;align-items:center;gap:6px;padding:0;border:0}
  .ph .k,#v-keys .ph h1,#v-memos .ph h1,.fold .fh {display:none}
  .ph h1 {font:600 14px var(--sans)}
  .ph .meta {font:12px/1.5 var(--sans);padding:0;margin:0;color:var(--dim)}
  .ph .refresh-view {margin-left:auto}
  .view button:disabled {opacity:.55;cursor:default}
  .view .kcount:empty {display:none}
  .view .mrow .mtime {font-variant-numeric:tabular-nums}
  .view #keyNote {font-size:12px}
  .view .appgrid .kapp b {max-width:none}
  .view .appgrid .kapp .knum {right:-2px;bottom:-2px;border-radius:7px;background:var(--soft);padding:0 4px}
  .view .sec h2,.view .ksec h2 {font:600 14px/1.6 var(--sans);letter-spacing:0}
  .view .btn,.view .lnk,.tabs .tab,.view .seg button,.mseg button {
    font:13px/1.4 var(--sans);letter-spacing:0;color:var(--dim);background:var(--paper2);
    border:0;border-radius:9px;padding:7px 11px;cursor:pointer;transition:background .16s,color .16s;
  }
  .view :is(.btn,.lnk,.tab):hover,.seg button:hover,.mseg button:hover,.view .on:is(.tab,button) {background:var(--soft);color:var(--brick)}
  #keyAdd,#memoAdd,.view .btn[type=submit] {background:var(--ink);color:var(--paper)}
  .view button:active {transform:scale(.97)}
  .view :focus-visible {outline:2px solid var(--brick);outline-offset:2px}
  .view :is(.ktools,.kfbtns,.mfbtns,.tabs,.seg,.mseg,.qhead) {display:flex;flex-wrap:wrap;gap:6px;align-items:center}
  .view .ktools {margin-top:10px;border:0;padding:0}
  .view .kinp,.view .inp {min-width:0;background:var(--paper2);border:1px solid var(--rule);border-radius:9px;padding:8px 10px;font-size:13px}
  .view .kinp {flex:1 1 110px}
  .view .ktools .mseg {order:5;width:100%}
  .mseg:empty,.tab.on::after {display:none}
  .view :is(.kform,.mform,.mimport,.mread) {border:1px solid var(--rule);padding:12px;border-radius:13px;margin-top:12px}
  .view .mform textarea.inp {min-height:120px;height:32vh}
  .view .kempty,.view .empty,.view .loading {padding:28px 8px;text-align:center;color:var(--dim);font-size:13px}
  .view .krow,.view .mrow {gap:6px;flex-wrap:wrap;padding:10px 2px;border-bottom:1px solid var(--rule)}
  .view :is(.macts,.kacts) {opacity:1;margin-left:auto;flex-wrap:wrap;max-width:100%}
  .view :is(.macts,.kacts) button {padding:7px;border-radius:8px}
  .view :is(.macts,.kacts) button:hover {background:var(--soft);color:var(--brick)}
  .view .mrow .mtag {max-width:35%;overflow:hidden;text-overflow:ellipsis}
  .view .mrow .mmain {flex:1 1 55%}
  .view .krow .kn,.view .krow .knote {flex:1 1 35%;min-width:0}
  .view .krow .kk {flex:1 1 48%;min-width:0}
  .view .krow .kk.on {white-space:normal;overflow-wrap:anywhere}
  .view .appgrid {gap:8px;margin-top:14px}
  .appgrid .app {flex:1 1 152px;min-width:0;flex-direction:row;text-align:left;border-radius:13px;
    padding:10px;background:var(--paper2);gap:9px;transition:background .18s}
  .appgrid .app:hover {background:var(--soft)}
  .appgrid .app b {color:var(--ink);font-size:13px;font-weight:600;letter-spacing:0;white-space:normal;min-width:0}
  .appgrid .app .tile {width:42px;height:42px;flex:none;border:0;border-radius:50%;background:var(--paper);color:var(--brick)}
  .appgrid .app .tile .kmono {font:600 17px var(--sans)}
  .appgrid .app .tile .knum {font:11px var(--sans)}
  #trafficKpis {grid-auto-flow:row;grid-template-columns:repeat(4,minmax(0,1fr));border:0;gap:6px;margin-top:12px}
  #trafficKpis>div {border:0;border-radius:11px;background:var(--paper2);padding:10px;min-width:0}
  #trafficKpis .n {font:600 19px/1.2 var(--num);font-variant-numeric:tabular-nums;white-space:normal}
  #trafficKpis .k {letter-spacing:0;font-size:11px;margin-top:4px}
  .view .two>* {min-width:0}
  .view .plot canvas {max-width:100%}
  #v-notes {flex-direction:column;gap:12px}
  #v-notes .fold {background:transparent;border:0}
  #v-notes .fold[hidden] {display:none}
  #v-notes iframe {border-radius:12px;min-height:200px}
  #notesRetry {align-self:center}
  #notesStatus {padding:24px 8px 6px;color:var(--dim);text-align:center}
  .view :is(pre,table,img) {max-width:100%}
  @media(max-width:620px) {
    .view .two,.view .mform .mf,.view .kform .kf {grid-template-columns:minmax(0,1fr)}
    #trafficKpis {grid-template-columns:repeat(2,minmax(0,1fr))}
    .view .mrow .mmain {flex-basis:80%}
    .view .mrow .mtime {margin-left:0}
    .view .krow .knote {flex-basis:40%}
    .view .mrow .mtag {margin-left:20px}
  }
  @media(prefers-reduced-motion:reduce) { .view * {animation:none!important;transition:none!important} }
</style>
"""

EMBED_FLAG_SCRIPT = """
<script id="yoai-embed-flag">window.__YOAI_EMBED__ = true;
document.documentElement.dataset.theme = new URLSearchParams(location.search).get('theme') === 'dark' ? 'dark' : 'light';</script>
"""

EMBED_SCRIPT = """
<script id="yoai-embed-script">
(function () {
  window.addEventListener('message', function (event) {
    var data = event.data || {};
    if (data.type === 'yoai-theme' && (data.theme === 'dark' || data.theme === 'light')) {
      try { applyTheme(data.theme, false); } catch (err) {}
    }
  });
})();
</script>
"""


def notes_enabled():
    flag = os.environ.get("YOAI_NOTES_FLAG")
    return bool(flag and Path(flag).is_file())


class WorkbenchServer(ThreadingHTTPServer):
    def service_actions(self):
        super().service_actions()
        host = self.RequestHandlerClass.notes_host
        if host.process is not None and not notes_enabled():
            host.close()


def make_handler(mod):
    class EmbedHandler(mod.Handler):
        notes_host = mod.NOTES

        def do_GET(self):  # noqa: N802
            parsed = urlsplit(self.path)
            if parsed.path.startswith("/api/notes/") and not notes_enabled():
                return self._json({"running": False, "error": "微信便利贴已停用"}, 403)
            scroll_asset = {
                "/embed/scroll-light.svg": "scroll-light.svg",
                "/embed/scroll-dark.svg": "scroll-dark.svg",
            }.get(parsed.path)
            if scroll_asset:
                asset = mod.RES_DIR / "ui" / scroll_asset
                body = asset.read_bytes() if asset.is_file() else b""
                self.send_response(200 if body else 404)
                self.send_header("Content-Type", "image/svg+xml")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
                return
            if parsed.path in ("/embed", "/embed/"):
                html_path = mod.RES_DIR / "ui" / "index.html"
                html = html_path.read_text(encoding="utf-8")
                if EMBED_CSS not in html:
                    html = html.replace("</head>", EMBED_CSS + "\n</head>", 1)
                if EMBED_FLAG_SCRIPT not in html:
                    html = html.replace("</head>", EMBED_FLAG_SCRIPT + "\n</head>", 1)
                if EMBED_SCRIPT not in html:
                    html = html.replace("</body>", EMBED_SCRIPT + "\n</body>", 1)
                body = html.encode("utf-8")
                etag = '"' + hashlib.sha1(body).hexdigest()[:16] + '"'
                if self.headers.get("If-None-Match") == etag:
                    self.send_response(304)
                    self.send_header("ETag", etag)
                    self.send_header("Cache-Control", "private, no-cache")
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("ETag", etag)
                self.send_header("Cache-Control", "private, no-cache")
                self.end_headers()
                self.wfile.write(body)
                return
            return super().do_GET()

    return EmbedHandler


def main() -> None:
    os.environ["YOAI_WORKBENCH_DATA"] = str(prepare_data_dir())
    wb_dir = find_workbench()
    mod = load_workbench(wb_dir)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    mod.HTTP_PORT = port
    server = WorkbenchServer(("127.0.0.1", port), make_handler(mod))
    url = f"http://127.0.0.1:{port}"
    print(url, flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()