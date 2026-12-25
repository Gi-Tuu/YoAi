
import sys, json, time, shutil, tempfile
from pathlib import Path

ROOT = Path(r"E:\agent\YoAi")
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "bench"))

import run_memory_extended as mem
base = mem.base

# 限单题超时 60s，防空转拖慢串行实验
orig_run = base.run_one_case
def fast_run(c, specs, task, timeout_s=150.0, **kw):
    return orig_run(c, specs, task, timeout_s=min(timeout_s, 60.0), **kw)
base.run_one_case = fast_run

tmp_cfg = Path(tempfile.mkdtemp(prefix="yoai-serial-cfg-"))
for fname in ("model_config.json", "search_config.json"):
    src = base.REAL_DATA_DIR / fname
    if src.exists():
        shutil.copy2(src, tmp_cfg / fname)
mc_path = tmp_cfg / "model_config.json"
mc = json.loads(mc_path.read_text(encoding="utf-8"))
if any(p.get("id") == "dots-official" for p in mc.get("providers", [])):
    mc["active_id"] = "dots-official"
    mc.setdefault("roles", {})["main"] = "dots-official"
    mc_path.write_text(json.dumps(mc, ensure_ascii=False, indent=2), encoding="utf-8")
from yoai.model_config import ModelConfig
ModelConfig(tmp_cfg).apply_to_env()

cs_cases = [x for x in mem.build_cases() if x[1] == "cross_stage"]
# 先跑第 12 题（index 11，VPN=cn-south-03），再串行跑 01, 02, 04, 05, 08（index 0,1,3,4,7）
order = [cs_cases[11]] + [cs_cases[i] for i in [0, 1, 3, 4, 7]]
out_path = ROOT / "bench_results" / "memory_serial_repro.json"
log_path = ROOT / "bench_results" / "night_run_report" / "serial_repro.log"
results = []
for idx, (name, cat, fn) in enumerate(order, 1):
    t0 = time.time()
    try:
        r = fn({"cfg_dir": tmp_cfg})
    except Exception as e:
        r = {"error": f"{type(e).__name__}: {e}", "pass": False}
    entry = {"order": idx, "name": name, "pass": bool(r.get("pass")), "reason": r.get("reason"), "secs": round(time.time()-t0, 2)}
    results.append(entry)
    out_path.write_text(json.dumps({"workers": 1, "gap_s": 2.0, "results": results}, ensure_ascii=False, indent=2), encoding="utf-8")
    with log_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    time.sleep(2.0)
with log_path.open("a", encoding="utf-8") as f:
    f.write("SERIAL_REPRO_DONE\n")
