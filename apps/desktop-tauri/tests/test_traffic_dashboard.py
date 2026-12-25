"""Offline regression checks against the packaged traffic adapter."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

RUNTIME = Path(__file__).resolve().parents[1] / "runtime"
sys.path.insert(0, str(RUNTIME))
import workbench_bridge as bridge


class TrafficDashboardTests(unittest.TestCase):
    def test_live_overrides_history_without_duplicate_days(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
            "USERPROFILE": tmp, "HOME": tmp, "YOAI_WORKBENCH_DATA": tmp,
        }):
            app = bridge.load_workbench(RUNTIME / "workbench_bundle")
            mod = app.load_traffic_module()
            self.assertEqual(Path(mod.SNAPSHOT_PATH).parent, Path(tmp))
            app.load_traffic_module = lambda: mod
            mod.load_config = lambda: {"repos": ["sample/demo"], "refresh": 180}
            def bucket(day, value):
                return {"timestamp": day, "count": value, "uniques": 1}
            mod.save_snapshots({"sample/demo": [{
                "date": "2020-01-03", "daily": [bucket("2020-01-01", 5), bucket("2020-01-02", 2)]
            }]})
            mod.fetch_repo = lambda *_: {
                "views": {"views": [bucket("2020-01-02", 4), bucket("2020-01-03", 8)]},
                "clones": {"clones": [bucket("2020-01-03", 3)]}
            }
            for _ in range(2):
                data = app.build_traffic_payload()
                self.assertEqual(data["refresh"], 180)
                repo = data["repos"][0]
                self.assertEqual(repo["longterm"]["views"], 17)
                self.assertEqual(repo["longterm"]["clones"], 3)
                self.assertEqual(repo["longterm"]["days"], 3)
                self.assertEqual(repo["snapshots"]["count"], 2)
                self.assertEqual(repo["snapshots"]["list"][-1]["clone_daily"][0]["c"], 3)
            mod.fetch_repo = lambda *_: {"views": {"_error": True}, "clones": {"_error": True}}
            repo = app.build_traffic_payload()["repos"][0]
            self.assertIsNone(repo["views"])
            self.assertIsNone(repo["clones"])
            self.assertEqual(repo["longterm"]["views"], 17)
