# -*- coding: utf-8 -*-
"""私人工作台 v0.4 —— 单窗口应用：工具在窗口内使用，不再另开窗口。

结构：
  · 本地 HTTP 服务（127.0.0.1 随机端口）提供 UI 与数据接口；
  · pywebview 窗口加载这个服务 → 单窗口；
  · 流量监控：直接复用 tools/traffic-monitor/traffic_monitor.py 里的取数逻辑（不改它）；
  · 便利贴：iframe 嵌入它自己的服务（127.0.0.1:8787），由工作台按需拉起。
"""
import ctypes
import ctypes.wintypes
import importlib.util
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import webbrowser
import zlib
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import webview

FROZEN = getattr(sys, "frozen", False)
APP_DIR = Path(sys.executable).resolve().parent if FROZEN else Path(__file__).resolve().parent
RES_DIR = Path(getattr(sys, "_MEIPASS", APP_DIR))

# YoAi 内置版：数据统一放到用户数据目录（由桥接脚本通过环境变量指定）
DATA_DIR = Path(os.environ.get("YOAI_WORKBENCH_DATA") or (APP_DIR / "data")).resolve()
DATA_DIR.mkdir(parents=True, exist_ok=True)

TRAFFIC_MODULE = RES_DIR / "tools" / "traffic-monitor" / "traffic_monitor.py"
if not TRAFFIC_MODULE.exists():
    TRAFFIC_MODULE = APP_DIR / "tools" / "traffic-monitor" / "traffic_monitor.py"

QUOTA_DIR = RES_DIR / "tools" / "wb-quota" / "dist" / "cli"
if not QUOTA_DIR.exists():
    QUOTA_DIR = APP_DIR / "tools" / "wb-quota" / "dist" / "cli"

WECHAT_DIR = Path(os.environ.get("WECHAT_NOTICE_DIR") or r"D:\Codex-Projects\wechat-notice")
WECHAT_PY = WECHAT_DIR / ".venv" / "Scripts" / "pythonw.exe"
WECHAT_PORT = 8787
WECHAT_URL = "http://127.0.0.1:%d/" % WECHAT_PORT

YAI_DIR = Path(os.environ.get("YAI_ROOT", r"E:\Competition\YAI Agent Core"))
YAI_PY = YAI_DIR / ".venv" / "Scripts" / "python.exe"
YAI_PORT = 8013
YAI_LOG = APP_DIR / "yai-serve.log"

YAI_RUNNER = RES_DIR / "agent" / "serve.py"
if not YAI_RUNNER.exists():
    YAI_RUNNER = APP_DIR / "agent" / "serve.py"

#: 本进程实际监听的端口；拉起 YAI 时要用它回指自己。
HTTP_PORT = 0
#: 工作台把当前地址写在这里，助手每次调用都读它——端口每轮都变，不能只靠启动时的环境变量。
WB_URL_FILE = DATA_DIR / "wb-url.txt"
UI_STATE = DATA_DIR / "ui-state.json"


#: 额度页「打开用量页」：只允许这几个固定地址，前端只传名字。
OPEN_LINKS = {
    "qoder": "https://qoder.com/account/usage?client=qoder&sourceType=IDE",
    "trae": "https://www.trae.cn/dashboard",
}

#: Qoder 的额度只能在它自己的网页里读：主页面的 WebView2 里藏一个 qoder.com 窗口，
#: 登录态留在浏览器内核里，工作台只读它返回的 JSON——不导出、不落盘任何 cookie。
QODER_URL = "https://qoder.com/account/usage"
QODER_API = "/api/v2/me/usages/big_model_credits"
QODER_WIN = None


def _qoder_js(win, js: str, tries: int = 40):
    """隐藏窗口没就绪前 evaluate_js 会抛，等它起来再算。"""
    last = None
    for _ in range(tries):
        try:
            return win.evaluate_js(js)
        except Exception as exc:  # noqa: BLE001
            last = exc
            time.sleep(0.25)
    raise RuntimeError(str(last)[:120])


def qoder_payload() -> dict:
    """在隐藏的 qoder 窗口里跑一次 fetch，把资源包额度换算成跟 WorkBuddy 一样的形状。"""
    win = QODER_WIN
    if win is None:
        return {"error": "Qoder 窗口没起来"}
    try:
        try:
            url = win.get_current_url() or ""
        except Exception:  # noqa: BLE001
            url = ""
        if "qoder.com" not in url:
            win.load_url(QODER_URL)
            for _ in range(60):
                time.sleep(0.25)
                try:
                    if "qoder.com" in (win.get_current_url() or ""):
                        break
                except Exception:  # noqa: BLE001
                    pass
        _qoder_js(win,
                  "window.__qz=null;fetch(%r,{credentials:'include'})"
                  ".then(function(r){return r.text()}).then(function(t){window.__qz=t})"
                  ".catch(function(e){window.__qz='ERR '+e});" % QODER_API)
        raw = None
        for _ in range(60):
            time.sleep(0.25)
            raw = _qoder_js(win, "window.__qz")
            if raw:
                break
        if not raw:
            return {"error": "Qoder 15 秒内没有回话"}
    except Exception as exc:  # noqa: BLE001
        return {"error": "读 Qoder 失败：%s" % str(exc)[:160]}

    try:
        d = json.loads(raw)
    except ValueError:
        return {"error": "Qoder 返回的不是 JSON"}
    if d.get("errorCode") == "Unauthorized":
        return {"need_login": True, "error": "没登录"}

    pkg = d.get("resource_package_quota") or {}
    q = pkg.get("quota_summary") or {}
    rows = []
    for x in (pkg.get("quota_detail") or []):
        ms = x.get("expires_at") or 0
        expire = time.strftime("%Y-%m-%d %H:%M", time.localtime(ms / 1000)) if ms else ""
        rows.append({
            "total": x.get("limit_value"), "used": x.get("used_value"),
            "remain": x.get("remaining_value"), "expire": expire,
            "status": 0 if str(x.get("status")) == "ACTIVE" else 3,
        })
    return {"total": q.get("limit_value"), "used": q.get("used_value"),
            "remain": q.get("remaining_value"), "pct": q.get("usage_percentage"),
            "packages": rows}


#: Claude Code 的宿主：走 DeepSeek 的 Anthropic 兼容端点，headless + stream-json。
CC_CWD = {"path": ""}
CC_MODEL = "deepseek-flash[1m]"
LLM_FILE = DATA_DIR / "llm-configs.json"
#: 三档审批：对智能体的行为就是「限制 / 正常 / 自由」
CC_PERMS = [
    {"id": "default", "label": "全部审批", "note": "每步都先问你"},
    {"id": "acceptEdits", "label": "智能审批", "note": "改文件放行，命令问你"},
    {"id": "bypassPermissions", "label": "都不审批", "note": "放手跑"},
]


def _seed_llm() -> dict:
    key = ""
    try:
        key = (Path.home() / ".wb-quota" / "deepseek.key").read_text(encoding="utf-8").strip()
    except OSError:
        pass
    return {"active": "deepseek", "configs": [{
        "id": "deepseek", "name": "DeepSeek 官方",
        "baseUrl": "https://api.deepseek.com/anthropic", "apiKey": key,
        "models": ["deepseek-flash[1m]", "deepseek-v4-pro[1m]"],
        "model": "deepseek-flash[1m]",
    }]}


def llm_store() -> dict:
    try:
        d = json.loads(LLM_FILE.read_text(encoding="utf-8"))
        if isinstance(d, dict) and d.get("configs"):
            return d
    except (OSError, ValueError):
        pass
    d = _seed_llm()
    save_llm_store(d)
    return d


def save_llm_store(d: dict) -> None:
    try:
        LLM_FILE.parent.mkdir(parents=True, exist_ok=True)
        LLM_FILE.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


def llm_active() -> dict:
    d = llm_store()
    for c in d.get("configs") or []:
        if c.get("id") == d.get("active"):
            return c
    return (d.get("configs") or [{}])[0]


def cc_model() -> str:
    c = llm_active()
    return c.get("model") or ((c.get("models") or [CC_MODEL])[0]) or CC_MODEL


def cc_perm() -> str:
    return ui_state().get("cc_perm") or "acceptEdits"


#: API 钥匙库：先用 DPAPI 加密再落盘，只有当前 Windows 账户能解开。
#: 换电脑 / 重装系统读不出——这是「不用记主密码」的代价，不是 bug。
KEYS_FILE = DATA_DIR / "keys.bin"
KEYS_MAGIC = b"WBKEYS1\n"
KEYS_LOCK = threading.Lock()


class _Blob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.wintypes.DWORD),
                ("pbData", ctypes.POINTER(ctypes.c_char))]


def _dpapi(data: bytes, protect: bool) -> bytes:
    src = ctypes.create_string_buffer(data, len(data))
    inb = _Blob(len(data), ctypes.cast(src, ctypes.POINTER(ctypes.c_char)))
    outb = _Blob()
    fn = (ctypes.windll.crypt32.CryptProtectData if protect
          else ctypes.windll.crypt32.CryptUnprotectData)
    fn.argtypes = [ctypes.POINTER(_Blob), ctypes.wintypes.LPCWSTR, ctypes.POINTER(_Blob),
                   ctypes.c_void_p, ctypes.c_void_p, ctypes.wintypes.DWORD,
                   ctypes.POINTER(_Blob)]
    fn.restype = ctypes.wintypes.BOOL
    if not fn(ctypes.byref(inb), None, None, None, None, 1, ctypes.byref(outb)):
        raise OSError("Windows 加密接口调用失败")
    try:
        return ctypes.string_at(outb.pbData, outb.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.cast(outb.pbData, ctypes.c_void_p))


def keys_load() -> list:
    if not KEYS_FILE.exists():
        return []
    raw = KEYS_FILE.read_bytes()
    if not raw.startswith(KEYS_MAGIC):
        raise ValueError("钥匙文件格式不认识")
    d = json.loads(_dpapi(raw[len(KEYS_MAGIC):], False).decode("utf-8"))
    items = d.get("items") if isinstance(d, dict) else None
    return items if isinstance(items, list) else []


def keys_save(items: list) -> None:
    payload = json.dumps({"v": 1, "items": items}, ensure_ascii=False).encode("utf-8")
    blob = KEYS_MAGIC + _dpapi(payload, True)
    KEYS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = KEYS_FILE.with_name(KEYS_FILE.name + ".tmp")
    tmp.write_bytes(blob)
    os.replace(tmp, KEYS_FILE)


#: 备忘录：一条一个 .md 放在 data/memos/，文件名就是编号。
#: 故意用明文——这样 VS Code、别的 agent、U 盘拷贝都能直接读写；加密是钥匙库的事。
MEMOS_DIR = DATA_DIR / "memos"
MEMOS_LOCK = threading.Lock()
MEMO_ID_RE = re.compile(r"^m\d{6,}$")
MEMO_EXT = (".txt", ".md", ".markdown")
MEMO_HEAD_ORDER = ("id", "title", "tags", "pinned", "created", "updated", "source")


def memo_path(mid: str) -> Path:
    if not MEMO_ID_RE.match(str(mid or "")):
        raise ValueError("备忘录编号不合法")
    return MEMOS_DIR / (str(mid) + ".md")


def memo_parse(raw: str):
    """拆出头部元信息与正文；没有 front matter 就整篇当正文。"""
    lines = raw.split("\n")
    if not lines or lines[0].strip() != "---":
        return {}, raw
    meta, i = {}, 0
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            break
        k, sep, v = lines[i].partition(":")
        if sep:
            meta[k.strip()] = v.strip()
    body = "\n".join(lines[i + 1:])
    return meta, body.lstrip("\n")


def memo_dump(meta: dict, body: str) -> str:
    head = ["---"]
    for k in MEMO_HEAD_ORDER:
        v = meta.get(k)
        if v is None or v == "":
            continue
        head.append("%s: %s" % (k, v))
    head.append("---")
    return "\n".join(head) + "\n" + body.rstrip("\n") + "\n"


def memo_excerpt(body: str, n: int = 96) -> str:
    for line in (body or "").split("\n"):
        s = line.strip().lstrip("#>*+- ").replace("|", " ").strip()
        if s:
            return (s[:n] + "…") if len(s) > n else s
    return ""


def memos_list() -> list:
    if not MEMOS_DIR.exists():
        return []
    out = []
    for f in sorted(MEMOS_DIR.glob("m*.md")):
        if not MEMO_ID_RE.match(f.stem):
            continue
        try:
            raw = f.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        meta, body = memo_parse(raw)
        pinned = str(meta.get("pinned") or "").lower() in ("1", "true", "yes")
        try:
            updated = int(meta.get("updated") or 0)
            created = int(meta.get("created") or 0)
        except ValueError:
            updated = created = 0
        out.append({"id": f.stem, "title": meta.get("title") or f.stem,
                    "tags": meta.get("tags") or "", "pinned": pinned,
                    "created": created, "updated": updated,
                    "source": meta.get("source") or "",
                    "chars": len(body), "body": body, "excerpt": memo_excerpt(body)})
    out.sort(key=lambda x: (not x["pinned"], -(x["updated"] or x["created"])))
    return out


def memo_get(mid: str):
    p = memo_path(mid)
    if not p.exists():
        return None
    meta, body = memo_parse(p.read_text(encoding="utf-8"))
    meta = dict(meta)
    meta["id"] = p.stem
    meta["body"] = body
    meta["pinned"] = str(meta.get("pinned") or "").lower() in ("1", "true", "yes")
    for k in ("created", "updated"):
        try:
            meta[k] = int(meta.get(k) or 0)
        except (TypeError, ValueError):
            meta[k] = 0
    return meta


def memo_save(obj: dict) -> dict:
    body = str(obj.get("body") or "")
    title = str(obj.get("title") or "").strip()[:80] or memo_excerpt(body, 24) or "未命名备忘"
    tags = str(obj.get("tags") or "").strip()[:40]
    mid = str(obj.get("id") or "").strip()
    with MEMOS_LOCK:
        MEMOS_DIR.mkdir(parents=True, exist_ok=True)
        now = int(time.time())
        if mid:
            p = memo_path(mid)
            meta, _ = memo_parse(p.read_text(encoding="utf-8")) if p.exists() else ({}, "")
        else:
            n = int(time.time() * 1000)
            while (MEMOS_DIR / ("m%d.md" % n)).exists():
                n += 1          # 同一毫秒批量导入会撞 id，撞了会把前一条冲掉
            mid = "m%d" % n
            p = memo_path(mid)
            meta = {}
        meta = dict(meta)
        try:
            created = int(meta.get("created") or 0) or now
        except (TypeError, ValueError):
            created = now
        meta.update({"id": mid, "title": title, "tags": tags,
                     "created": created, "updated": now})
        if obj.get("pinned") is not None:
            meta["pinned"] = "true" if obj.get("pinned") else "false"
        elif "pinned" in meta:
            meta["pinned"] = "true" if str(meta.get("pinned")).lower() in ("1", "true", "yes") else "false"
        if obj.get("source"):
            meta["source"] = str(obj.get("source"))[:200]
        tmp = p.with_suffix(".tmp")
        tmp.write_text(memo_dump(meta, body), encoding="utf-8")
        os.replace(tmp, p)
    return {"id": mid, "title": title, "tags": tags,
            "created": meta.get("created"), "updated": now}


def memo_delete(mid: str) -> bool:
    p = memo_path(mid)
    with MEMOS_LOCK:
        if p.exists():
            p.unlink()
            return True
    return False


def memo_scan(dirpath: str) -> list:
    d = Path(dirpath or "")
    if not d.is_dir():
        raise ValueError("目录不存在：%s" % dirpath)
    out = []
    for f in sorted(d.glob("*")):
        try:
            if f.is_file() and f.suffix.lower() in MEMO_EXT:
                out.append({"name": f.name, "size": f.stat().st_size})
        except OSError:
            continue
    return out[:400]


def memo_import(dirpath: str, names: list) -> list:
    d = Path(dirpath or "")
    made = []
    for n in names or []:
        n = str(n)
        if n != Path(n).name:            # 挡掉 ../ 之类的穿越
            continue
        f = d / n
        if not f.is_file() or f.suffix.lower() not in MEMO_EXT:
            continue
        try:
            text = f.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        first = (text.strip().split("\n") or [""])[0].strip()
        title = (first.lstrip("# ").strip()[:80] if first.startswith("#") else "") or f.stem[:80]
        made.append(memo_save({"title": title, "tags": "导入", "body": text, "source": str(f)}))
    return made


# ---------- 免费腿聚合：本地 OpenAI 兼容代理 ----------
LEGS_FILE = DATA_DIR / "legs.json"
LEG_USAGE_FILE = DATA_DIR / "legs-usage.json"
LEG_LOCK = threading.Lock()
_MINUTE = {}          # group -> [时间戳]，只在本进程内有效

# 种子全部来自 2026-11-04 的账户内实测（GET /models、GET /key），没核到的字段一律写"未核"
LEG_SEED = {
    "budget": {"per_leg": 12.0, "total": 24.0, "note": "YAI 客户端 30s 超时，代理总时限必须更短"},
    "groups": {
        "orfree": {"label": "OpenRouter 免费档", "per_day": 50, "per_min": 20,
                   "note": "实测 is_free_tier=true；充 $10 后应升到 1000/天，届时改这里"},
        "glmfree": {"label": "智谱", "per_day": None, "per_min": None, "note": "额度未核"},
        "paid": {"label": "付费兜底", "per_day": 60, "per_min": None, "note": "按请求数拦，价格未核 ⇒ 金额拦不住"},
    },
    "legs": [
        {"id": "or-nemotron-ultra", "label": "Nemotron 3 Ultra 550B", "prio": 10, "kind": "free",
         "base": "https://openrouter.ai/api/v1", "model": "nvidia/nemotron-3-ultra-550b-a55b:free",
         "key": "openrouter", "group": "orfree", "ctx": 1000000, "tools": "未核", "on": True},
        {"id": "or-inkling", "label": "Inkling", "prio": 12, "kind": "free",
         "base": "https://openrouter.ai/api/v1", "model": "thinkingmachines/inkling:free",
         "key": "openrouter", "group": "orfree", "ctx": 1048576, "tools": "未核", "on": True},
        {"id": "or-gemma-31b", "label": "Gemma 4 31B", "prio": 14, "kind": "free",
         "base": "https://openrouter.ai/api/v1", "model": "google/gemma-4-31b-it:free",
         "key": "openrouter", "group": "orfree", "ctx": 262144, "tools": "未核", "on": True},
        {"id": "or-nemotron-lightning", "label": "Nemotron 3.5 Lightning", "prio": 16, "kind": "free",
         "base": "https://openrouter.ai/api/v1", "model": "nvidia/nemotron-3.5-lightning:free",
         "key": "openrouter", "group": "orfree", "ctx": 1000000, "tools": "未核", "on": True},
        {"id": "or-north-code", "label": "North Mini Code", "prio": 18, "kind": "free",
         "base": "https://openrouter.ai/api/v1", "model": "cohere/north-mini-code:free",
         "key": "openrouter", "group": "orfree", "ctx": 256000, "tools": "未核", "on": True},
        {"id": "or-flint", "label": "Flint v1", "prio": 20, "kind": "free",
         "base": "https://openrouter.ai/api/v1", "model": "recursive/flint-v1.0:free",
         "key": "openrouter", "group": "orfree", "ctx": 262144, "tools": "未核", "on": True},
        {"id": "or-xing4", "label": "星尘 Xing4 29B", "prio": 22, "kind": "free",
         "base": "https://openrouter.ai/api/v1", "model": "xingchen-agi/xing4.0-29b-a4b:free",
         "key": "openrouter", "group": "orfree", "ctx": 262144, "tools": "未核", "on": True},
        {"id": "or-nemotron-nano-r", "label": "Nemotron 3 Nano 推理", "prio": 24, "kind": "free",
         "base": "https://openrouter.ai/api/v1", "model": "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
         "key": "openrouter", "group": "orfree", "ctx": 256000, "tools": "未核", "on": True},
        {"id": "or-inkling-small", "label": "Inkling Small", "prio": 26, "kind": "free",
         "base": "https://openrouter.ai/api/v1", "model": "thinkingmachines/inkling-small:free",
         "key": "openrouter", "group": "orfree", "ctx": 1048576, "tools": "未核", "on": False},
        {"id": "glm-53-flash", "label": "GLM 5.3 Flash", "prio": 30, "kind": "free",
         "base": "https://open.bigmodel.cn/api/paas/v4", "model": "glm-5.3-flash",
         "key": "glm 4.6", "group": "glmfree", "ctx": None, "tools": "未核", "on": False,
         "note": "是否免费未核；调研说的 glm-4.7-flash 不在你 key 的列表里"},
        {"id": "suanli-ds-flash", "label": "算立 DeepSeek v4.1 Flash", "prio": 60, "kind": "paid",
         "base": "https://api.suanli.cn/v1", "model": "deepseek/deepseek-v4.1-flash-1017",
         "key": "suanli.cn", "group": "paid", "ctx": None, "tools": "在用", "on": True,
         "note": "YAI 现在就走这条；价格未核"},
        {"id": "deepseek-chat", "label": "DeepSeek 直连", "prio": 70, "kind": "paid",
         "base": "https://api.deepseek.com/v1", "model": "deepseek-chat",
         "key": "deepseek-智能体用", "group": "paid", "ctx": 65536, "tools": "在用", "on": True,
         "note": "钱包实测 12.53 元（赠送 6.26）；两把 key 同一个钱包，轮换无意义"},
    ],
}


LEG_BUDGET = {"per_leg": 12.0, "total": 24.0}   # YAI 客户端是 30s，代理必须比它先收口


def leg_budget() -> tuple:
    b = legs_conf().get("budget") or {}

    def num(v, d):
        try:
            return float(d if v is None else v)
        except (TypeError, ValueError):
            return float(d)
    return num(b.get("per_leg"), LEG_BUDGET["per_leg"]), num(b.get("total"), LEG_BUDGET["total"])


def legs_save(conf: dict) -> None:
    LEGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = LEGS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(conf, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, LEGS_FILE)


def legs_conf() -> dict:
    if not LEGS_FILE.exists():
        try:
            legs_save(LEG_SEED)
        except OSError:
            pass
        return json.loads(json.dumps(LEG_SEED))
    try:
        d = json.loads(LEGS_FILE.read_text(encoding="utf-8"))
        if isinstance(d, dict) and isinstance(d.get("legs"), list):
            return d
    except (OSError, ValueError):
        pass
    return json.loads(json.dumps(LEG_SEED))


def leg_usage() -> dict:
    today = time.strftime("%Y-%m-%d")
    d = {}
    if LEG_USAGE_FILE.exists():
        try:
            d = json.loads(LEG_USAGE_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            d = {}
    if not isinstance(d, dict) or d.get("date") != today:
        d = {"date": today, "legs": {}, "groups": {}}
    d.setdefault("legs", {})
    d.setdefault("groups", {})
    return d


def leg_usage_save(d: dict) -> None:
    tmp = LEG_USAGE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, LEG_USAGE_FILE)


def leg_record(leg_id: str, group: str, ok: bool, ms: int = 0,
               tok_in: int = 0, tok_out: int = 0, err: str = "", note: str = "",
               neutral: bool = False) -> None:
    """neutral=True 表示"不是腿的错"（例如调用方 max_tokens 太小，思考先吃光预算）：
    只加次数、不加失败数，免得把好腿排到后面去。"""
    with LEG_LOCK:
        d = leg_usage()
        L = d["legs"].setdefault(leg_id, {"n": 0, "fail": 0, "ms": [], "tok_in": 0, "tok_out": 0,
                                          "err": "", "note": "", "recover": 0})
        L["n"] = int(L.get("n") or 0) + 1
        if neutral:
            ok = True
        if not ok:
            L["fail"] = int(L.get("fail") or 0) + 1
        if note:
            L["note"] = str(note)[:60]
            if ok and not neutral:
                L["recover"] = int(L.get("recover") or 0) + 1
        if ms:
            L["ms"] = (list(L.get("ms") or []) + [ms])[-20:]
        L["tok_in"] = int(L.get("tok_in") or 0) + int(tok_in or 0)
        L["tok_out"] = int(L.get("tok_out") or 0) + int(tok_out or 0)
        L["err"] = str(err or "")[:160] if not ok else ""
        G = d["groups"].setdefault(group or "-", {"n": 0, "fail": 0})
        G["n"] = int(G.get("n") or 0) + 1
        if not ok:
            G["fail"] = int(G.get("fail") or 0) + 1
        try:
            leg_usage_save(d)
        except OSError:
            pass


def leg_secret(name: str) -> str:
    if not name:
        return ""
    for x in keys_load():
        if str(x.get("name")) == str(name):
            return str(x.get("key") or "")
    return ""


def leg_group_left(group: str, conf: dict, usage: dict):
    cap = ((conf.get("groups") or {}).get(group) or {}).get("per_day")
    if cap is None:
        return None
    try:
        cap = int(cap)
    except (TypeError, ValueError):
        return None
    used = int(((usage.get("groups") or {}).get(group) or {}).get("n") or 0)
    return max(0, cap - used)


def leg_minute_full(group: str) -> bool:
    conf = legs_conf()
    per_min = ((conf.get("groups") or {}).get(group) or {}).get("per_min")
    now = time.time()
    hit = [t for t in _MINUTE.get(group, []) if now - t < 60]
    _MINUTE[group] = hit
    return bool(per_min) and len(hit) >= int(per_min)


def leg_minute_mark(group: str) -> None:
    _MINUTE.setdefault(group, []).append(time.time())


def leg_pick(model: str, want_tools: bool) -> list:
    conf = legs_conf()
    usage = leg_usage()
    legs = [x for x in conf.get("legs") or [] if x.get("on", True)]
    if model and model not in ("auto", "auto-strong"):
        exact = [x for x in legs if x.get("id") == model or x.get("model") == model]
        if exact:
            return exact
    strong = model == "auto-strong"

    def rank(x):
        L = usage["legs"].get(x.get("id"), {})
        n = int(L.get("n") or 0)
        fail = (int(L.get("fail") or 0) / n) if n else 0.0
        ms = sorted(L.get("ms") or [])
        med = ms[len(ms) // 2] if ms else 0
        left = leg_group_left(x.get("group"), conf, usage)
        return (
            0 if (left is None or left > 0) else 1,   # 该组今天还能用优先
            0 if x.get("kind") == "free" else 1,    # 免费优先
            0 if (not strong or (x.get("ctx") or 0) >= 200000) else 1,
            round(fail, 2),                         # 最近老失败的往后排
            int(x["prio"]) if x.get("prio") is not None else 50,
            med,
        )
    return sorted(legs, key=rank)


def leg_call(leg: dict, body: dict, timeout: float = 45.0):
    secret = leg_secret(leg.get("key"))
    if not secret:
        raise KeyError("钥匙库里没有「%s」这把 key" % leg.get("key"))
    base = str(leg.get("base") or "").rstrip("/")
    headers = {"Content-Type": "application/json", "Authorization": "Bearer " + secret}
    if "openrouter.ai" in base:      # OpenRouter 靠这两个头做来源统计
        headers["HTTP-Referer"] = "http://127.0.0.1"
        headers["X-Title"] = "Workbench"
    req = Request(base + "/chat/completions", data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                  headers=headers, method="POST")
    with urlopen(req, timeout=timeout) as r:
        return r.status, json.loads(r.read().decode("utf-8", "replace"))


def leg_check_output(data: dict, want_tools: bool):
    """产出校验：免费腿最常见的失败是"转圈不出字"和工具参数不是合法 JSON。"""
    try:
        msg = ((data.get("choices") or [{}])[0]).get("message") or {}
    except (IndexError, AttributeError, TypeError):
        return False, "没有 choices"
    tcs = msg.get("tool_calls") or []
    content = str(msg.get("content") or "").strip()
    for tc in tcs:
        try:
            args = json.loads(tc.get("function", {}).get("arguments") or "")
        except (ValueError, TypeError, AttributeError):
            return False, "工具参数不是合法 JSON"
        if not isinstance(args, dict):
            return False, "工具参数不是对象"
    if want_tools and not tcs and not content:
        return False, "要工具调用，结果既没 tool_calls 也没正文"
    if not content and not tcs:
        return False, "空正文"
    return True, ""


LEGS_META = DATA_DIR / "legs-meta.json"
_META_LOCK = threading.Lock()
_META_BUSY = [False]


def legs_sources() -> dict:
    """从腿池推出要拉哪几家：{base_url: 用哪把钥匙}。OpenRouter 的表是公开的，不用 key。
    自己机子上的地址要跳过：那是代理或测试桩，不是能自报模型表的上游。"""
    out = {}
    for x in legs_conf().get("legs") or []:
        base = str(x.get("base") or "").rstrip("/")
        host = (base.split("//")[-1].split("/")[0].split("@")[-1])
        host = host[1:].split("]")[0] if host.startswith("[") else host.split(":")[0]
        host = host.lower()
        if not base or host in ("127.0.0.1", "localhost", "::1", "0.0.0.0"):
            continue
        if base not in out:
            out[base] = str(x.get("key") or "")
    return out


def legs_meta_load() -> dict:
    try:
        d = json.loads(LEGS_META.read_text(encoding="utf-8"))
        if isinstance(d, dict) and isinstance(d.get("sources"), dict):
            return d
    except (OSError, ValueError):
        pass
    return {"sources": {}}


def legs_meta_save(d: dict) -> None:
    try:
        LEGS_META.parent.mkdir(parents=True, exist_ok=True)
        tmp = LEGS_META.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, LEGS_META)
    except OSError:
        pass


def legs_meta_fetch_source(base: str, key_name: str) -> dict:
    """只读模型清单：不发消息、不产生计费。OpenRouter 用公开表，别家要带 key 才列得全。"""
    now = int(time.time())
    bad = {"at": now, "ok": False, "total": 0, "ids": [], "expires": {}, "price": {},
           "has_price": False, "keyed": False, "error": ""}   # 失败也要留尝试时间，别和"没试过"混成一个
    url = str(base or "").rstrip("/") + "/models"
    secret = "" if "openrouter.ai" in url else leg_secret(key_name)
    headers = {"Accept": "application/json"}
    if secret:
        headers["Authorization"] = "Bearer " + secret
    try:
        with urlopen(Request(url, headers=headers), timeout=25) as r:
            data = json.loads(r.read().decode("utf-8", "replace"))
    except Exception as exc:  # noqa: BLE001
        return dict(bad, error=(str(exc)[:160] or type(exc).__name__))
    rows = data.get("data") if isinstance(data, dict) else None
    if not isinstance(rows, list) or not rows:
        return dict(bad, error="返回里没有模型清单")
    ids, expires, price = [], {}, {}
    for m in rows:
        if not isinstance(m, dict):
            continue
        mid = str(m.get("id") or "")
        if not mid:
            continue
        ids.append(mid)
        if m.get("expiration_date"):
            expires[mid] = str(m["expiration_date"])
        p = m.get("pricing")
        if isinstance(p, dict):
            price[mid] = [p.get("input") or p.get("prompt") or 0,
                          p.get("output") or p.get("completion") or 0]
    return {"at": int(time.time()), "ok": True, "total": len(ids), "ids": ids,
            "expires": expires, "price": price, "has_price": bool(price),
            "keyed": bool(secret), "error": ""}


def legs_meta_fetch(force: bool = True) -> dict:
    """按家分别拉；一家失败不拖累别家。腿删了或换家了，旧那家的缓存要跟着清，
    不然页面上的"N 家拉不到"会一直挂着已经没人用的地址。"""
    d = legs_meta_load()
    srcs = d.setdefault("sources", {})
    cur = legs_sources()
    now = int(time.time())
    ok_n = err_n = skip_n = 0
    for base, key_name in cur.items():
        old = srcs.get(base) or {}
        gate = 600 if (old.get("at") and not old.get("ok")) else 86400
        if not force and old.get("at") and now - int(old.get("at")) < gate:
            skip_n += 1
            continue
        got = legs_meta_fetch_source(base, key_name)
        srcs[base] = got
        if got.get("ok"):
            ok_n += 1
        else:
            err_n += 1
    if cur:
        for gone in [k for k in srcs if k not in cur]:
            del srcs[gone]
    d["at"] = now
    legs_meta_save(d)
    return {"ok": err_n == 0, "sources": ok_n, "failed": err_n, "skipped": skip_n, "meta": d}


def legs_meta_refresh_async(max_age: int = 86400) -> None:
    """哪家缓存过期就后台补哪家，不挡页面渲染。失败过的家 10 分钟后就再试一次，
    别因为一次抖动被冻一整天。"""
    srcs = legs_meta_load().get("sources") or {}
    now = time.time()

    def stale_one(s):
        age = now - int((s or {}).get("at") or 0)
        if not (s or {}).get("at"):
            return True
        return age >= (600 if not s.get("ok") else max_age)

    if not any(stale_one(srcs.get(b)) for b in legs_sources()):
        return
    with _META_LOCK:
        if _META_BUSY[0]:
            return
        _META_BUSY[0] = True

    def work():
        try:
            legs_meta_fetch(force=False)
        finally:
            with _META_LOCK:
                _META_BUSY[0] = False
    threading.Thread(target=work, daemon=True).start()


def leg_status(model: str, base: str, kind: str, srcs: dict, used: dict = None) -> dict:
    """下架日 + 自报价。各家给的字段不一样，缺什么就如实标什么，不猜。
    used 是这条腿自己的调用证据：表里没有但实测能调的（别名），不该谎报成已下架。"""
    today = time.strftime("%Y-%m-%d")
    src = (srcs or {}).get(str(base or "").rstrip("/")) or {}
    used = used or {}
    n, fail = int(used.get("n") or 0), int(used.get("fail") or 0)
    out = {"expires": None, "exp_state": "未查", "days": None,
           "price_in": None, "price_out": None, "price_state": "未查",
           "price_flag": False, "src_err": ""}
    if not src.get("at"):
        return out
    if not src.get("ok"):
        out["src_err"] = str(src.get("error") or "拉不到")[:120]
        out["exp_state"] = out["price_state"] = "拉不到"
        return out
    mid = str(model or "")
    ids = src.get("ids") or []
    exp = (src.get("expires") or {}).get(mid)
    out["expires"] = exp
    if ids and mid not in ids:
        # 各家 /models 列的是官方主推名，别名（deepseek-chat 这类）常常不在表里却还能调；
        # 所以要把我们自己的调用证据一起判，不能只凭表里没有就谎报已下架。
        out["exp_state"] = "不在表·能调" if (n >= 1 and fail * 2 <= n) else "已下架"
    elif not exp:
        out["exp_state"] = "未标"
    else:
        try:
            days = int((time.mktime(time.strptime(exp, "%Y-%m-%d"))
                        - time.mktime(time.strptime(today, "%Y-%m-%d"))) // 86400)
        except ValueError:
            days = None
        out["days"] = days
        if days is None:
            out["exp_state"] = "日期读不懂"
        elif days < 0:
            out["exp_state"] = "已过期"
        elif days == 0:
            out["exp_state"] = "今天到期"
        else:
            out["exp_state"] = "还有 %d 天" % days
    if not src.get("has_price"):
        out["price_state"] = "无价字段"
        return out
    pr = (src.get("price") or {}).get(mid)
    if not pr:
        out["price_state"] = "未标"
        return out
    try:
        pin, pout = float(pr[0]), float(pr[1])
    except (TypeError, ValueError):
        out["price_state"] = "价格读不懂"
        return out
    out["price_in"], out["price_out"] = pin, pout
    if pin == 0 and pout == 0:
        out["price_state"] = "免费"
    else:
        out["price_state"] = "$%g 入 / $%g 出 每百万" % (pin * 1e6, pout * 1e6)
        out["price_flag"] = (str(kind) == "free")   # 标着免费的腿开始报价，必须刺眼
    return out


def legs_summary() -> dict:
    conf = legs_conf()
    usage = leg_usage()
    meta = legs_meta_load()
    out = []
    for x in conf.get("legs") or []:
        L = usage["legs"].get(x.get("id"), {})
        ms = sorted(L.get("ms") or [])
        exp = leg_status(x.get("model"), x.get("base") or "", x.get("kind"),
                         meta.get("sources") or {}, L)
        out.append({
            "id": x.get("id"), "label": x.get("label"), "model": x.get("model"),
            "base": x.get("base"), "kind": x.get("kind"), "group": x.get("group"),
            "prio": x.get("prio"),
            "on": bool(x.get("on", True)), "tools": x.get("tools"), "ctx": x.get("ctx"),
            "key": x.get("key"), "note": x.get("note") or "",
            "params": x.get("params") or {},
            "n": int(L.get("n") or 0), "fail": int(L.get("fail") or 0),
            "ms_med": ms[len(ms) // 2] if ms else None,
            "tok_in": int(L.get("tok_in") or 0), "tok_out": int(L.get("tok_out") or 0),
            "err": L.get("err") or "",
            "note": L.get("note") or "", "recover": int(L.get("recover") or 0),
            "left": leg_group_left(x.get("group"), conf, usage),
            "expires": exp["expires"], "exp_state": exp["exp_state"], "exp_days": exp["days"],
            "price_state": exp["price_state"], "price_flag": exp["price_flag"],
            "price_in": exp["price_in"], "price_out": exp["price_out"], "src_err": exp["src_err"],
        })
    srcs = meta.get("sources") or {}
    return {"date": usage.get("date"), "groups": conf.get("groups") or {},
            "budget": conf.get("budget") or LEG_BUDGET,
            "legs": out, "group_used": usage.get("groups") or {},
            "meta": {"at": int(meta.get("at") or 0),
                     "sources": [{"base": b, "total": int(s.get("total") or 0),
                                  "ok": bool(s.get("ok")), "has_price": bool(s.get("has_price")),
                                  "keyed": bool(s.get("keyed")), "error": s.get("error") or "",
                                  "age_min": round((time.time() - int(s.get("at") or 0)) / 60)}
                                 for b, s in srcs.items()]}}


def leg_thinking_ate_it(data: dict) -> bool:
    """正文空 + finish_reason=length ⇒ 预算被思考吃光。这种先降档重试，比直接判这条腿坏了准。"""
    try:
        ch = (data.get("choices") or [{}])[0]
    except (AttributeError, IndexError, TypeError):
        return False
    msg = ch.get("message") or {}
    return (str(ch.get("finish_reason") or "") == "length"
            and not str(msg.get("content") or "").strip()
            and not (msg.get("tool_calls") or []))


def leg_run(leg: dict, body: dict, per_leg: float, deadline: float):
    """打一条腿并做产出校验；像是"思考吃光预算"就降档重试一次。
    返回 (ok, why, data, ms, note, budget)；budget 表示失败其实是调用方 max_tokens 太小，
    不是这条腿坏了。网络/HTTP 异常往上抛，由调用方记账。"""
    t0 = time.time()
    want_tools = bool(body.get("tools"))
    _, data = leg_call(leg, body, min(per_leg, max(0.5, deadline - t0)))
    ok, why = leg_check_output(data, want_tools)
    note = ""
    small = isinstance(body.get("max_tokens"), (int, float))
    budget = leg_thinking_ate_it(data) and small
    if not ok and leg_thinking_ate_it(data) and "reasoning_effort" not in body:
        left = deadline - time.time()
        if left > 1.0:
            b2 = dict(body)
            b2["reasoning_effort"] = "low"
            data2 = None
            try:
                _, data2 = leg_call(leg, b2, min(per_leg, left))
            except Exception:  # noqa: BLE001 降档这一枪自己失败就按第一枪的结果算
                data2 = None
            if data2 is not None:
                ok, why = leg_check_output(data2, want_tools)
                data = data2
                budget = leg_thinking_ate_it(data2) and small
                note = "降档重试" if ok else ("预算太小" if budget else "降档也没救回")
    return ok, why, data, int((time.time() - t0) * 1000), note, budget


def legs_mut(fn):
    with LEG_LOCK:
        conf = legs_conf()
        out = fn(conf)
        legs_save(conf)
        return out if out is not None else conf


def leg_id_ok(s: str) -> bool:
    return bool(re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,39}", str(s or "")))


def legs_upsert(obj: dict):
    lid = str(obj.get("id") or "").strip().lower()
    if not lid:
        base = re.sub(r"[^a-z0-9]+", "-", str(obj.get("label") or "leg").lower()).strip("-")[:24] or "leg"
        n = 0
        have = {str(x.get("id")) for x in legs_conf().get("legs") or []}
        while (base if n == 0 else "%s%d" % (base, n)) in have:
            n += 1
        lid = base if n == 0 else "%s%d" % (base, n)
    if not leg_id_ok(lid):
        raise ValueError("腿 id 只能用小写字母、数字、- 和 _")
    url = str(obj.get("base") or "").strip()
    if not url.startswith(("http://", "https://")):
        raise ValueError("base 要填 http(s):// 开头的地址")
    if not str(obj.get("model") or "").strip():
        raise ValueError("上游模型名不能空")
    row = {"id": lid, "label": str(obj.get("label") or lid)[:40], "base": url[:200],
           "model": str(obj.get("model") or "").strip()[:80], "key": str(obj.get("key") or "").strip()[:60],
           "group": str(obj.get("group") or "paid").strip()[:20],
           "kind": "free" if obj.get("kind") == "free" else "paid",
           "prio": int(obj.get("prio") or 50), "ctx": obj.get("ctx") or None,
           "tools": str(obj.get("tools") or "未核")[:12],
           "note": str(obj.get("note") or "")[:120], "on": bool(obj.get("on", True))}
    if isinstance(obj.get("params"), dict):
        row["params"] = dict(obj["params"])
    def f(conf):
        items = conf.setdefault("legs", [])
        gname = row["group"]
        if gname and gname not in (conf.get("groups") or {}):
            conf.setdefault("groups", {})[gname] = {"label": gname, "per_day": None,
                                                    "note": "新建的组，上限未核"}
        for i, x in enumerate(items):
            if str(x.get("id")) == lid:
                merged = dict(x)
                merged.update(row)
                if obj.get("prio") is None:
                    merged["prio"] = x.get("prio", 50)
                if not row.get("params") and x.get("params"):
                    merged["params"] = x["params"]      # 别把已有的默认参数抹掉
                items[i] = merged
                return merged
        items.append(row)
        return row
    return legs_mut(f)


def legs_set_prio(lid: str, direction: str):
    """只改被点的那一条：挪到相邻那条的前/后，不重排整张表。"""
    def f(conf):
        items = sorted(conf.get("legs") or [], key=lambda x: (int(x.get("prio") or 50), str(x.get("id"))))
        idx = next((i for i, x in enumerate(items) if str(x.get("id")) == lid), -1)
        if idx < 0:
            raise ValueError("没有这条腿")
        if direction == "up" and idx == 0:
            return items[idx]
        if direction == "down" and idx == len(items) - 1:
            return items[idx]
        nb = items[idx - 1] if direction == "up" else items[idx + 1]
        np = int(nb.get("prio") or 50)
        newp = np - 1 if direction == "up" else np + 1
        for x in conf["legs"]:
            if str(x.get("id")) == lid:
                x["prio"] = newp
                return x
        return None
    return legs_mut(f)


def legs_probe(lid: str) -> dict:
    """真打一次这条腿（会花掉一次额度），只回结论不回正文。"""
    leg = next((x for x in legs_conf().get("legs") or [] if str(x.get("id")) == lid), None)
    if not leg:
        return {"ok": False, "error": "没有这条腿"}
    gid = str(leg.get("group") or "-")
    # 推理型模型会先烧 reasoning_tokens，预算给小了正文就是空的——8 会被误判成"不出字"
    body = {"model": leg.get("model"), "max_tokens": 200,
            "messages": [{"role": "user", "content": "只回一个字：好"}]}
    for pk, pv in (leg.get("params") or {}).items():
        body[pk] = pv          # 探一枪要按这条腿将来的真实用法试，所以腿的参数覆盖探测默认
    per_leg, total = leg_budget()
    t_all = time.time()
    try:
        ok, why, data, ms, note, budget = leg_run(leg, body, per_leg, t_all + total)
    except HTTPError as exc:
        try:
            detail = exc.read().decode("utf-8", "replace")[:200]
        except Exception:  # noqa: BLE001
            detail = ""
        ms = int((time.time() - t_all) * 1000)
        w = "HTTP %s %s" % (exc.code, detail)
        leg_record(lid, gid, False, ms, err=w)
        return {"ok": False, "ms": ms, "http": exc.code, "why": w[:180], "error": detail[:200]}
    except Exception as exc:  # noqa: BLE001
        ms = int((time.time() - t_all) * 1000)
        why = "超时 %.0fs" % per_leg if isinstance(exc, (TimeoutError, socket.timeout)) else str(exc)[:180]
        leg_record(lid, gid, False, ms, err=why)
        return {"ok": False, "ms": ms, "why": why, "error": why}
    leg_minute_mark(gid)
    u = data.get("usage") or {}
    leg_record(lid, gid, ok, ms, u.get("prompt_tokens"), u.get("completion_tokens"),
               err=why, note=note or ("预算太小" if budget else ""), neutral=budget)
    txt = ""
    try:
        txt = str(((data.get("choices") or [{}])[0].get("message") or {}).get("content") or "")[:40]
    except (AttributeError, IndexError, TypeError):
        pass
    rt = int(((u.get("completion_tokens_details") or {}).get("reasoning_tokens")) or 0)
    return {"ok": ok, "ms": ms, "why": why, "sample": txt, "thinking": rt, "note": note,
            "budget": budget,
            "usage": [int(u.get("prompt_tokens") or 0), int(u.get("completion_tokens") or 0)]}


CC_SESSIONS = DATA_DIR / "cc-sessions.json"
CC_MAX_SESSIONS = 30


def cc_sessions() -> list:
    try:
        d = json.loads(CC_SESSIONS.read_text(encoding="utf-8"))
        return d if isinstance(d, list) else []
    except (OSError, ValueError):
        return []


def cc_save_sessions(items: list) -> None:
    try:
        CC_SESSIONS.parent.mkdir(parents=True, exist_ok=True)
        CC_SESSIONS.write_text(json.dumps(items[:CC_MAX_SESSIONS], ensure_ascii=False, indent=1),
                               encoding="utf-8")
    except OSError:
        pass


def cc_upsert_session(obj: dict) -> dict:
    items = cc_sessions()
    sid = str(obj.get("id") or "").strip() or ("s%d" % int(time.time() * 1000))
    cur = next((x for x in items if x.get("id") == sid), None)
    if cur is None:
        cur = {"id": sid}
        items.insert(0, cur)
    for k in ("title", "cwd", "html", "sid"):
        if obj.get(k) is not None:
            cur[k] = obj[k]
    cur["at"] = int(time.time())
    items.sort(key=lambda x: x.get("at") or 0, reverse=True)
    cc_save_sessions(items)
    return cur


CC_UPDATE = {"at": 0.0, "data": None}


def cc_version() -> str:
    try:
        f = (Path(os.environ.get("APPDATA", "")) / "npm" / "node_modules" /
             "@anthropic-ai" / "claude-code" / "package.json")
        return str(json.loads(f.read_text(encoding="utf-8")).get("version") or "")
    except Exception:  # noqa: BLE001
        return ""


def cc_latest() -> str:
    for url in ("https://registry.npmmirror.com/@anthropic-ai/claude-code/latest",
                "https://registry.npmjs.org/@anthropic-ai/claude-code/latest"):
        try:
            with urlopen(url, timeout=8) as r:
                v = json.loads(r.read().decode("utf-8")).get("version")
                if v:
                    return str(v)
        except Exception:  # noqa: BLE001
            continue
    return ""


def _vkey(v: str):
    out = []
    for part in v.split(".")[:3]:
        num = ""
        for ch in part:
            if ch.isdigit():
                num += ch
            else:
                break
        out.append(int(num or 0))
    return out + [0] * (3 - len(out))


YAI_UPDATE = {"at": 0.0, "data": None}


def yai_update(force: bool = False) -> dict:
    now = time.time()
    if not force and YAI_UPDATE["data"] and now - YAI_UPDATE["at"] < 600:
        return YAI_UPDATE["data"]
    git = shutil.which("git") or r"D:\soft\Git\cmd\git.exe"

    def run(*args, timeout: float = 20.0) -> str:
        try:
            r = subprocess.run([git, "-C", str(YAI_DIR), *args], capture_output=True, timeout=timeout,
                               creationflags=0x08000000 if os.name == "nt" else 0)
            return (r.stdout or b"").decode("utf-8", "replace").strip()
        except Exception:  # noqa: BLE001
            return ""

    head = run("rev-parse", "--short", "HEAD")
    date = run("log", "-1", "--format=%cd", "--date=short")
    subject = run("log", "-1", "--format=%s")
    behind = None
    if run("fetch", "--quiet", timeout=30) or True:
        cnt = run("rev-list", "--count", "HEAD..@{u}")
        if cnt.isdigit():
            behind = int(cnt)
    data = {"installed": head, "date": date, "subject": subject[:80],
            "behind": behind, "has_update": bool(behind and behind > 0)}
    YAI_UPDATE["data"] = data
    YAI_UPDATE["at"] = now
    return data


def claude_cmd() -> list:
    """优先用 npm 包里的原生 exe，其次 PATH 上的 shim（.cmd 要走 cmd 才认）。"""
    native = (Path(os.environ.get("APPDATA", "")) / "npm" / "node_modules" /
              "@anthropic-ai" / "claude-code" / "bin" / "claude.exe")
    if native.exists():
        return [str(native)]
    exe = shutil.which("claude") or ""
    if not exe:
        cand = Path(os.environ.get("APPDATA", "")) / "npm" / "claude.cmd"
        exe = str(cand) if cand.exists() else ""
    if not exe:
        return []
    return ["cmd", "/c", exe] if exe.lower().endswith(".cmd") else [exe]


def cc_env() -> dict:
    env = dict(os.environ)
    env.pop("ANTHROPIC_API_KEY", None)
    # Claude Code 优先用 bash；没有 bash 才退回 PowerShell——而它这台机器上的 PowerShell 工具会报
    # 「命令行太长」，所有命令都跑不起来。Git Bash 一直在，只是不在 PATH 上。
    git_bin = Path(r"D:\soft\Git\bin")
    if git_bin.is_dir():
        parts = [str(git_bin), str(git_bin.parent / "usr" / "bin")]
        cur = env.get("PATH", "")
        env["PATH"] = os.pathsep.join(parts + ([cur] if cur else []))
    c = llm_active()
    env["ANTHROPIC_BASE_URL"] = c.get("baseUrl") or "https://api.deepseek.com/anthropic"
    model = c.get("model") or CC_MODEL
    env["ANTHROPIC_MODEL"] = model
    env["ANTHROPIC_DEFAULT_OPUS_MODEL"] = model
    env["ANTHROPIC_DEFAULT_SONNET_MODEL"] = model
    env["ANTHROPIC_DEFAULT_HAIKU_MODEL"] = model
    if c.get("apiKey"):
        env["ANTHROPIC_AUTH_TOKEN"] = c["apiKey"]
    return env


def _cc_brief(name: str, inp) -> str:
    if not isinstance(inp, dict):
        return ""
    for key in ("file_path", "path", "command", "pattern", "url", "query"):
        if inp.get(key):
            return str(inp[key])[:120]
    return ""


def cc_run(task: str, cwd: str, resume: str = "", timeout: float = 900.0) -> dict:
    """跑一次 claude -p，把 stream-json 折成前端能画的步骤。"""
    cmd = claude_cmd()
    if not cmd:
        return {"error": "没找到 claude（先 npm i -g @anthropic-ai/claude-code）"}
    if not cwd or not Path(cwd).is_dir():
        return {"error": "工作目录不存在：%s" % (cwd or "（没选）")}
    args = cmd + ["-p", "--output-format", "stream-json", "--verbose",
                  "--permission-mode", cc_perm()]
    if resume:
        args += ["--resume", resume]
    t0 = time.time()
    try:
        p = subprocess.run(args, cwd=cwd, env=cc_env(), input=task.encode("utf-8"),
                           capture_output=True, timeout=timeout,
                           creationflags=0x08000000 if os.name == "nt" else 0)
    except subprocess.TimeoutExpired:
        return {"error": "超过 %d 秒还没跑完" % int(timeout)}
    except OSError as exc:
        return {"error": "启动失败：%s" % str(exc)[:160]}

    out = (p.stdout or b"").decode("utf-8", "replace")
    err = (p.stderr or b"").decode("utf-8", "replace")
    steps, final, cost, turns, sid = [], "", None, 0, ""
    for line in out.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        kind = ev.get("type")
        if kind == "assistant":
            for blk in (ev.get("message") or {}).get("content") or []:
                if blk.get("type") == "text" and (blk.get("text") or "").strip():
                    steps.append({"kind": "text", "text": blk["text"].strip()})
                elif blk.get("type") == "tool_use":
                    steps.append({"kind": "tool", "name": blk.get("name"),
                                  "brief": _cc_brief(blk.get("name"), blk.get("input"))})
        elif kind == "user":
            for blk in (ev.get("message") or {}).get("content") or []:
                if blk.get("type") == "tool_result":
                    raw = blk.get("content")
                    txt = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False)
                    steps.append({"kind": "result",
                                  "err": bool(blk.get("is_error")),
                                  "text": (txt or "")[:220]})
        elif kind == "result":
            sid = ev.get("session_id") or sid
            final = ev.get("result") or ""
            cost = ev.get("total_cost_usd")
            turns = ev.get("num_turns") or 0
    return {
        "ok": True,
        "session": sid,
        "final": final,
        "steps": steps[:120],
        "cost": cost,
        "turns": turns,
        "seconds": round(time.time() - t0, 1),
        "stderr": err[-500:] if (p.returncode and not final) else "",
    }


def cc_stream(task: str, cwd: str, emit, session: str = "") -> None:
    """跑一次 claude，把 stream-json 逐行转成小事件交给 emit（SSE 用）。"""
    cmd = claude_cmd()
    if not cmd:
        emit({"t": "error", "text": "没找到 claude（先 npm i -g @anthropic-ai/claude-code）"})
        return
    if not cwd or not Path(cwd).is_dir():
        emit({"t": "error", "text": "工作目录不存在：%s" % (cwd or "（没选）")})
        return
    args = cmd + ["-p", "--output-format", "stream-json", "--verbose",
                  "--permission-mode", cc_perm(), "--include-partial-messages"]
    if session:
        args += ["--resume", session]
    t0 = time.time()
    try:
        proc = subprocess.Popen(args, cwd=cwd, env=cc_env(), stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                creationflags=0x08000000 if os.name == "nt" else 0)
    except OSError as exc:
        emit({"t": "error", "text": "启动失败：%s" % str(exc)[:160]})
        return
    try:
        proc.stdin.write(task.encode("utf-8"))
        proc.stdin.close()
    except OSError:
        pass

    got_final = False
    saw_delta = False
    tail_text = ""
    for raw in proc.stdout:
        line = raw.decode("utf-8", "replace").strip()
        if not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        kind = ev.get("type")
        if kind == "system" and ev.get("session_id"):
            emit({"t": "session", "id": ev["session_id"]})
        if kind == "stream_event":
            e = ev.get("event") or {}
            if e.get("type") == "content_block_delta":
                d = e.get("delta") or {}
                if d.get("type") == "text_delta" and d.get("text"):
                    saw_delta = True
                    emit({"t": "delta", "text": d["text"]})
        elif kind == "assistant":
            for blk in (ev.get("message") or {}).get("content") or []:
                if blk.get("type") == "tool_use":
                    emit({"t": "tool", "name": blk.get("name"),
                          "brief": _cc_brief(blk.get("name"), blk.get("input"))})
                elif blk.get("type") == "text" and (blk.get("text") or "").strip():
                    tail_text = blk["text"].strip()
        elif kind == "user":
            for blk in (ev.get("message") or {}).get("content") or []:
                if blk.get("type") == "tool_result":
                    raw_c = blk.get("content")
                    txt = raw_c if isinstance(raw_c, str) else json.dumps(raw_c, ensure_ascii=False)
                    emit({"t": "result", "err": bool(blk.get("is_error")),
                          "text": (txt or "")[:400]})
        elif kind == "result":
            got_final = True
            text = ev.get("result") or ("" if saw_delta else tail_text)
            emit({"t": "final", "text": text,
                  "cost": ev.get("total_cost_usd"), "turns": ev.get("num_turns") or 0,
                  "seconds": round(time.time() - t0, 1)})
    try:
        proc.wait(timeout=5)
    except Exception:  # noqa: BLE001
        pass
    if not got_final:
        err = ""
        try:
            err = (proc.stderr.read() or b"").decode("utf-8", "replace").strip()
        except Exception:  # noqa: BLE001
            pass
        emit({"t": "error", "text": (err or "claude 没有返回结果")[:300]})


def ui_state() -> dict:
    try:
        return json.loads(UI_STATE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def save_ui_state(data: dict) -> None:
    try:
        UI_STATE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


_TRAFFIC_CACHE = {"at": 0.0, "data": None}
_TRAFFIC_LOCK = threading.Lock()
CACHE_SECONDS = 120


def port_open(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket() as s:
        s.settimeout(0.4)
        return s.connect_ex((host, port)) == 0


def ensure_wechat():
    if port_open(WECHAT_PORT):
        return True
    if not WECHAT_PY.exists():
        return False
    flags = 0x08000000 if os.name == "nt" else 0
    try:
        subprocess.Popen([str(WECHAT_PY), "-m", "wn", "serve", "--lan"], cwd=str(WECHAT_DIR),
                         creationflags=flags,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        return False
    for _ in range(24):
        if port_open(WECHAT_PORT):
            return True
        time.sleep(0.5)
    return False


YAI_START_LOCK = threading.Lock()

# ---------- YAI 的 LLM 配置（在工作台里改，不再手写 .env） ----------
YAI_PROFILES = DATA_DIR / "yai-profiles.json"
YAI_PF_LOCK = threading.Lock()
# 种子就是 2026-11-04 从 YAI .env 原样读出来的那一套；active 留空 = 不注入，行为与今天完全一致
YAI_PF_SEED = {
    "mode": "direct",
    "active": "",
    "profiles": [
        {"id": "suanli", "name": "算力网关（今天这套）", "base": "https://api.suanli.cn/v1",
         "model": "deepseek/deepseek-v4.1-flash-1017", "strong": "deepseek/deepseek-v4.1-flash-1017",
         "key_ref": "suanli.cn",
         "note": "key 与钥匙库 suanli.cn 实测同一把；从 YAI .env 原样读出"},
    ],
}


def yai_pf_load() -> dict:
    if not YAI_PROFILES.exists():
        try:
            yai_pf_save(YAI_PF_SEED)
        except OSError:
            pass
        return json.loads(json.dumps(YAI_PF_SEED))
    try:
        d = json.loads(YAI_PROFILES.read_text(encoding="utf-8"))
        if isinstance(d, dict) and isinstance(d.get("profiles"), list):
            d.setdefault("mode", "direct")
            d.setdefault("active", "")
            return d
    except (OSError, ValueError):
        pass
    return json.loads(json.dumps(YAI_PF_SEED))


def yai_pf_save(d: dict) -> None:
    YAI_PROFILES.parent.mkdir(parents=True, exist_ok=True)
    tmp = YAI_PROFILES.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, YAI_PROFILES)


def yai_pf_active() -> dict:
    d = yai_pf_load()
    pid = str(d.get("active") or "")
    pf = next((x for x in d.get("profiles") or [] if str(x.get("id")) == pid), None)
    return {"mode": str(d.get("mode") or "direct"), "profile": pf}


def yai_llm_stamp() -> str:
    d = yai_pf_load()
    if not str(d.get("active") or ""):
        return ""          # 没注入就没有指纹；造个 "|direct" 会让每次比对都失败、反复重开 YAI
    return "%s|%s" % (str(d.get("active") or ""), str(d.get("mode") or "direct"))


def yai_env_inject(env: dict) -> str:
    """激活了配置就注入环境变量（load_dotenv 用的是 setdefault，注入值优先于 .env）；
    没激活就什么都不做，保持他手写 .env 的老行为。"""
    d = yai_pf_load()
    mode = str(d.get("mode") or "direct")
    pf = yai_pf_active()["profile"]
    if not pf:
        return ""
    env["WB_LLM_STAMP"] = yai_llm_stamp()
    if mode == "proxy":
        env["OPENAI_BASE_URL"] = "http://127.0.0.1:%d/v1" % HTTP_PORT
        env["LLM_MODEL"] = "auto"
        env["LLM_STRONG_MODEL"] = "auto-strong"
        env["OPENAI_API_KEY"] = "wb-proxy"      # 真 key 由代理内部按腿取，不落这个环境变量
        return "proxy"
    secret = leg_secret(pf.get("key_ref"))
    if not secret:
        env.pop("WB_LLM_STAMP", None)
        return ""
    env["OPENAI_BASE_URL"] = str(pf.get("base") or "")
    env["LLM_MODEL"] = str(pf.get("model") or "")
    env["LLM_STRONG_MODEL"] = str(pf.get("strong") or pf.get("model") or "")
    env["OPENAI_API_KEY"] = secret
    return "direct"


def yai_effective() -> dict:
    """面板和状态要用的那份"现在生效的是什么"。"""
    d = yai_pf_load()
    act = yai_pf_active()
    pf = act["profile"]
    if pf and act["mode"] == "proxy":
        return {"source": "聚合代理", "model": "auto / auto-strong",
                "base": "http://127.0.0.1:%d/v1" % HTTP_PORT,
                "inject_base": "http://127.0.0.1:%d/v1" % HTTP_PORT,
                "profile": pf.get("name"), "stamp": yai_llm_stamp()}
    if pf and act["mode"] == "direct" and leg_secret(pf.get("key_ref")):
        return {"source": "工作台注入", "model": pf.get("model"), "base": pf.get("base"),
                "inject_base": str(pf.get("base") or ""),
                "profile": pf.get("name"), "stamp": yai_llm_stamp()}
    return {"source": "YAI 的 .env", "model": yai_model_name() or "—",
            "base": "（读 .env）", "inject_base": "", "profile": "", "stamp": ""}


def yai_profiles_payload() -> dict:
    d = yai_pf_load()
    rows = []
    for x in d.get("profiles") or []:
        rows.append({"id": x.get("id"), "name": x.get("name"), "base": x.get("base"),
                     "model": x.get("model"), "strong": x.get("strong"),
                     "key_ref": x.get("key_ref"), "note": x.get("note") or "",
                     "key_ok": bool(leg_secret(x.get("key_ref"))),
                     "active": str(x.get("id")) == str(d.get("active") or "")})
    return {"ok": True, "mode": str(d.get("mode") or "direct"),
            "active": str(d.get("active") or ""), "profiles": rows,
            "effective": yai_effective(), "proxy_base": "http://127.0.0.1:%d/v1" % HTTP_PORT,
            "keys": [str(x.get("name")) for x in keys_load()],
            "legs": [{"id": x["id"], "label": x["label"], "model": x["model"], "on": x["on"],
                      "kind": x["kind"], "group": x["group"]} for x in legs_summary()["legs"]]}


def agent_code_stamp() -> str:
    """与 serve.py 里的 _code_stamp 算同一个指纹：agent 代码改过就必须重启助手。"""
    h = 0
    for name in ("serve.py", "capabilities.py"):
        try:
            h = zlib.crc32((YAI_RUNNER.parent / name).read_bytes(), h)
        except OSError:
            return ""
    return "%08x" % h


def yai_is_current() -> bool:
    """8013 上那个进程是不是「这一轮工作台 + 这一版 agent 代码」。"""
    try:
        d = yai_request("/workbench/health", timeout=3)
    except Exception:  # noqa: BLE001
        return False
    if str(d.get("wb", "")).rstrip("/") != "http://127.0.0.1:%d" % HTTP_PORT:
        return False
    if str(d.get("llm") or "") != yai_llm_stamp():
        return False          # 换了 LLM 配置就等于换了进程，下次用助手时自动重开
    want = str(yai_effective().get("inject_base") or "")
    if want and str(d.get("base") or "") != want:
        return False          # 工作台重启换了端口，YAI 还指着旧端口的代理
    return str(d.get("code") or "") == agent_code_stamp()


def ensure_yai(timeout: float = 60.0) -> bool:
    """按需拉起 YAI 的工作台宿主（agent/serve.py，uvicorn + FastAPI）。"""
    if port_open(YAI_PORT):
        if yai_is_current():
            return True
        if not stop_yai():  # 8013 被别的进程占着，别硬抢
            return False
    if not YAI_PY.exists() or not YAI_RUNNER.exists():
        return False
    with YAI_START_LOCK:
        if port_open(YAI_PORT):
            return True
        flags = 0x08000000 if os.name == "nt" else 0
        env = dict(os.environ)
        env["WB_URL"] = "http://127.0.0.1:%d" % HTTP_PORT
        env["YAI_PORT"] = str(YAI_PORT)
        env["PYTHONIOENCODING"] = "utf-8"
        yai_env_inject(env)
        try:
            log = open(YAI_LOG, "ab")
            subprocess.Popen([str(YAI_PY), str(YAI_RUNNER)], cwd=str(YAI_DIR),
                             env=env, creationflags=flags, stdout=log, stderr=log)
        except OSError:
            return False
        deadline = time.time() + timeout
        while time.time() < deadline:
            if port_open(YAI_PORT):
                return True
            time.sleep(0.5)
    return False


def stop_yai() -> bool:
    """结束工作台拉起的助手服务；只杀确认过命令行含 serve.py 的那个 PID。"""
    flags = 0x08000000 if os.name == "nt" else 0
    try:
        out = subprocess.run(["netstat", "-ano"], capture_output=True, timeout=10,
                             creationflags=flags).stdout.decode("utf-8", "replace")
    except Exception:  # noqa: BLE001
        return False
    pid = ""
    for line in out.splitlines():
        if ("127.0.0.1:%d" % YAI_PORT) in line and "LISTENING" in line:
            pid = line.split()[-1]
            break
    if not pid:
        return True
    try:
        info = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "(Get-CimInstance Win32_Process -Filter 'ProcessId=%s').CommandLine" % pid],
            capture_output=True, timeout=15, creationflags=flags).stdout.decode("utf-8", "replace")
    except Exception:  # noqa: BLE001
        return False
    if "serve.py" not in info:
        return False
    subprocess.run(["taskkill", "/PID", pid, "/F"], capture_output=True, timeout=10,
                   creationflags=flags)
    for _ in range(24):
        if not port_open(YAI_PORT):
            return True
        time.sleep(0.25)
    return not port_open(YAI_PORT)


def yai_model_name() -> str:
    try:
        for line in (YAI_DIR / ".env").read_text(encoding="utf-8").splitlines():
            if line.strip().startswith("LLM_MODEL="):
                return line.split("=", 1)[1].strip()
    except OSError:
        pass
    return ""


def yai_request(path: str, payload=None, timeout: float = 10.0):
    url = "http://127.0.0.1:%d%s" % (YAI_PORT, path)
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = Request(url, data=data, headers=headers,
                  method="POST" if data is not None else "GET")
    with urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def load_traffic_module():
    spec = importlib.util.spec_from_file_location("traffic_monitor", str(TRAFFIC_MODULE))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)   # noqa: S301 —— 本地自己的脚本
    return mod


def build_traffic_payload() -> dict:
    mod = load_traffic_module()
    cfg = mod.load_config()
    token = cfg.get("token") or ""
    repos = cfg.get("repos") or []
    snaps = mod.load_snapshots()
    fetched: dict = {}
    if repos:
        def fetch_one(full: str):
            try:
                return ("ok", mod.fetch_repo(full, token))
            except Exception as exc:  # noqa: BLE001
                return ("err", str(exc)[:160])
        with ThreadPoolExecutor(max_workers=min(8, len(repos))) as pool:
            for full, result in zip(repos, pool.map(fetch_one, repos)):
                fetched[full] = result
    out = []
    for full in repos:
        status, raw = fetched.get(full, ("err", "未取到数据"))
        if status == "err":
            out.append({"name": full, "error": str(raw)[:160]})
            continue
        repo = raw.get("repo") or {}
        v = mod.views_summary(raw)
        # /clones 把每日桶放在 clones 键下，views_summary 只认 views 键
        _cl = raw.get("clones")
        c = mod.views_summary({"views": {**_cl, "views": _cl.get("clones") or []}}) \
            if isinstance(_cl, dict) else None
        item = {
            "name": full,
            "stars": int(repo.get("stargazers_count") or 0),
            "forks": int(repo.get("forks_count") or 0),
            "views": None,
            "clones": None,
            "downloads": (raw.get("downloads") or {}).get("total", 0),
            "release_count": (raw.get("downloads") or {}).get("release_count", 0),
        }
        if v:
            total, uniq, daily = v
            rows = []
            for b in daily:
                rows.append({"date": (b.get("timestamp") or "")[:10],
                             "count": int(b.get("count") or 0),
                             "uniques": int(b.get("uniques") or 0)})
            item["views"] = {"total": total, "uniques": uniq, "daily": rows}
        if c:
            total, uniq, daily = c
            rows = []
            for b in daily:
                rows.append({"date": (b.get("timestamp") or "")[:10],
                             "count": int(b.get("count") or 0),
                             "uniques": int(b.get("uniques") or 0)})
            item["clones"] = {"total": total, "uniques": uniq, "daily": rows}
        # 长期（快照 + 当前窗口去重拼接）
        try:
            containers = list(snaps.get(full, []) or []) if isinstance(snaps, dict) else []
            long_total, long_uniq, start, days = mod.longterm_from_daily(containers, "daily")
            if item["views"]:
                allv = containers + [{"daily": item["views"]["daily"]}]
                long_total, long_uniq, start, days = mod.longterm_from_daily(allv, "daily")
            item["longterm"] = {"views": long_total, "uniques": long_uniq,
                                "start": start, "days": days}
        except Exception:  # noqa: BLE001
            item["longterm"] = None
        # 来源 / 热门页面 / Release 明细（原版桌面应用都有，内嵌版补齐）
        refs = raw.get("referrers")
        item["referrers"] = [
            {"name": r.get("referrer") or "—", "count": int(r.get("count") or 0),
             "uniques": int(r.get("uniques") or 0)}
            for r in (refs if isinstance(refs, list) else [])][:5]
        paths = raw.get("paths")
        item["paths"] = [
            {"path": r.get("path") or "—", "title": r.get("title") or "",
             "count": int(r.get("count") or 0), "uniques": int(r.get("uniques") or 0)}
            for r in (paths if isinstance(paths, list) else [])][:5]
        rel = (raw.get("downloads") or {}).get("releases") or []
        item["releases"] = [
            {"tag": r.get("tag") or "?", "name": r.get("name") or r.get("tag") or "?",
             "downloads": int(r.get("downloads") or 0), "published": r.get("published") or ""}
            for r in rel][:10]
        # 快照历史（长期序列靠它）
        rows = snaps.get(full, []) if isinstance(snaps, dict) else []
        item["snapshots"] = {
            "count": len(rows),
            "last": rows[-1].get("date") if rows else None,
            "list": [{"date": r.get("date"), "views": int(r.get("views_total") or 0),
                      "uniques": int(r.get("uniques_total") or 0),
                      "daily": [{"d": (b.get("timestamp") or "")[:10],
                                 "c": int(b.get("count") or 0),
                                 "u": int(b.get("uniques") or 0)}
                                for b in (r.get("daily") or [])]}
                     for r in rows][-60:],
        }
        out.append(item)
    return {"at": time.strftime("%H:%M:%S"), "repos": out}


TRAFFIC_DISK_CACHE = DATA_DIR / "traffic-cache.json"
_TRAFFIC_REFRESHING = False


def load_traffic_disk_cache():
    try:
        data = json.loads(TRAFFIC_DISK_CACHE.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("repos"), list):
            return data
    except Exception:  # noqa: BLE001
        pass
    return None


def save_traffic_disk_cache(data: dict) -> None:
    try:
        tmp = TRAFFIC_DISK_CACHE.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, TRAFFIC_DISK_CACHE)
    except Exception:  # noqa: BLE001
        pass


def traffic_refresh() -> dict:
    data = build_traffic_payload()
    save_traffic_disk_cache(data)
    with _TRAFFIC_LOCK:
        _TRAFFIC_CACHE["data"] = data
        _TRAFFIC_CACHE["at"] = time.time()
    d = dict(data)
    d["cached"] = False
    return d


def refresh_traffic_async() -> None:
    global _TRAFFIC_REFRESHING
    with _TRAFFIC_LOCK:
        if _TRAFFIC_REFRESHING:
            return
        _TRAFFIC_REFRESHING = True

    def run():
        global _TRAFFIC_REFRESHING
        try:
            traffic_refresh()
        except Exception:  # noqa: BLE001
            pass
        finally:
            with _TRAFFIC_LOCK:
                _TRAFFIC_REFRESHING = False

    threading.Thread(target=run, daemon=True).start()


def traffic_cached() -> dict:
    now = time.time()
    with _TRAFFIC_LOCK:
        if _TRAFFIC_CACHE["data"] is None:
            disk = load_traffic_disk_cache()
            if disk:
                _TRAFFIC_CACHE["data"] = disk
                _TRAFFIC_CACHE["at"] = 0.0
        if _TRAFFIC_CACHE["data"] and now - _TRAFFIC_CACHE["at"] < CACHE_SECONDS:
            d = dict(_TRAFFIC_CACHE["data"])
            d["cached"] = True
            return d
        stale = dict(_TRAFFIC_CACHE["data"]) if _TRAFFIC_CACHE["data"] else None
    if stale is not None:
        stale["cached"] = True
        refresh_traffic_async()
        return stale
    return traffic_refresh()


_STAR_CACHE: dict = {}


def stars_payload(repo: str, force: bool = False) -> dict:
    """拉某个仓库的 star 墙（带 star 时间）。带 5 分钟缓存，避免反复打 GitHub。"""
    now = time.time()
    hit = _STAR_CACHE.get(repo)
    if hit and not force and now - hit[0] < 300:
        d = dict(hit[1])
        d["cached"] = True
        return d
    token = load_traffic_module().load_config().get("token") or ""
    out = []
    for page in (1, 2):
        url = "https://api.github.com/repos/%s/stargazers?per_page=100&page=%d" % (repo, page)
        req = Request(url, headers={
            "Accept": "application/vnd.github.star+json",
            "Authorization": "Bearer %s" % token,
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "workbench",
        })
        with urlopen(req, timeout=20) as r:
            rows = json.loads(r.read().decode("utf-8"))
        if not rows:
            break
        for it in rows:
            u = it.get("user") or {}
            out.append({"login": u.get("login"), "avatar": u.get("avatar_url"),
                        "url": u.get("html_url"), "starred_at": it.get("starred_at")})
        if len(rows) < 100:
            break
    data = {"repo": repo, "count": len(out), "stars": out, "cached": False}
    _STAR_CACHE[repo] = (time.time(), data)
    return data


_AVATAR_CACHE: dict = {}


def avatar_bytes(url: str):
    """把 GitHub 头像取回本地转给页面，避免浏览器直连 githubusercontent 失败。"""
    if not url.startswith("https://avatars.githubusercontent.com/"):
        raise ValueError("只代理 githubusercontent 头像")
    hit = _AVATAR_CACHE.get(url)
    if hit:
        return hit
    req = Request(url, headers={"User-Agent": "workbench"})
    with urlopen(req, timeout=15) as r:
        ctype = r.headers.get("Content-Type") or "image/png"
        data = r.read()
    if len(data) > 512 * 1024:
        raise ValueError("头像过大")
    if len(_AVATAR_CACHE) > 300:
        _AVATAR_CACHE.clear()
    _AVATAR_CACHE[url] = (ctype, data)
    return ctype, data


_QUOTA_CACHE = {"at": 0.0, "data": None}
QUOTA_CACHE_SECONDS = 60
_QODER_CACHE = {"at": 0.0, "data": None}
QODER_CACHE_SECONDS = 45


def qoder_cached(force: bool = False) -> dict:
    now = time.time()
    if not force and _QODER_CACHE["data"] and now - _QODER_CACHE["at"] < QODER_CACHE_SECONDS:
        return dict(_QODER_CACHE["data"])
    d = qoder_payload()
    _QODER_CACHE["data"] = d
    _QODER_CACHE["at"] = time.time()
    return dict(d)


def quota_payload(force: bool = False, with_qoder: bool = False) -> dict:
    """跑 wb-quota 的 CLI 拿两家额度（WorkBuddy 走本地管道、MiniMax 走自己的 key）。"""
    now = time.time()
    if not force and _QUOTA_CACHE["data"] and now - _QUOTA_CACHE["at"] < QUOTA_CACHE_SECONDS:
        d = dict(_QUOTA_CACHE["data"]); d["cached"] = True
        if with_qoder:
            d["qoder"] = qoder_cached(force)
        return d
    dll = QUOTA_DIR / "WbQuota.Cli.dll"
    if not dll.exists():
        return {"error": "找不到额度 CLI：%s" % dll}
    host = shutil.which("dotnet") or r"D:\soft\dotnet\dotnet.exe"
    try:
        r = subprocess.run([host, str(dll), "--json"], capture_output=True, timeout=30,
                           creationflags=0x08000000 if os.name == "nt" else 0)
        out = (r.stdout or b"").decode("utf-8", "replace").strip()
        if not out:
            err = (r.stderr or b"").decode("utf-8", "replace").strip()
            return {"error": err[:200] or "额度 CLI 没有输出"}
        d = json.loads(out)
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)[:200]}
    _QUOTA_CACHE["data"] = d; _QUOTA_CACHE["at"] = time.time()
    d = dict(d); d["cached"] = False
    if with_qoder:
        d["qoder"] = qoder_cached(force)
    return d


def notes_stats() -> dict:
    if not port_open(WECHAT_PORT):
        return {"running": False}
    try:
        with urlopen("http://127.0.0.1:%d/api/stats" % WECHAT_PORT, timeout=4) as r:
            d = json.loads(r.read().decode("utf-8"))
        return {"running": True, "total": d.get("total"), "todo": d.get("todo"),
                "incomplete": d.get("incomplete"), "done": d.get("done"),
                "expired": d.get("expired")}
    except Exception as exc:  # noqa: BLE001
        return {"running": True, "error": str(exc)[:120]}


class Handler(BaseHTTPRequestHandler):
    server_version = "Workbench/0.4"

    def log_message(self, fmt, *args):  # 静音
        pass

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _raw(self, payload: bytes, code=200, extra=None):
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        for k, v in (extra or {}).items():
            self.send_header(k, str(v))
        self.end_headers()
        self.wfile.write(payload)

    def _loopback(self) -> bool:
        return str(self.client_address[0]) in ("127.0.0.1", "::1", "localhost")

    def _wb_route_chat(self):
        """OpenAI 兼容入口：挑腿 → 转发 → 产出校验 → 不合格就换下一条。"""
        if not self._loopback():
            return self._json({"error": {"message": "聚合代理只听本机"}}, 403)
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            obj = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return self._json({"error": {"message": "请求体不是合法 JSON"}}, 400)
        if not isinstance(obj, dict) or not isinstance(obj.get("messages"), list):
            return self._json({"error": {"message": "messages 必须是数组"}}, 400)
        if obj.get("stream"):
            return self._json({"error": {"message": "聚合代理暂不支持 stream=true"}}, 501)
        want_tools = bool(obj.get("tools"))
        tried = []
        budgets = []
        per_leg, total = leg_budget()
        t_all = time.time()
        for leg in leg_pick(str(obj.get("model") or "auto"), want_tools):
            gid = str(leg.get("group") or "-")
            spent = time.time() - t_all
            if spent >= total:
                tried.append({"id": leg.get("id"), "why": "总时限 %.0fs 已到，没再往下试" % total})
                break
            if leg_group_left(gid, legs_conf(), leg_usage()) == 0:
                tried.append({"id": leg.get("id"), "why": "今天该组额度已用满"})
                continue
            if leg_minute_full(gid):
                tried.append({"id": leg.get("id"), "why": "每分钟上限"})
                continue
            body = dict(obj)
            body["model"] = leg.get("model")
            for pk, pv in (leg.get("params") or {}).items():
                body.setdefault(pk, pv)      # 腿自带的默认参数，调用方显式给了算调用方的
            t0 = time.time()
            try:
                ok, why, data, ms, note, budget = leg_run(leg, body, per_leg, t_all + total)
            except HTTPError as exc:
                ms = int((time.time() - t0) * 1000)
                try:
                    detail = exc.read().decode("utf-8", "replace")[:180]
                except Exception:  # noqa: BLE001
                    detail = ""
                leg_record(leg.get("id"), gid, False, ms, err="HTTP %s %s" % (exc.code, detail))
                tried.append({"id": leg.get("id"), "why": "HTTP %s" % exc.code})
                continue
            except Exception as exc:  # noqa: BLE001 超时/断连/key 不存在都算这条腿没出活
                ms = int((time.time() - t0) * 1000)
                why = ("超时 %.0fs" % min(per_leg, total - spent)
                       if isinstance(exc, (TimeoutError, socket.timeout)) else str(exc)[:120] or type(exc).__name__)
                leg_record(leg.get("id"), gid, False, ms, err=why)
                tried.append({"id": leg.get("id"), "why": why})
                continue
            leg_minute_mark(gid)
            u = data.get("usage") or {} if isinstance(data, dict) else {}
            leg_record(leg.get("id"), gid, ok, ms, u.get("prompt_tokens"), u.get("completion_tokens"),
                       err=why, note=note or ("预算太小" if budget else ""), neutral=budget)
            if not ok:
                budgets.append(budget)
                tried.append({"id": leg.get("id"), "why": (why + "，" + note) if note else why})
                continue
            data["model"] = leg.get("model")
            data["wb_leg"] = leg.get("id")
            return self._raw(json.dumps(data, ensure_ascii=False).encode("utf-8"), 200,
                             {"X-Wb-Leg": leg.get("id"), "X-Wb-Ms": ms, "X-Wb-Tried": len(tried)})
        if tried and len(budgets) == len(tried) and all(budgets):
            return self._json({"error": {"message": "max_tokens 太小：这些模型光思考就把预算用完了，正文没空间。"
                                                    "要么别传 max_tokens，要么给到 512 以上",
                                         "type": "wb_budget_too_small", "tried": tried}}, 400)
        return self._json({"error": {"message": "所有腿都没出活", "type": "wb_exhausted",
                                     "tried": tried}}, 502)

    def _file(self, path: Path, ctype: str):
        try:
            body = path.read_bytes()
        except OSError:
            return self._json({"error": "not found"}, 404)
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):  # noqa: N802
        path, _, query = self.path.partition("?")
        if path == "/v1/chat/completions":
            return self._wb_route_chat()
        if path == "/api/theme":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b"{}"
                theme = (json.loads(body.decode("utf-8") or "{}").get("theme") or "").strip()
                if theme not in ("light", "dark"):
                    return self._json({"ok": False, "error": "theme 只能是 light / dark"}, 400)
                st = ui_state()
                st["theme"] = theme
                save_ui_state(st)
                return self._json({"ok": True, "theme": theme})
            except Exception as exc:  # noqa: BLE001
                return self._json({"ok": False, "error": str(exc)[:160]}, 500)
        if path == "/api/cc/perm":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b"{}"
                pid = (json.loads(body.decode("utf-8") or "{}").get("perm") or "").strip()
                if pid not in [x["id"] for x in CC_PERMS]:
                    return self._json({"ok": False, "error": "未知审批档位：%s" % pid}, 400)
                st = ui_state(); st["cc_perm"] = pid; save_ui_state(st)
                return self._json({"ok": True, "perm": pid})
            except Exception as exc:  # noqa: BLE001
                return self._json({"ok": False, "error": str(exc)[:160]}, 500)
        if path == "/api/llm/save":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b"{}"
                b = json.loads(body.decode("utf-8") or "{}")
                name = str(b.get("name") or "").strip()
                url = str(b.get("baseUrl") or "").strip()
                models = [str(m).strip() for m in (b.get("models") or []) if str(m).strip()]
                if not name or not url or not models:
                    return self._json({"ok": False, "error": "名称 / URL / 模型 都不能空"}, 400)
                d = llm_store()
                cid = str(b.get("id") or "").strip()
                if not cid:
                    cid = "c%d" % int(time.time() * 1000)
                    d["configs"].append({"id": cid})
                    d["active"] = cid
                cfg = next((c for c in d["configs"] if c.get("id") == cid), None)
                if cfg is None:
                    return self._json({"ok": False, "error": "配置不存在"}, 404)
                cfg["name"] = name
                cfg["baseUrl"] = url
                cfg["models"] = models
                if b.get("apiKey"):
                    cfg["apiKey"] = str(b["apiKey"]).strip()
                cfg.setdefault("apiKey", "")
                if cfg.get("model") not in models:
                    cfg["model"] = models[0]
                save_llm_store(d)
                return self._json({"ok": True, "id": cid, "configs": d["configs"], "active": d.get("active")})
            except Exception as exc:  # noqa: BLE001
                return self._json({"ok": False, "error": str(exc)[:160]}, 500)
        if path == "/api/llm/active":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b"{}"
                cid = str(json.loads(body.decode("utf-8") or "{}").get("id") or "").strip()
                d = llm_store()
                if not any(c.get("id") == cid for c in d["configs"]):
                    return self._json({"ok": False, "error": "配置不存在"}, 404)
                d["active"] = cid
                save_llm_store(d)
                return self._json({"ok": True, "active": cid, "model": cc_model(),
                                   "models": llm_active().get("models") or []})
            except Exception as exc:  # noqa: BLE001
                return self._json({"ok": False, "error": str(exc)[:160]}, 500)
        if path == "/api/llm/model":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b"{}"
                mid = str(json.loads(body.decode("utf-8") or "{}").get("model") or "").strip()
                d = llm_store()
                cfg = llm_active()
                if mid not in (cfg.get("models") or []):
                    return self._json({"ok": False, "error": "这套配置里没有模型：%s" % mid}, 400)
                for c in d["configs"]:
                    if c.get("id") == cfg.get("id"):
                        c["model"] = mid
                save_llm_store(d)
                return self._json({"ok": True, "model": mid})
            except Exception as exc:  # noqa: BLE001
                return self._json({"ok": False, "error": str(exc)[:160]}, 500)
        if path == "/api/llm/delete":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b"{}"
                cid = str(json.loads(body.decode("utf-8") or "{}").get("id") or "").strip()
                d = llm_store()
                d["configs"] = [c for c in d["configs"] if c.get("id") != cid]
                if not d["configs"]:
                    return self._json({"ok": False, "error": "至少要留一套配置"}, 400)
                if d.get("active") == cid:
                    d["active"] = d["configs"][0].get("id")
                save_llm_store(d)
                return self._json({"ok": True, "active": d.get("active"), "configs": d["configs"]})
            except Exception as exc:  # noqa: BLE001
                return self._json({"ok": False, "error": str(exc)[:160]}, 500)
        if path == "/api/keys/save":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b"{}"
                obj = json.loads(body.decode("utf-8") or "{}")
                name = str(obj.get("name") or "").strip()[:60]
                secret = str(obj.get("key") or "").strip()
                if not name or not secret:
                    return self._json({"ok": False, "error": "名称和 Key 都要填"}, 400)
                svc = str(obj.get("service") or "").strip()[:40] or "未分组"
                note = str(obj.get("note") or "").strip()[:200]
                kid = str(obj.get("id") or "").strip()
                with KEYS_LOCK:
                    items = keys_load()
                    cur = next((x for x in items if x.get("id") == kid), None) if kid else None
                    if cur is None:
                        n = int(time.time() * 1000)
                        while any(str(x.get("id")) == "k%d" % n for x in items):
                            n += 1      # 撞 id 会把已有那把 key 顶掉
                        cur = {"id": "k%d" % n}
                        items.insert(0, cur)
                    cur.update({"name": name, "service": svc, "key": secret,
                                "note": note, "at": int(time.time())})
                    keys_save(items)
                return self._json({"ok": True, "id": cur.get("id")})
            except Exception as exc:  # noqa: BLE001
                return self._json({"ok": False, "error": str(exc)[:200]}, 500)
        if path == "/api/keys/move":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b"{}"
                obj = json.loads(body.decode("utf-8") or "{}")
                kid = str(obj.get("id") or "")
                before = str(obj.get("before") or "")
                after = str(obj.get("after") or "")
                with KEYS_LOCK:
                    items = keys_load()
                    idx = next((i for i, x in enumerate(items) if str(x.get("id")) == kid), -1)
                    if idx < 0:
                        return self._json({"ok": False, "error": "没有这把钥匙"}, 404)
                    # 只挪被拖的这一把：整表覆盖会把别人（或旧标签页）的顺序冲掉
                    item = items.pop(idx)
                    pos = None
                    if before:
                        pos = next((i for i, x in enumerate(items)
                                    if str(x.get("id")) == before), None)
                    if pos is None and after:
                        j = next((i for i, x in enumerate(items)
                                  if str(x.get("id")) == after), None)
                        pos = None if j is None else j + 1
                    items.insert(min(idx, len(items)) if pos is None else pos, item)
                    keys_save(items)
                return self._json({"ok": True, "ids": [str(x.get("id")) for x in items]})
            except Exception as exc:  # noqa: BLE001
                return self._json({"ok": False, "error": str(exc)[:200]}, 500)
        if path == "/api/keys/delete":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b"{}"
                kid = str(json.loads(body.decode("utf-8") or "{}").get("id") or "")
                with KEYS_LOCK:
                    items = keys_load()
                    keys_save([x for x in items if x.get("id") != kid])
                return self._json({"ok": True})
            except Exception as exc:  # noqa: BLE001
                return self._json({"ok": False, "error": str(exc)[:200]}, 500)
        if path == "/api/memo/save":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b"{}"
                obj = json.loads(body.decode("utf-8") or "{}")
                return self._json({"ok": True, **memo_save(obj)})
            except Exception as exc:  # noqa: BLE001
                return self._json({"ok": False, "error": str(exc)[:200]}, 500)
        if path == "/api/memo/delete":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b"{}"
                mid = str(json.loads(body.decode("utf-8") or "{}").get("id") or "")
                return self._json({"ok": memo_delete(mid)})
            except Exception as exc:  # noqa: BLE001
                return self._json({"ok": False, "error": str(exc)[:200]}, 500)
        if path == "/api/memo/pin":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b"{}"
                obj = json.loads(body.decode("utf-8") or "{}")
                cur = memo_get(str(obj.get("id") or ""))
                if not cur:
                    return self._json({"ok": False, "error": "没有这条备忘"}, 404)
                memo_save({"id": cur["id"], "title": cur.get("title"), "tags": cur.get("tags"),
                           "body": cur.get("body"), "pinned": bool(obj.get("pinned")),
                           "source": cur.get("source")})
                return self._json({"ok": True, "pinned": bool(obj.get("pinned"))})
            except Exception as exc:  # noqa: BLE001
                return self._json({"ok": False, "error": str(exc)[:200]}, 500)
        if path == "/api/memo/scan":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b"{}"
                d = str(json.loads(body.decode("utf-8") or "{}").get("dir") or "")
                return self._json({"ok": True, "dir": d, "files": memo_scan(d)})
            except Exception as exc:  # noqa: BLE001
                return self._json({"ok": False, "error": str(exc)[:200]}, 500)
        if path == "/api/memo/import":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b"{}"
                obj = json.loads(body.decode("utf-8") or "{}")
                made = memo_import(str(obj.get("dir") or ""), obj.get("files") or [])
                return self._json({"ok": True, "made": made, "count": len(made)})
            except Exception as exc:  # noqa: BLE001
                return self._json({"ok": False, "error": str(exc)[:200]}, 500)
        if path == "/api/memo/pick":
            ps = ("Add-Type -AssemblyName System.Windows.Forms; " +
                  "$d = New-Object System.Windows.Forms.FolderBrowserDialog; " +
                  "$d.Description = '选一个放 txt / md 的目录'; " +
                  "if ($d.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) { $d.SelectedPath }")
            try:
                r = subprocess.run(["powershell", "-NoProfile", "-STA", "-Command", ps],
                                   capture_output=True, timeout=300,
                                   creationflags=0x08000000 if os.name == "nt" else 0)
                picked = (r.stdout or b"").decode("utf-8", "replace").strip()
            except Exception as exc:  # noqa: BLE001
                return self._json({"ok": False, "error": str(exc)[:160]}, 500)
            if not picked:
                return self._json({"ok": False, "error": "没选"})
            try:
                return self._json({"ok": True, "dir": picked, "files": memo_scan(picked)})
            except Exception as exc:  # noqa: BLE001
                return self._json({"ok": False, "error": str(exc)[:200]}, 500)
        if path.startswith("/api/legs/"):
            def body_of():
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n) if n else b"{}"
                return json.loads(raw.decode("utf-8") or "{}")
            try:
                obj = body_of()
            except (ValueError, UnicodeDecodeError):
                return self._json({"ok": False, "error": "请求体不是合法 JSON"}, 400)
            try:
                if path == "/api/legs/save":
                    row = legs_upsert(obj)
                    d = legs_summary()
                    warn = ""
                    if row.get("key") and not leg_secret(row["key"]):
                        warn = "钥匙库里没有「%s」这把 key，这条腿一用就会失败" % row["key"]
                    return self._json({"ok": True, "leg": row, "warn": warn, **d})
                if path == "/api/legs/toggle":
                    lid = str(obj.get("id") or "")
                    def f(conf, lid=lid):
                        for x in conf.get("legs") or []:
                            if str(x.get("id")) == lid:
                                x["on"] = bool(obj.get("on"))
                                return x
                        raise ValueError("没有这条腿")
                    return self._json({"ok": True, "leg": legs_mut(f), **legs_summary()})
                if path == "/api/legs/prio":
                    d = str(obj.get("dir") or "up")
                    if d not in ("up", "down"):
                        return self._json({"ok": False, "error": "dir 只能是 up / down"}, 400)
                    return self._json({"ok": True, "leg": legs_set_prio(str(obj.get("id") or ""), d),
                                       **legs_summary()})
                if path == "/api/legs/delete":
                    lid = str(obj.get("id") or "")
                    def f(conf, lid=lid):
                        before = len(conf.get("legs") or [])
                        conf["legs"] = [x for x in conf.get("legs") or [] if str(x.get("id")) != lid]
                        return before - len(conf["legs"])
                    return self._json({"ok": True, "deleted": legs_mut(f), **legs_summary()})
                if path == "/api/legs/budget":
                    def num(v, d):
                        try:
                            return round(float(d if v is None else v), 1)
                        except (TypeError, ValueError):
                            return float(d)
                    pl = max(0.5, min(120.0, num(obj.get("per_leg"), LEG_BUDGET["per_leg"])))
                    tt = max(1.0, min(120.0, num(obj.get("total"), LEG_BUDGET["total"])))
                    def f(conf):
                        conf["budget"] = {"per_leg": pl, "total": tt,
                                          "note": (conf.get("budget") or {}).get("note") or
                                                  "YAI 客户端 30s 超时，代理总时限必须更短"}
                        return conf["budget"]
                    got = legs_mut(f)
                    warn = "总时限 %.0fs 已经贴近或超过 YAI 的 30s，先炸的会是助手" % tt if tt >= 28 else ""
                    return self._json({"ok": True, "budget": got, "warn": warn, **legs_summary()})
                if path == "/api/legs/group":
                    gname = str(obj.get("group") or "").strip()
                    if not gname or len(gname) > 24 or re.search(r'[/\\\x00-\x1f]', gname):
                        return self._json({"ok": False, "error": "组名得是 1-24 个字符、不含斜杠"}, 400)

                    def cap(v, hi, what):
                        if v is None or str(v).strip() == "":
                            return None            # 空 = 不限，别拿 0 当默认值糊上去
                        try:
                            n = int(float(str(v).strip()))
                        except (TypeError, ValueError):
                            raise ValueError("%s 得填数字，或者留空表示不限" % what)
                        if n < 0:
                            raise ValueError("%s 不能是负数" % what)
                        if n > hi:
                            raise ValueError("%s 最多填 %d" % (what, hi))
                        return n

                    def f(conf):
                        groups = conf.setdefault("groups", {})
                        old = groups.get(gname) or {}
                        groups[gname] = {
                            "label": (str(obj.get("label") or "").strip() or gname)[:24],
                            "per_day": cap(obj.get("per_day"), 100000, "每日上限"),
                            "per_min": cap(obj.get("per_min"), 1000, "每分钟上限"),
                            "note": (str(obj.get("note") or "").strip())[:40],
                        }
                        if old.get("kind"):
                            groups[gname]["kind"] = old["kind"]
                        return groups[gname]
                    try:
                        got = legs_mut(f)
                    except ValueError as bad:
                        return self._json({"ok": False, "error": str(bad)[:120]}, 400)
                    return self._json({"ok": True, "group": got, "name": gname, **legs_summary()})
                if path == "/api/legs/probe":
                    return self._json({"ok": True, "probe": legs_probe(str(obj.get("id") or "")),
                                       **legs_summary()})
                if path == "/api/legs/meta":
                    got = legs_meta_fetch()
                    s = legs_summary()
                    bad = [x for x in (s.get("meta") or {}).get("sources", []) if not x["ok"]]
                    return self._json({"ok": not bad, "sources": got.get("sources"),
                                       "failed": got.get("failed"), "bad": bad, **s})
            except Exception as exc:  # noqa: BLE001
                return self._json({"ok": False, "error": str(exc)[:200]}, 500)
        if path == "/api/cc/cwd":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b"{}"
                p = (json.loads(body.decode("utf-8") or "{}").get("path") or "").strip()
                if not p or not Path(p).is_dir():
                    return self._json({"ok": False, "error": "目录不存在"}, 400)
                CC_CWD["path"] = p
                st = ui_state(); st["cc_cwd"] = p; save_ui_state(st)
                return self._json({"ok": True, "cwd": p})
            except Exception as exc:  # noqa: BLE001
                return self._json({"ok": False, "error": str(exc)[:160]}, 500)
        if path == "/api/cc/pick":
            ps = ("Add-Type -AssemblyName System.Windows.Forms; " +
                  "$d = New-Object System.Windows.Forms.FolderBrowserDialog; " +
                  "$d.Description = '选一个工作目录'; " +
                  "if ($d.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) { $d.SelectedPath }")
            try:
                r = subprocess.run(["powershell", "-NoProfile", "-STA", "-Command", ps],
                                   capture_output=True, timeout=300,
                                   creationflags=0x08000000 if os.name == "nt" else 0)
                picked = (r.stdout or b"").decode("utf-8", "replace").strip()
            except Exception as exc:  # noqa: BLE001
                return self._json({"ok": False, "error": str(exc)[:160]}, 500)
            if not picked:
                return self._json({"ok": False, "error": "没选"})
            CC_CWD["path"] = picked
            st = ui_state(); st["cc_cwd"] = picked; save_ui_state(st)
            return self._json({"ok": True, "cwd": picked})
        if path == "/api/cc/session/save":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b"{}"
                obj = json.loads(body.decode("utf-8") or "{}")
                cur = cc_upsert_session(obj)
                return self._json({"ok": True, "id": cur.get("id"), "at": cur.get("at")})
            except Exception as exc:  # noqa: BLE001
                return self._json({"ok": False, "error": str(exc)[:160]}, 500)
        if path == "/api/cc/session/delete":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b"{}"
                sid = str(json.loads(body.decode("utf-8") or "{}").get("id") or "")
                cc_save_sessions([x for x in cc_sessions() if x.get("id") != sid])
                return self._json({"ok": True})
            except Exception as exc:  # noqa: BLE001
                return self._json({"ok": False, "error": str(exc)[:160]}, 500)
        if path == "/api/cc/stream":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b"{}"
                body_obj = json.loads(body.decode("utf-8") or "{}")
                task = (body_obj.get("task") or "").strip()
                session = str(body_obj.get("session") or "").strip()
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()

                def emit(obj):
                    try:
                        self.wfile.write(("data: " + json.dumps(obj, ensure_ascii=False) + "\n\n").encode("utf-8"))
                        self.wfile.flush()
                    except OSError:
                        raise ConnectionAbortedError("client gone")

                try:
                    cc_stream(task, CC_CWD["path"], emit, session)
                except ConnectionAbortedError:
                    pass
                return
            except Exception as exc:  # noqa: BLE001
                return self._json({"error": str(exc)[:200]}, 500)
        if path == "/api/cc/run":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b"{}"
                obj = json.loads(body.decode("utf-8") or "{}")
                task = (obj.get("task") or "").strip()
                if not task:
                    return self._json({"error": "任务不能为空"}, 400)
                cwd = (obj.get("cwd") or "").strip() or CC_CWD["path"]
                if cwd and not Path(cwd).is_dir():
                    return self._json({"error": "目录不存在：%s" % cwd}, 400)
                resume = ""
                sess_id = str(obj.get("session") or "").strip()
                if sess_id:
                    hit = next((x for x in cc_sessions() if x.get("id") == sess_id), None)
                    if hit:
                        resume = hit.get("sid") or ""
                        cwd = hit.get("cwd") or cwd
                return self._json(cc_run(task, cwd, resume))
            except Exception as exc:  # noqa: BLE001
                return self._json({"error": str(exc)[:200]}, 500)
        if path == "/api/qoder/login":
            if QODER_WIN is None:
                return self._json({"ok": False, "error": "Qoder 窗口没起来"}, 500)
            try:
                QODER_WIN.show()
                QODER_WIN.load_url(QODER_URL)
                return self._json({"ok": True})
            except Exception as exc:  # noqa: BLE001
                return self._json({"ok": False, "error": str(exc)[:160]}, 500)
        if path == "/api/open":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b"{}"
                name = (json.loads(body.decode("utf-8") or "{}").get("name") or "").strip()
                url = OPEN_LINKS.get(name)
                if not url:
                    return self._json({"ok": False, "error": "未知入口：%s" % name}, 400)
                opened = webbrowser.open(url)
                return self._json({"ok": bool(opened), "url": url})
            except Exception as exc:  # noqa: BLE001
                return self._json({"ok": False, "error": str(exc)[:160]}, 500)
        if path == "/api/agent/stop":
            return self._json({"stopped": stop_yai()})
        if path.startswith("/api/yai/profiles/"):
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b"{}"
                obj = json.loads(body.decode("utf-8") or "{}")
            except (ValueError, UnicodeDecodeError):
                return self._json({"ok": False, "error": "请求体不是合法 JSON"}, 400)
            warn = ""
            saved = ""
            try:
                with YAI_PF_LOCK:
                    d = yai_pf_load()
                    items = d.setdefault("profiles", [])
                    if path == "/api/yai/profiles/save":
                        name = str(obj.get("name") or "").strip()[:40]
                        base = str(obj.get("base") or "").strip()
                        model = str(obj.get("model") or "").strip()[:80]
                        if not name:
                            return self._json({"ok": False, "error": "配置名不能空"}, 400)
                        if not base.startswith(("http://", "https://")):
                            return self._json({"ok": False, "error": "URL 要 http(s):// 开头"}, 400)
                        if not model:
                            return self._json({"ok": False, "error": "模型名不能空"}, 400)
                        # id 允许中文，且新建时撞名要顺延——否则两套中文名的配置会互相顶掉
                        pid = re.sub(r"[^0-9a-zA-Z一-鿿_-]+", "-", str(obj.get("id") or name).strip()).strip("-")[:32]
                        if not pid:
                            pid = "pf"
                        if not obj.get("id"):
                            have = {str(x.get("id")) for x in items}
                            n, stem = 2, pid
                            while pid in have:
                                pid = "%s%d" % (stem, n)
                                n += 1
                        row = {"id": pid, "name": name, "base": base[:200], "model": model,
                               "strong": str(obj.get("strong") or model)[:80],
                               "key_ref": str(obj.get("key_ref") or "").strip()[:60],
                               "note": str(obj.get("note") or "")[:120]}
                        if row["key_ref"] and not leg_secret(row["key_ref"]):
                            warn = "钥匙库里没有「%s」，这套配置直连时一用就会失败" % row["key_ref"]
                        for i, x in enumerate(items):
                            if str(x.get("id")) == pid:
                                items[i] = row
                                break
                        else:
                            items.append(row)
                        # 正在生效的那套被改了名字/id，跟着挪过去，别把它踢回 .env
                        if str(d.get("active") or "") and not any(str(x.get("id")) == str(d.get("active")) for x in items):
                            d["active"] = pid
                        saved = pid
                    elif path == "/api/yai/profiles/delete":
                        pid = str(obj.get("id") or "")
                        before = len(items)
                        d["profiles"] = [x for x in items if str(x.get("id")) != pid]
                        if str(d.get("active") or "") == pid:
                            d["active"] = ""
                        if len(d["profiles"]) == before:
                            return self._json({"ok": False, "error": "没有这套配置"}, 404)
                    elif path == "/api/yai/profiles/activate":
                        pid = str(obj.get("id") or "")
                        if pid:
                            pf = next((x for x in items if str(x.get("id")) == pid), None)
                            if not pf:
                                return self._json({"ok": False, "error": "没有这套配置"}, 404)
                            if str(d.get("mode") or "direct") == "direct" and not leg_secret(pf.get("key_ref")):
                                return self._json({"ok": False, "error": "这套配置的钥匙「%s」在钥匙库里找不到，"
                                                                    "先补钥匙或改走聚合" % (pf.get("key_ref") or "空")}, 400)
                        d["active"] = pid
                    elif path == "/api/yai/profiles/mode":
                        mode = str(obj.get("mode") or "")
                        if mode not in ("direct", "proxy"):
                            return self._json({"ok": False, "error": "mode 只能是 direct / proxy"}, 400)
                        if mode == "proxy" and not str(d.get("active") or ""):
                            return self._json({"ok": False, "error": "先选一套配置，才能切到走聚合"}, 400)
                        if mode == "proxy":
                            pf = next((x for x in items if str(x.get("id")) == str(d.get("active"))), None)
                            if pf and str(pf.get("base") or "").startswith("http://127.0.0.1"):
                                return self._json({"ok": False, "error": "这套配置本身就指向代理，再走聚合会自己转给自己"}, 400)
                        d["mode"] = mode
                    else:
                        return self._json({"ok": False, "error": "未知操作"}, 404)
                    yai_pf_save(d)
            except Exception as exc:  # noqa: BLE001
                return self._json({"ok": False, "error": str(exc)[:200]}, 500)
            out = yai_profiles_payload()
            out["warn"] = warn
            out["saved"] = saved
            out["needs_restart"] = True
            return self._json(out)
        if path == "/api/agent/start":
            ok = ensure_yai()
            return self._json({"running": ok, "port": YAI_PORT, "model": yai_model_name()})
        if path in ("/api/agent/vault/permanent", "/api/agent/vault/remove"):
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b"{}"
                payload = json.loads(body.decode("utf-8") or "{}")
                if not ensure_yai():
                    return self._json({"error": "YAI 未运行"}, 503)
                target = "/workbench/vault/permanent" if path.endswith("permanent") else "/workbench/vault/remove"
                return self._json(yai_request(target, payload, timeout=15))
            except Exception as exc:  # noqa: BLE001
                return self._json({"error": str(exc)[:160]}, 500)
        if path == "/api/agent/run":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b"{}"
                task = (json.loads(body.decode("utf-8") or "{}").get("task") or "").strip()
                if not task:
                    return self._json({"ok": False, "error": "任务不能为空"}, 400)
                if not ensure_yai():
                    return self._json({"ok": False,
                                       "error": "YAI 服务没起来，看 yai-serve.log"}, 503)
                d = yai_request("/v1/agent/run", {"task": task}, timeout=300)
                d["ok"] = True
                return self._json(d)
            except HTTPError as exc:
                try:
                    detail = exc.read().decode("utf-8", "replace")[:300]
                except Exception:  # noqa: BLE001
                    detail = str(exc)[:160]
                return self._json({"ok": False, "error": detail}, 200)
            except Exception as exc:  # noqa: BLE001
                return self._json({"ok": False, "error": str(exc)[:300]}, 200)
        if path == "/api/traffic/config":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b"{}"
                inb = json.loads(body.decode("utf-8") or "{}")
                mod = load_traffic_module()
                cfg = mod.load_config()
                raw_repos = inb.get("repos") or []
                if isinstance(raw_repos, str):
                    raw_repos = raw_repos.splitlines()
                repos = []
                for r in raw_repos:
                    r = r.strip().replace("https://github.com/", "").rstrip("/")
                    if "/" in r:
                        repos.append(r)
                if repos:
                    cfg["repos"] = repos
                if "token" in inb:
                    cfg["token"] = (inb.get("token") or "").strip()
                try:
                    cfg["refresh"] = max(60, int(inb.get("refresh")))
                except (TypeError, ValueError):
                    pass
                cfg["current_repo"] = 0
                mod.save_config(cfg)
                _TRAFFIC_CACHE["data"] = None
                return self._json({"ok": True, "repos": cfg["repos"], "refresh": cfg["refresh"]})
            except Exception as exc:  # noqa: BLE001
                return self._json({"ok": False, "error": str(exc)[:200]}, 500)
        if path == "/api/traffic/snapshot":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b"{}"
                repo = (json.loads(body.decode("utf-8") or "{}").get("repo") or "").strip()
                if not repo:
                    return self._json({"ok": False, "error": "missing repo"}, 400)
                mod = load_traffic_module()
                cfg = mod.load_config()
                raw = mod.fetch_repo(repo, cfg.get("token") or "")
                mod.maybe_store_snapshot(repo, raw, force=True)
                rows = mod.load_snapshots().get(repo, [])
                _TRAFFIC_CACHE["data"] = None
                return self._json({"ok": True, "count": len(rows),
                                   "last": rows[-1].get("date") if rows else None})
            except Exception as exc:  # noqa: BLE001
                return self._json({"ok": False, "error": str(exc)[:200]}, 500)
        return self._json({"error": "not found"}, 404)

    def do_GET(self):  # noqa: N802
        path, _, query = self.path.partition("?")
        force = "force=1" in query
        if path == "/v1/models":
            s = legs_summary()
            return self._json({"object": "list", "data": [
                {"id": x["id"], "object": "model", "created": 0, "owned_by": "workbench", "wb": x}
                for x in s["legs"]]})
        if path == "/api/legs":
            legs_meta_refresh_async()
            d = legs_summary()
            d["ok"] = True
            return self._json(d)
        if path in ("/", "/index.html"):
            return self._file(RES_DIR / "ui" / "index.html", "text/html; charset=utf-8")
        if path.startswith("/icons/"):
            name = path[len("/icons/"):]
            if not name or "/" in name or "\\" in name or ".." in name:
                return self._json({"error": "bad path"}, 400)
            f = RES_DIR / "ui" / "icons" / name
            if not f.exists():
                f = APP_DIR / "ui" / "icons" / name
            return self._file(f, "image/png")
        if path == "/api/traffic":
            try:
                return self._json(traffic_refresh() if force else traffic_cached())
            except Exception as exc:  # noqa: BLE001
                return self._json({"error": str(exc)[:240]}, 500)
        if path == "/api/traffic/config":
            try:
                cfg = load_traffic_module().load_config()
                return self._json({"repos": cfg.get("repos") or [],
                                   "token": cfg.get("token") or "",
                                   "refresh": cfg.get("refresh") or 300})
            except Exception as exc:  # noqa: BLE001
                return self._json({"error": str(exc)[:200]}, 500)
        if path == "/api/quota":
            return self._json(quota_payload(force=force, with_qoder="qoder=1" in query))
        if path == "/api/cc/state":
            st = ui_state()
            if not CC_CWD["path"] and st.get("cc_cwd"):
                CC_CWD["path"] = st["cc_cwd"]
            cfg = llm_active()
            return self._json({"installed": bool(claude_cmd()), "cwd": CC_CWD["path"],
                               "model": cc_model(), "models": cfg.get("models") or [],
                               "profile": cfg.get("name"), "perm": cc_perm(), "perms": CC_PERMS})
        if path == "/api/yai/update":
            return self._json(yai_update(force="force=1" in query))
        if path == "/api/cc/update":
            now = time.time()
            if "force=1" in query or not CC_UPDATE["data"] or now - CC_UPDATE["at"] > 600:
                cur, latest = cc_version(), cc_latest()
                CC_UPDATE["data"] = {"installed": cur, "latest": latest,
                                     "has_update": bool(cur and latest and _vkey(latest) > _vkey(cur))}
                CC_UPDATE["at"] = now
            return self._json(CC_UPDATE["data"])
        if path == "/api/cc/sessions":
            items = cc_sessions()
            return self._json({"sessions": [{"id": x.get("id"), "title": x.get("title") or "未命名",
                                             "cwd": x.get("cwd"), "at": x.get("at"),
                                             "has_sid": bool(x.get("sid"))} for x in items]})
        if path == "/api/cc/session":
            qs = query
            sid = ""
            for part in qs.split("&"):
                if part.startswith("id="):
                    sid = part[3:]
            hit = next((x for x in cc_sessions() if x.get("id") == sid), None)
            return self._json(hit or {"error": "没有这个会话"}, 200 if hit else 404)
        if path == "/api/cc/models":
            return self._json({"current": cc_model(), "models": CC_MODELS,
                               "perm": cc_perm(), "perms": CC_PERMS})
        if path == "/api/memos":
            try:
                return self._json({"ok": True, "items": memos_list(),
                                   "dir": str(MEMOS_DIR)})
            except Exception as exc:  # noqa: BLE001
                return self._json({"ok": False, "error": str(exc)[:200]}, 500)
        if path == "/api/memo":
            mid = ""
            for part in query.split("&"):
                if part.startswith("id="):
                    mid = part[3:]
            try:
                hit = memo_get(mid)
            except Exception as exc:  # noqa: BLE001
                return self._json({"ok": False, "error": str(exc)[:160]}, 400)
            return self._json(hit or {"ok": False, "error": "没有这条备忘"}, 200 if hit else 404)
        if path == "/api/keys":
            try:
                with KEYS_LOCK:
                    items = keys_load()
                return self._json({"ok": True, "items": items})
            except Exception as exc:  # noqa: BLE001
                return self._json({"ok": False, "error": "钥匙库解不开：%s" % str(exc)[:160]}, 500)
        if path == "/api/llm/configs":
            d = llm_store()
            return self._json({"active": d.get("active"), "configs": d.get("configs") or [],
                               "file": str(LLM_FILE)})
        if path == "/api/avatar":
            from urllib.parse import unquote
            target = ""
            for part in query.split("&"):
                if part.startswith("u="):
                    target = unquote(part[2:])
            if not target:
                return self._json({"error": "缺少 u"}, 400)
            try:
                ctype, data = avatar_bytes(target)
            except Exception as exc:  # noqa: BLE001
                return self._json({"error": str(exc)[:120]}, 404)
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "max-age=86400")
            self.end_headers()
            self.wfile.write(data)
            return
        if path == "/api/traffic/stars":
            repo = ""
            for part in query.split("&"):
                if part.startswith("repo="):
                    from urllib.parse import unquote
                    repo = unquote(part[5:])
            if not repo:
                return self._json({"error": "缺少 repo"}, 400)
            try:
                return self._json(stars_payload(repo, force=force))
            except Exception as exc:  # noqa: BLE001
                return self._json({"error": str(exc)[:200]})
        if path == "/api/theme":
            return self._json({"theme": ui_state().get("theme", "")})
        if path == "/api/notes/stats":
            return self._json(notes_stats())
        if path == "/api/notes/posts":
            try:
                with urlopen(WECHAT_URL.rstrip("/") + "/api/posts", timeout=20) as r:
                    posts = json.loads(r.read().decode("utf-8"))
                out = [{"id": p.get("id"), "title": p.get("title"),
                        "label": p.get("label") or p.get("category"),
                        "status": p.get("status"), "needs_action": bool(p.get("needs_action")),
                        "deadline": p.get("deadline"), "talker": p.get("talker_name")}
                       for p in (posts or []) if isinstance(p, dict)]
                return self._json(out)
            except Exception as exc:  # noqa: BLE001
                return self._json({"error": str(exc)[:160]})
        if path == "/api/notes/start":
            return self._json({"running": ensure_wechat(), "url": WECHAT_URL})
        if path == "/api/notes/url":
            return self._json({"url": WECHAT_URL, "running": port_open(WECHAT_PORT)})
        if path == "/api/agent/vault":
            try:
                return self._json(yai_request("/workbench/vault", timeout=10))
            except Exception as exc:  # noqa: BLE001
                return self._json({"error": str(exc)[:160]})
        if path == "/api/agent/learning":
            try:
                return self._json(yai_request("/workbench/learning", timeout=10))
            except Exception as exc:  # noqa: BLE001
                return self._json({"error": str(exc)[:160]})
        if path == "/api/agent/status":
            running = port_open(YAI_PORT)
            eff = yai_effective()
            out = {"running": running, "port": YAI_PORT, "model": eff.get("model") or yai_model_name(),
                   "effective": eff, "tools": []}
            if running:
                try:
                    out["health"] = yai_request("/health", timeout=5)
                    out["tools"] = [t.get("name") for t in yai_request("/v1/tools", timeout=5)]
                except Exception as exc:  # noqa: BLE001
                    out["error"] = str(exc)[:160]
                try:
                    live = str(yai_request("/workbench/health", timeout=3).get("llm") or "")
                    out["effective"]["pending"] = bool(live != eff.get("stamp", ""))
                except Exception:  # noqa: BLE001
                    pass
            return self._json(out)
        if path == "/api/yai/profiles":
            return self._json(yai_profiles_payload())
        if path.startswith("/ui/"):
            p = RES_DIR / path.lstrip("/")
            ctype = {".css": "text/css; charset=utf-8", ".js": "application/javascript; charset=utf-8",
                     ".png": "image/png", ".svg": "image/svg+xml"}.get(p.suffix, "application/octet-stream")
            return self._file(p, ctype)
        return self._json({"error": "not found"}, 404)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def main() -> None:
    global HTTP_PORT, QODER_WIN
    port = free_port()
    HTTP_PORT = port
    try:
        WB_URL_FILE.parent.mkdir(parents=True, exist_ok=True)
        WB_URL_FILE.write_text("http://127.0.0.1:%d" % port, encoding="utf-8")
    except OSError:
        pass
    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print("workbench: http://127.0.0.1:%d/" % port, flush=True)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    # 启动补一次上游元数据：只在缓存超过 24 小时时才真动网络，离线就沿用旧缓存
    legs_meta_refresh_async()
    win = webview.create_window("私人工作台", "http://127.0.0.1:%d/" % port,
                                width=1180, height=760, min_size=(980, 640),
                                background_color="#14110f", text_select=False)

    def _bye(_e=None):
        # 关掉窗口顺手收掉 YAI：它指着本进程的随机端口，留着就是"连不上 yet 自称就绪"的僵尸
        try:
            stop_yai()
        except Exception:  # noqa: BLE001
            pass
    win.events.closed += _bye
    # 藏着不动：登录与取数都在这层 WebView2 里，cookie 不离开浏览器
    QODER_WIN = webview.create_window("Qoder 额度", QODER_URL, hidden=True,
                                      width=1024, height=760)
    webview.start(debug=False)


if __name__ == "__main__":
    main()
