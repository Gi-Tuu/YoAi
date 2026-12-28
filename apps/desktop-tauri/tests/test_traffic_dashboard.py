"""原生流量数据层（WorkbenchTraffic）离线回归：实时数据覆盖同日旧快照且不重复累加。"""
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT / "src"))

from yoai.workbench_traffic import WorkbenchTraffic  # noqa: E402


class TrafficDashboardTests(unittest.TestCase):
    def test_live_overrides_history_without_duplicate_days(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / "traffic-config.json"
            snap_path = root / "traffic-snaps.json"
            wt = WorkbenchTraffic(root / "data", config_path=cfg_path, snapshot_path=snap_path)
            self.assertEqual(snap_path.parent, root)

            def bucket(day, value):
                return {"timestamp": day, "count": value, "uniques": 1}

            wt._save_snapshots({"sample/demo": [{
                "date": "2020-01-03", "daily": [bucket("2020-01-01", 5), bucket("2020-01-02", 2)]
            }]})
            wt.load_config = lambda: {"repos": ["sample/demo"], "refresh": 180}  # type: ignore[method-assign]

            def fake_fetch_all(cfg):
                return {"sample/demo": {
                    "repo": {"stargazers_count": 3, "forks_count": 1},
                    "views": {"views": [bucket("2020-01-02", 4), bucket("2020-01-03", 8)]},
                    "clones": {"clones": [bucket("2020-01-03", 3)]},
                    "referrers": [], "paths": [],
                }}

            wt.fetch_all = fake_fetch_all  # type: ignore[method-assign]
            for _ in range(2):
                data = wt.build_payload()
                self.assertEqual(data["refresh"], 180)
                repo = data["repos"][0]
                # 01-01 快照 5 + 01-02 实时 4 + 01-03 实时 8 = 17（旧快照的 2 被同日实时覆盖，不重复累加）
                self.assertEqual(repo["longterm"]["views"], 17)
                self.assertEqual(repo["longterm"]["clones"], 3)
                self.assertEqual(repo["longterm"]["days"], 3)
                self.assertEqual(repo["snapshots"]["count"], 1)

            # API 报错时保留长期历史累计，views 明细为 None
            wt.fetch_all = lambda cfg: {"sample/demo": {  # type: ignore[method-assign]
                "error": "HTTP 403",
                "views": {"_error": True}, "clones": {"_error": True},
            }}
            repo = wt.build_payload()["repos"][0]
            self.assertEqual(repo["status"], "error")
            self.assertIsNone(repo["views"])
            self.assertIsNone(repo["clones"])


if __name__ == "__main__":
    unittest.main()
