"""Private loopback host for YoAi's embedded notification board."""
import atexit
import http.client
import json
import os
from pathlib import Path
import queue
import secrets
import subprocess
import sys
import threading
from http.server import ThreadingHTTPServer

HERE = Path(__file__).resolve().parent


class NotesHost:
    def __init__(self, directory):
        self.directory = directory
        self.lock = threading.RLock()
        self.process = None
        self.port = None
        self.identity = None
        atexit.register(self.close)

    def close(self):
        with self.lock:
            proc, self.process = self.process, None
            self.port = self.identity = self.child_pid = None
            if proc is None:
                return
            proc.stdin.close()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            proc.stdout.close()

    def _start(self):
        executable = self.directory / ".venv" / "Scripts" / "python.exe"
        proc = self.process = subprocess.Popen(
            [str(executable), "-u", str(HERE / "notes_host.py")],
            cwd=self.directory, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        ready = queue.Queue()
        threading.Thread(target=lambda: ready.put(proc.stdout.readline(256)), daemon=True).start()
        msg = json.loads(ready.get(timeout=25))
        self.child_pid = msg["pid"]  # Windows venv launchers may have a different PID.
        if not 0 < msg["port"] <= 65535 or not msg["identity"]:
            raise ValueError("invalid notes handshake")
        self.port, self.identity = msg["port"], msg["identity"]

    def read(self, path):
        with self.lock:
            if not self.process or self.process.poll() is not None:
                raise ConnectionError("notes offline")
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=4 if path == "/yoai-health" else 20)
            try:
                conn.request("GET", path)
                response = conn.getresponse()
                if (response.status != 200 or response.getheader("X-YoAi-Notes") != self.identity
                        or response.headers.get_content_type() != "application/json"):
                    raise ConnectionError("unverified notes response")
                return json.loads(response.read())
            finally:
                conn.close()

    def endpoint(self, start=False):
        with self.lock:
            try:
                if not self.process or self.process.poll() is not None:
                    self.close()
                    if not start:
                        return {"running": False}
                    self._start()
                if self.read("/yoai-health") != {"service": "wechat-notice", "pid": self.child_pid}:
                    raise ConnectionError("wrong service")
                return {"running": True, "url": f"http://127.0.0.1:{self.port}/"}
            except (OSError, ValueError, KeyError, TypeError, queue.Empty, http.client.HTTPException):
                self.close()
                return {"running": False, "error": "便利贴启动或身份校验失败，请检查本地通知服务后重试。"}


def serve_board(app, lan=False):
    from wn import web
    identity = secrets.token_hex(24)
    css = (HERE / "notes_panel.css").read_text(encoding="utf-8")
    html = (web.WEB_DIR / "index.html").read_text(encoding="utf-8")
    # Avoid registering a persistent service worker on a temporary localhost port.
    html = html.replace("if('serviceWorker' in navigator)", "if(false)")
    theme = """<script>
    const syncBoardTheme = t => document.documentElement.dataset.theme = t==='dark'?'dark':'light';
    syncBoardTheme(new URLSearchParams(location.search).get('theme'));
    addEventListener('message', e => {
      if(e.source===parent && e.data?.type==='yoai-theme') syncBoardTheme(e.data.theme);
    });
    </script>"""
    page = html.replace("</head>", f"<style>{css}</style>{theme}</head>", 1).encode()

    class Panel(web.make_handler(app)):
        def end_headers(self):
            self.send_header("X-YoAi-Notes", identity)
            super().end_headers()

        def do_GET(self):
            if self.path == "/yoai-health":
                return self._json({"service": "wechat-notice", "pid": os.getpid()})
            return super().do_GET()

        def _serve_file(self, path):
            if path == web.WEB_DIR / "index.html":
                return self._send(200, page, "text/html; charset=utf-8")
            return super()._serve_file(path)

    # The OS reserves the port in the same operation that selects it.
    with ThreadingHTTPServer(("127.0.0.1", 0), Panel) as server:
        print(json.dumps({"pid": os.getpid(), "port": server.server_port,
                          "identity": identity}), file=ready_pipe, flush=True)
        def watch_parent():
            sys.stdin.buffer.read(1)
            server.shutdown()
        threading.Thread(target=watch_parent, daemon=True).start()
        try:
            server.serve_forever()
        finally:
            app.stop()


if __name__ == "__main__":
    ready_pipe, sys.stdout = sys.stdout, sys.stderr
    sys.path.insert(0, os.getcwd())
    from wn import cli, web
    # Reuse the original CLI lifecycle without opening a browser or exposing a LAN port.
    web.serve = serve_board
    sys.exit(cli.main(["serve"]))
