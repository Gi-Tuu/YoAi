"""Integration check with the local wechat-notice package and a disposable fixture."""
import concurrent.futures
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.request import urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime" / "workbench_bundle"))
from notes_host import NotesHost

NOTICE = Path(os.getenv("WECHAT_NOTICE_DIR", r"D:\Codex-Projects\wechat-notice"))


class NotesHostTests(unittest.TestCase):
    def test_no_fallback_to_foreign_listener(self):
        with tempfile.TemporaryDirectory() as empty:
            host = NotesHost(Path(empty))
            self.assertFalse(host.endpoint(start=True)["running"])
            self.assertNotIn("url", host.endpoint())

    @unittest.skipUnless((NOTICE / ".venv/Scripts/python.exe").is_file(), "wechat-notice not installed")
    def test_private_board(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "empty.json").write_text("[]")
            config = root / "config.toml"
            config.write_text(f'''database = "{root.as_posix()}/test.db"
[source]
type = "fixture"
path = "{root.as_posix()}/empty.json"
refresh_interval = 0
[schedule]
auto_run = false
[llm]
enabled = false
[server]
open_browser = false
port = 8787
''', encoding="utf-8")
            with patch.dict(os.environ, {"WN_CONFIG": str(config), "PYTHONDONTWRITEBYTECODE": "1"}):
                host = NotesHost(NOTICE)
                try:
                    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
                        results = list(pool.map(host.endpoint, [True] * 3))
                    self.assertTrue(all(item["running"] for item in results))
                    self.assertEqual(len({item["url"] for item in results}), 1)
                    self.assertNotEqual(host.port, 8787)
                    self.assertEqual(host.read("/api/posts"), [])
                    with urlopen(results[0]["url"], timeout=3) as response:
                        self.assertIn(b"syncBoardTheme", response.read())
                    host.identity = "mismatch"
                    self.assertFalse(host.endpoint()["running"])
                    self.assertIsNone(host.process)
                finally:
                    host.close()


if __name__ == "__main__":
    unittest.main()
