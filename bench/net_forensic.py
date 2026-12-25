
import sys, json, time, shutil, tempfile, urllib.request
from pathlib import Path

ROOT = Path(r"E:\agent\YoAi")
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "bench"))

import leaderboard_readiness as base
import run_memory_extended as mem

orig_urlopen = urllib.request.urlopen
NET_LOG: list[dict] = []
CUR_TAG = {"tag": ""}

class RespProxy:
    def __init__(self, resp):
        self._resp = resp
        self._chunks = []
    def __enter__(self):
        if hasattr(self._resp, "__enter__"):
            self._resp.__enter__()
        return self
    def __exit__(self, *args):
        return self._resp.__exit__(*args)
    def readline(self, *args):
        line = self._resp.readline(*args)
        try:
            self._chunks.append(line.decode("utf-8", errors="replace"))
        except Exception:
            pass
        return line
    def read(self, *args):
        data = self._resp.read(*args)
        try:
            self._chunks.append(data.decode("utf-8", errors="replace"))
        except Exception:
            pass
        return data
    def __getattr__(self, name):
        return getattr(self._resp, name)
    def finish(self, idx):
        if 0 <= idx < len(NET_LOG):
            txt = "".join(self._chunks)
            # 聚合流式 delta 文本与工具参数
            joined = txt[:200000]
            NET_LOG[idx]["stream_raw_tail"] = joined[-4000:]
            NET_LOG[idx]["stream_cn_south_count"] = joined.count("cn-south-03")

def traced_urlopen(url, data=None, *args, **kwargs):
    url_str = getattr(url, "full_url", str(url))
    req_data = getattr(url, "data", None) or data
    is_chat = "chat/completions" in url_str
    idx = -1
    if is_chat:
        raw_body = req_data.decode("utf-8", errors="replace") if isinstance(req_data, (bytes, bytearray)) else str(req_data or "")
        try:
            body_obj = json.loads(raw_body)
        except Exception:
            body_obj = {}
        msgs = body_obj.get("messages") or []
        per_msg = []
        for m in msgs:
            c = m.get("content")
            cs = json.dumps(c, ensure_ascii=False)
            per_msg.append({"role": m.get("role"), "len": len(cs), "has_cn_south": "cn-south-03" in cs, "preview": cs[:120] if "cn-south" in cs else ""})
        NET_LOG.append({
            "tag": CUR_TAG["tag"], "ts": time.time(),
            "n_msgs": len(msgs), "msgs_detail": per_msg,
            "body_cn_south_count": raw_body.count("cn-south-03"),
        })
        idx = len(NET_LOG) - 1
    resp = orig_urlopen(url, data, *args, **kwargs)
    if is_chat:
        return RespProxy(resp)
    return resp

urllib.request.urlopen = traced_urlopen

# 兜底：若流式 reader 用完没主动调用 finish，结束时从线程里的代理补收
proxies = []
def traced_urlopen2(url, data=None, *args, **kwargs):
    r = traced_urlopen(url, data, *args, **kwargs)
    if isinstance(r, RespProxy):
        proxies.append((NET_LOG and len(NET_LOG)-1, r))
    return r
# 不用上面二次包装，直接替换用追踪代理列表：
orig_traced = traced_urlopen
def final_urlopen(url, data=None, *args, **kwargs):
    r = orig_traced(url, data, *args, **kwargs)
    if isinstance(r, RespProxy):
        r._net_idx = len(NET_LOG) - 1
        proxies.append(r)
    return r
urllib.request.urlopen = final_urlopen

tmp_cfg = Path(tempfile.mkdtemp(prefix="yoai-netforensic-cfg-"))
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

orig_init = base.CaseRunner.__init__
def capped_init(self, cfg_dir, name, extra_specs, task, **kw):
    kw["timeout_s"] = min(kw.get("timeout_s", 45.0), 45.0)
    orig_init(self, cfg_dir, name, extra_specs, task, **kw)
base.CaseRunner.__init__ = capped_init

cs_cases = {x[0]: x for x in mem.build_cases() if x[1] == "cross_stage"}
for tag, cname in [("CS12", "ext_cs_12_VPN节点"), ("CS01", "ext_cs_01_收货城市")]:
    CUR_TAG["tag"] = tag
    r = cs_cases[cname][2]({"cfg_dir": tmp_cfg})
    print(f"RESULT {tag}: pass={r.get('pass')} secs={r.get('secs')} reason={r.get('reason')}", flush=True)
    print("  final_text:", (r.get("final_text") or "")[:250].replace("\n", " "), flush=True)

for p in proxies:
    p.finish(getattr(p, "_net_idx", -1))

out = Path(r"E:\agent\YoAi\bench_results\net_forensic_report.json")
out.write_text(json.dumps(NET_LOG, ensure_ascii=False, indent=2), encoding="utf-8")
for i, n in enumerate(NET_LOG):
    print(f"REQ#{i} tag={n['tag']} n_msgs={n['n_msgs']} body_cn_south_count={n['body_cn_south_count']} stream_cn_south_count={n.get('stream_cn_south_count')}", flush=True)
    for mi, md in enumerate(n["msgs_detail"]):
        if md["has_cn_south"]:
            print(f"   msg[{mi}] role={md['role']} len={md['len']} preview={md['preview']}", flush=True)
print("NET_FORENSIC_DONE", flush=True)
