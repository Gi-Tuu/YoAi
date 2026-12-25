
import sys, json, time, shutil, tempfile, subprocess, functools
from pathlib import Path

ROOT = Path(r"E:\agent\YoAi")
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "bench"))

import leaderboard_readiness as base
import run_memory_extended as mem
import run_agentic_extended as ext

# 禁止任何子进程弹黑窗
_orig_popen = subprocess.Popen.__init__
@functools.wraps(_orig_popen)
def _quiet(self, *a, **kw):
    kw["creationflags"] = (kw.get("creationflags", 0) or 0) | subprocess.CREATE_NO_WINDOW
    _orig_popen(self, *a, **kw)
subprocess.Popen.__init__ = _quiet

tmp_cfg = Path(tempfile.mkdtemp(prefix="yoai-fixed-cfg-"))
for fname in ("model_config.json", "search_config.json"):
    src = base.REAL_DATA_DIR / fname
    if src.exists():
        shutil.copy2(src, tmp_cfg / fname)
mc_path = tmp_cfg / "model_config.json"
mc = json.loads(mc_path.read_text(encoding="utf-8"))
mc["active_id"] = "dots-official"
mc.setdefault("roles", {})["main"] = "dots-official"
mc_path.write_text(json.dumps(mc, ensure_ascii=False, indent=2), encoding="utf-8")
from yoai.model_config import ModelConfig
ModelConfig(tmp_cfg).apply_to_env()

cs = [x for x in mem.build_cases() if x[1] == "cross_stage"]
csv_cases = [x for x in ext.build_cases() if x[1] == "office_file" and "csv" in x[0]]

# 限制单题超时 90s，避免偶发死循环拖太久
orig_init = base.CaseRunner.__init__
def capped_init(self, cfg_dir, name, extra_specs, task, **kw):
    if "timeout_s" in kw:
        kw["timeout_s"] = min(kw["timeout_s"], 90.0)
    orig_init(self, cfg_dir, name, extra_specs, task, **kw)
base.CaseRunner.__init__ = capped_init

jobs = [("cs", x) for x in cs] + [("csv", x) for x in csv_cases]
out_path = ROOT / "bench_results" / "fixed_serial_rerun.json"
log_path = ROOT / "bench_results" / "night_run_report" / "fixed_rerun.log"
results = []
for kind, (name, cat, fn) in jobs:
    t0 = time.time()
    try:
        r = fn({"cfg_dir": tmp_cfg})
    except Exception as e:
        r = {"pass": False, "reason": f"EXC {type(e).__name__}: {e}"}
    entry = {
        "kind": kind, "name": name, "category": cat, "pass": bool(r.get("pass")),
        "reason": r.get("reason"), "secs": r.get("secs", round(time.time()-t0, 2)),
        "final_text": (r.get("final_text") or "")[:250],
    }
    results.append(entry)
    out_path.write_text(json.dumps({"workers": 1, "results": results}, ensure_ascii=False, indent=2), encoding="utf-8")
    with log_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
with log_path.open("a", encoding="utf-8") as f:
    cs_p = sum(1 for x in results if x["kind"]=="cs" and x["pass"])
    csv_p = sum(1 for x in results if x["kind"]=="csv" and x["pass"])
    f.write(f"RERUN_ALL_DONE cs_pass={cs_p}/12 csv_pass={csv_p}/6\n")
