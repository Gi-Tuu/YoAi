"""YoAi 内嵌私人工作台（流量 / 便利贴 / 额度 / 钥匙 / 备忘）的本地桥。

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
from urllib.parse import parse_qs, urlsplit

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
  #sidebar, #cosmos, #boot { display: none !important; }
  html, body { height: 100%; margin: 0; }
  body { width: 100vw; height: 100vh; overflow: hidden; background: var(--paper); }
  main { width: 100%; height: 100%; min-width: 0; }
  main.rise { animation: none !important; opacity: 1 !important; transform: none !important; }
  .view { height: 100%; padding: 22px 28px 26px 30px !important; scrollbar-width: auto !important; }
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
</style>
"""

EMBED_FLAG_SCRIPT = """
<script id="yoai-embed-flag">window.__YOAI_EMBED__ = true;</script>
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


def make_handler(mod):
    class EmbedHandler(mod.Handler):
        def do_GET(self):  # noqa: N802
            parsed = urlsplit(self.path)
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
                query = parse_qs(parsed.query)
                theme = (query.get("theme") or [""])[0]
                if theme in ("light", "dark"):
                    try:
                        state = mod.ui_state()
                        state["theme"] = theme
                        mod.save_ui_state(state)
                    except Exception:  # noqa: BLE001
                        pass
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
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(mod))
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