"""私人工作台原生数据服务层（钥匙 keys、备忘 memos、流量 traffic、便利贴 notes）。

定位：
- 纯同步、线程安全（内部 RLock），由桌面端 runtime IPC（asyncio.to_thread）与
  智能体内置工具（workbench_query / workbench_action）共同调用，同一份数据、同一把锁；
- 数据目录沿用原工作台目录（默认 %LOCALAPPDATA%\\YoAi\\workbench-data，环境变量
  YOAI_WORKBENCH_DATA 可覆盖，测试一律注入临时目录）；
- 钥匙沿用 Windows DPAPI 加密的 keys.bin（WBKEYS1 魔数头），备忘沿用 memos/*.md front matter
  格式，流量配置沿用 ~/.github_traffic_monitor.json 与快照 ~/.github_traffic_snapshots.json；
- 无 HTTP 子进程、无随机端口、无 iframe、无免费池/老助手/Claude Code 死代码。
"""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

from yoai.model_config import ModelConfig, mask_key
from yoai.workbench_traffic import WorkbenchTraffic, is_valid_repo, normalize_repo

KEYS_MAGIC = b"WBKEYS1\n"
MEMO_ID_RE = re.compile(r"^m\d{6,}$")
MEMO_EXT = (".txt", ".md", ".markdown")
MEMO_HEAD_ORDER = ("id", "title", "tags", "pinned", "created", "updated", "source")
_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

_STORE_LOCK = threading.Lock()
_STORES: dict[str, "WorkbenchStore"] = {}


def default_workbench_dir() -> Path:
    env = os.environ.get("YOAI_WORKBENCH_DATA", "").strip()
    if env:
        return Path(env).expanduser()
    local = os.environ.get("LOCALAPPDATA", "").strip()
    if local:
        return Path(local) / "YoAi" / "workbench-data"
    return Path.home() / ".local" / "share" / "YoAi" / "workbench-data"


def default_app_data_dir() -> Path:
    env = os.environ.get("YOAI_DATA_DIR", "").strip()
    if env:
        return Path(env).expanduser()
    roaming = os.environ.get("APPDATA", "").strip()
    if roaming:
        return Path(roaming) / "com.yoai.desktop" / "data"
    return Path.home() / ".config" / "yoai" / "data"


def default_notes_flag() -> Path:
    env = os.environ.get("YOAI_NOTES_FLAG", "").strip()
    if env:
        return Path(env)
    local = os.environ.get("LOCALAPPDATA", "").strip() or str(Path.home())
    return Path(local) / "com.yoai.desktop" / "notes.enabled"


def default_notes_dir() -> Path:
    env = os.environ.get("YOAI_NOTES_DIR", "").strip()
    if env:
        return Path(env)
    return Path(r"D:\Codex-Projects\wechat-notice")


# ---- Windows DPAPI --------------------------------------------------------

def _dpapi(data: bytes, protect: bool) -> bytes:
    if os.name != "nt":
        raise OSError("钥匙库使用 Windows DPAPI 加密，仅支持 Windows 当前用户账户")
    import ctypes
    from ctypes import wintypes

    class B(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    src = ctypes.create_string_buffer(data, len(data))
    inb = B(len(data), ctypes.cast(src, ctypes.POINTER(ctypes.c_char)))
    outb = B()
    fn = ctypes.windll.crypt32.CryptProtectData if protect else ctypes.windll.crypt32.CryptUnprotectData
    fn.argtypes = [ctypes.POINTER(B), wintypes.LPCWSTR, ctypes.POINTER(B),
                   ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(B)]
    fn.restype = wintypes.BOOL
    if not fn(ctypes.byref(inb), None, None, None, None, 1, ctypes.byref(outb)):
        raise OSError("Windows DPAPI 加密/解密失败（钥匙只能由创建它的当前 Windows 账户解开）")
    try:
        return ctypes.string_at(outb.pbData, outb.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.cast(outb.pbData, ctypes.c_void_p))


def _memo_parse(raw: str) -> tuple[dict[str, str], str]:
    lines = raw.split("\n")
    if not lines or lines[0].strip() != "---":
        return {}, raw
    meta: dict[str, str] = {}
    close_idx = -1
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            close_idx = i
            break
        k, sep, v = lines[i].partition(":")
        if sep:
            meta[k.strip()] = v.strip()
    if close_idx < 0:
        return {}, raw
    body = "\n".join(lines[close_idx + 1:])
    return meta, body.lstrip("\n")


def _memo_dump(meta: dict[str, Any], body: str) -> str:
    head = ["---"]
    for k in MEMO_HEAD_ORDER:
        v = meta.get(k)
        if v is None or v == "":
            continue
        head.append(f"{k}: {v}")
    head.append("---")
    return "\n".join(head) + "\n" + body.rstrip("\n") + "\n"


def _memo_excerpt(body: str, n: int = 96) -> str:
    for line in (body or "").split("\n"):
        s = line.strip().lstrip("#>*+- ").replace("|", " ").strip()
        if s:
            return (s[:n] + "…") if len(s) > n else s
    return ""


class WorkbenchStore:
    """4 模块统一门面。变更回调 signature: cb(scope: str)，在工作线程中触发。"""

    def __init__(
        self,
        data_dir: str | Path | None = None,
        app_data_dir: str | Path | None = None,
        notes_flag: str | Path | None = None,
        notes_dir: str | Path | None = None,
        traffic_config_path: str | Path | None = None,
        traffic_snapshot_path: str | Path | None = None,
    ) -> None:
        self.data_dir = Path(data_dir).expanduser() if data_dir else default_workbench_dir()
        self.app_data_dir = Path(app_data_dir).expanduser() if app_data_dir else default_app_data_dir()
        self.notes_flag_path = Path(notes_flag) if notes_flag else default_notes_flag()
        self.notes_dir = Path(notes_dir) if notes_dir else default_notes_dir()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._keys_lock = threading.RLock()
        self._memos_lock = threading.RLock()
        self._notes_cache_lock = threading.Lock()
        self._notes_board_cache: tuple[float, dict] | None = None
        self._notes_busy = False
        self._listeners: list[Callable[[str], None]] = []
        self._listeners_lock = threading.Lock()
        self._on_model_config: Callable[[], None] | None = None
        self.traffic = WorkbenchTraffic(
            self.data_dir,
            config_path=Path(traffic_config_path) if traffic_config_path else None,
            snapshot_path=Path(traffic_snapshot_path) if traffic_snapshot_path else None,
            on_change=self._notify,
        )

    # ---- 变更通知 -------------------------------------------------------

    def add_listener(self, cb: Callable[[str], None]) -> None:
        with self._listeners_lock:
            if cb not in self._listeners:
                self._listeners.append(cb)

    def remove_listener(self, cb: Callable[[str], None]) -> None:
        with self._listeners_lock:
            if cb in self._listeners:
                self._listeners.remove(cb)

    def set_model_config_hook(self, cb: Callable[[], None] | None) -> None:
        self._on_model_config = cb

    def _notify(self, scope: str) -> None:
        with self._listeners_lock:
            listeners = list(self._listeners)
        for cb in listeners:
            try:
                cb(scope)
            except Exception:  # noqa: BLE001
                pass

    # ======================= 钥匙 keys ====================================

    def _keys_file(self) -> Path:
        return self.data_dir / "keys.bin"

    def _keys_read_unlocked(self) -> list[dict[str, Any]]:
        p = self._keys_file()
        if not p.exists():
            return []
        raw = p.read_bytes()
        if not raw.startswith(KEYS_MAGIC):
            raise ValueError("钥匙文件格式不认识")
        d = json.loads(_dpapi(raw[len(KEYS_MAGIC):], False).decode("utf-8"))
        items = d.get("items") if isinstance(d, dict) else None
        return [x for x in items if isinstance(x, dict)] if isinstance(items, list) else []

    def _keys_write_unlocked(self, items: list[dict[str, Any]]) -> None:
        payload = json.dumps({"v": 1, "items": items}, ensure_ascii=False).encode("utf-8")
        blob = KEYS_MAGIC + _dpapi(payload, True)
        p = self._keys_file()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_bytes(blob)
        os.replace(tmp, p)

    def keys_list(self, reveal: bool = True) -> list[dict[str, Any]]:
        """前端面板用 reveal=True 拿真 key（界面本地显示/复制）；智能体工具传 reveal=False。"""
        with self._keys_lock:
            items = self._keys_read_unlocked()
        out = []
        for it in items:
            k = str(it.get("key") or "")
            out.append({
                "id": str(it.get("id") or ""),
                "name": str(it.get("name") or ""),
                "service": str(it.get("service") or "未分组") or "未分组",
                "note": str(it.get("note") or ""),
                "at": int(it.get("at") or 0),
                "key": k if reveal else "",
                "masked_key": mask_key(k),
            })
        return out

    def key_save(self, name: str = "", key: str | None = None, service: str = "",
                 note: str | None = None, key_id: str = "") -> dict[str, Any]:
        name = str(name or "").strip()[:60]
        service = str(service or "未分组").strip()[:40] or "未分组"
        with self._keys_lock:
            items = self._keys_read_unlocked()
            target: dict[str, Any] | None = None
            if key_id:
                target = next((x for x in items if str(x.get("id")) == key_id), None)
                if target is None:
                    raise ValueError(f"找不到钥匙：{key_id}")
            else:
                # 同名同分组视为更新，避免重复条目（或允许显式 key_id 新建同名）
                for x in items:
                    if str(x.get("name")) == name and str(x.get("service") or "未分组") == service and name:
                        target = x
                        key_id = str(x["id"])
                        break
            if target is not None:
                if name:
                    target["name"] = name
                if key is not None and str(key).strip():
                    target["key"] = str(key).strip()
                target["service"] = service if service else str(target.get("service") or "未分组")
                if note is not None:
                    target["note"] = str(note).strip()[:200]
                target["at"] = int(time.time())
            else:
                if not name:
                    raise ValueError("钥匙名称不能为空")
                k = str(key or "").strip()
                if not k:
                    raise ValueError("钥匙明文不能为空")
                n = int(time.time() * 1000)
                existing = {str(x.get("id")) for x in items}
                kid = f"k{n}"
                while kid in existing:
                    n += 1
                    kid = f"k{n}"
                target = {
                    "id": kid, "name": name, "key": k, "service": service,
                    "note": str(note or "").strip()[:200], "at": int(time.time()),
                }
                items.append(target)
            self._keys_write_unlocked(items)
            saved_id = str(target["id"])
        self._notify("keys")
        return {"id": saved_id, "name": target["name"], "service": target["service"],
                "note": target.get("note", ""), "masked_key": mask_key(str(target.get("key") or ""))}

    def key_move(self, key_id: str, before: str = "", after: str = "") -> list[dict[str, Any]]:
        with self._keys_lock:
            items = self._keys_read_unlocked()
            idx = next((i for i, x in enumerate(items) if str(x.get("id")) == key_id), -1)
            if idx < 0:
                raise ValueError(f"找不到钥匙：{key_id}")
            item = items.pop(idx)
            insert_at = len(items)
            if before:
                for i, x in enumerate(items):
                    if str(x.get("id")) == before:
                        insert_at = i
                        break
            elif after:
                for i, x in enumerate(items):
                    if str(x.get("id")) == after:
                        insert_at = i + 1
                        break
            items.insert(insert_at, item)
            self._keys_write_unlocked(items)
        self._notify("keys")
        return self.keys_list(reveal=True)

    def key_delete(self, key_id: str) -> dict[str, Any]:
        with self._keys_lock:
            items = self._keys_read_unlocked()
            target = next((x for x in items if str(x.get("id")) == key_id), None)
            if target is None:
                raise ValueError(f"找不到钥匙：{key_id}")
            items = [x for x in items if str(x.get("id")) != key_id]
            self._keys_write_unlocked(items)
        self._notify("keys")
        return {"id": key_id, "name": str(target.get("name") or ""), "deleted": True}

    def resolve_key(self, query: str, key_id: str = "") -> dict[str, Any]:
        items = self._keys_read_unlocked()
        if key_id:
            hit = next((x for x in items if str(x.get("id")) == key_id), None)
            if hit is None:
                raise ValueError(f"找不到 id={key_id} 的钥匙")
            return hit
        q = str(query or "").strip()
        if not q:
            raise ValueError("请提供钥匙名称或 id")
        exact_id = [x for x in items if str(x.get("id")) == q]
        if exact_id:
            return exact_id[0]
        ql = q.lower()
        exact = [x for x in items if str(x.get("name", "")).lower() == ql]
        if len(exact) == 1:
            return exact[0]
        fuzzy = [x for x in items if ql in str(x.get("name", "")).lower()
                 or ql in str(x.get("service", "")).lower()
                 or ql in str(x.get("note", "")).lower()]
        cand = exact or fuzzy
        if len(cand) == 1:
            return cand[0]
        if not cand:
            raise ValueError(f"钥匙库中没有找到与「{q}」匹配的钥匙")
        names = [f"{x.get('name')}（{x.get('service') or '未分组'}，id={x.get('id')}）" for x in cand[:8]]
        raise ValueError(f"「{q}」匹配到多把钥匙，请指明具体名称或 id：{'；'.join(names)}")

    def key_apply_to_model(self, query: str = "", key_id: str = "", provider_id: str = "",
                           base_url: str = "", model: str = "", name: str = "",
                           activate: bool = True) -> dict[str, Any]:
        hit = self.resolve_key(query, key_id)
        raw_key = str(hit.get("key") or "")
        if not raw_key:
            raise ValueError("该钥匙内容为空")
        patch: dict[str, Any] = {"api_key": raw_key}
        if base_url.strip():
            patch["base_url"] = base_url.strip()
        if model.strip():
            patch["model"] = model.strip()
        if name.strip():
            patch["name"] = name.strip()
        mc = ModelConfig(self.app_data_dir)
        data = mc.save_provider(patch, provider_id=provider_id, activate=activate)
        active_id = str(data.get("active_id") or "")
        provs = data.get("providers") or []
        chosen = next((p for p in provs if p.get("id") == (provider_id or active_id)), None)
        if chosen is None and provs:
            chosen = provs[0]
        hook = self._on_model_config
        if hook is not None:
            try:
                hook()
            except Exception:  # noqa: BLE001
                pass
        return {
            "ok": True,
            "key_name": hit.get("name"),
            "provider_id": (chosen or {}).get("id") or active_id,
            "provider_name": (chosen or {}).get("name") or "",
            "model": (chosen or {}).get("model") or model,
            "base_url": (chosen or {}).get("base_url") or base_url,
            "activate": activate,
        }

    def key_run_with(self, query: str, command: str, cwd: str = "", timeout: int = 45,
                     key_id: str = "") -> dict[str, Any]:
        """把钥匙注入子进程环境变量 WB_KEY（同时支持命令里写 {{key}} 占位），输出自动脱敏。"""
        hit = self.resolve_key(query, key_id)
        secret = str(hit.get("key") or "")
        cmd = str(command or "").strip()
        if not secret or not cmd:
            raise ValueError("钥匙与命令都不能为空")
        if len(cmd) > 4000:
            raise ValueError("命令过长（上限 4000 字符）")
        env = dict(os.environ)
        env["WB_KEY"] = secret
        env["YOAI_WB_KEY"] = secret
        run_cmd = cmd.replace("{{key}}", secret)
        timeout = max(1, min(120, int(timeout or 45)))
        work_dir = Path(cwd).expanduser() if cwd.strip() else Path.cwd()
        try:
            p = subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", run_cmd],
                cwd=str(work_dir), env=env, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=timeout,
                creationflags=_CREATE_NO_WINDOW,
            )
            out = (p.stdout or "")[-4000:]
            err = (p.stderr or "")[-2000:]
            code = p.returncode
        except subprocess.TimeoutExpired as e:
            out = (e.stdout or b"").decode("utf-8", "replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
            err = (e.stderr or b"").decode("utf-8", "replace") if isinstance(e.stderr, bytes) else (e.stderr or "")
            out = out[-4000:] + f"\n[已超时 {timeout}s 终止]"
            err = err[-2000:]
            code = -1
        for marker in {secret, secret.strip()}:
            if marker:
                out = out.replace(marker, "***")
                err = err.replace(marker, "***")
        return {
            "key_name": hit.get("name"),
            "exit_code": code,
            "stdout": out[-2500:],
            "stderr": err[-1200:],
        }

    # ======================= 备忘 memos ===================================

    def _memos_dir(self) -> Path:
        return self.data_dir / "memos"

    def _memo_path(self, mid: str) -> Path:
        if not MEMO_ID_RE.match(str(mid or "")):
            raise ValueError("备忘录编号不合法")
        return self._memos_dir() / (str(mid) + ".md")

    @staticmethod
    def _memo_row(meta: dict, body: str, mid: str) -> dict[str, Any]:
        pinned = str(meta.get("pinned") or "").lower() in ("1", "true", "yes")
        try:
            updated = int(meta.get("updated") or 0)
        except (TypeError, ValueError):
            updated = 0
        try:
            created = int(meta.get("created") or 0)
        except (TypeError, ValueError):
            created = 0
        return {
            "id": mid,
            "title": meta.get("title") or mid,
            "tags": meta.get("tags") or "",
            "pinned": pinned,
            "created": created,
            "updated": updated,
            "source": meta.get("source") or "",
            "chars": len(body),
            "body": body,
            "excerpt": _memo_excerpt(body),
        }

    def memos_list(self) -> list[dict[str, Any]]:
        d = self._memos_dir()
        out: list[dict[str, Any]] = []
        if d.exists():
            for f in sorted(d.glob("m*.md")):
                if not MEMO_ID_RE.match(f.stem):
                    continue
                try:
                    raw = f.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError):
                    continue
                meta, body = _memo_parse(raw)
                out.append(self._memo_row(meta, body, f.stem))
        out.sort(key=lambda x: (not x["pinned"], -(x["updated"] or x["created"])))
        return out

    def memo_get(self, mid: str) -> dict[str, Any] | None:
        try:
            p = self._memo_path(mid)
        except ValueError:
            return None
        with self._memos_lock:
            if not p.exists():
                return None
            try:
                raw = p.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                return None
        meta, body = _memo_parse(raw)
        return self._memo_row(meta, body, p.stem)

    def memo_save(self, title: str | None = None, body: str | None = None,
                  tags: str | None = None, pinned: bool | None = None,
                  memo_id: str = "", source: str | None = None) -> dict[str, Any]:
        with self._memos_lock:
            d = self._memos_dir()
            d.mkdir(parents=True, exist_ok=True)
            now = int(time.time())
            mid = str(memo_id or "").strip()
            if mid:
                p = self._memo_path(mid)
                if p.exists():
                    raw = p.read_text(encoding="utf-8")
                    meta, old_body = _memo_parse(raw)
                else:
                    meta, old_body = {}, ""
            else:
                n = int(time.time() * 1000)
                while (d / f"m{n}.md").exists():
                    n += 1
                mid = f"m{n}"
                p = self._memo_path(mid)
                meta, old_body = {}, ""

            new_body = str(old_body if body is None else body)
            raw_title = str(title).strip()[:80] if title is not None else ""
            if not raw_title:
                raw_title = str(meta.get("title") or "")[:80] or _memo_excerpt(new_body, 24) or "未命名备忘"
            new_tags = (str(tags).strip()[:40] if tags is not None else str(meta.get("tags") or "")[:40])
            try:
                created = int(meta.get("created") or 0) or now
            except (TypeError, ValueError):
                created = now
            new_meta: dict[str, Any] = {
                "id": mid, "title": raw_title, "tags": new_tags,
                "created": created, "updated": now,
            }
            if pinned is not None:
                new_meta["pinned"] = "true" if pinned else "false"
            elif meta.get("pinned") is not None:
                new_meta["pinned"] = "true" if str(meta.get("pinned")).lower() in ("1", "true", "yes") else "false"
            src = source if source is not None else meta.get("source")
            if src:
                new_meta["source"] = str(src)[:200]
            tmp = p.with_suffix(".tmp")
            tmp.write_text(_memo_dump(new_meta, new_body), encoding="utf-8")
            os.replace(tmp, p)
        self._notify("memos")
        return {"id": mid, "title": raw_title, "tags": new_tags, "pinned": new_meta.get("pinned") == "true",
                "created": created, "updated": now, "chars": len(new_body)}

    def memo_delete(self, mid: str) -> dict[str, Any]:
        p = self._memo_path(mid)
        existed = False
        with self._memos_lock:
            if p.exists():
                p.unlink()
                existed = True
        if not existed:
            raise ValueError(f"找不到备忘：{mid}")
        self._notify("memos")
        return {"id": mid, "deleted": True}

    def memo_scan(self, dirpath: str) -> list[dict[str, Any]]:
        d = Path(str(dirpath or "").strip().strip('"')).expanduser()
        if not d.is_dir():
            raise ValueError(f"目录不存在：{dirpath}")
        out: list[dict[str, Any]] = []
        for f in sorted(d.glob("*")):
            try:
                if f.is_file() and f.suffix.lower() in MEMO_EXT:
                    out.append({"name": f.name, "size": f.stat().st_size})
            except OSError:
                continue
        return out[:400]

    def memo_import(self, dirpath: str, names: list[str]) -> list[dict[str, Any]]:
        d = Path(str(dirpath or "").strip().strip('"')).expanduser()
        if not d.is_dir():
            raise ValueError(f"目录不存在：{dirpath}")
        made: list[dict[str, Any]] = []
        for n in names or []:
            n = str(n)
            if n != Path(n).name:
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
            made.append(self.memo_save(title=title, tags="导入", body=text, source=str(f)))
        return made

    def pick_directory(self) -> str:
        """仅由用户在界面上点击「选择文件夹」按钮触发，弹系统目录选择框。"""
        if os.name != "nt":
            raise ValueError("当前系统不支持系统目录选择框，请手动输入目录路径")
        ps = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "$d = New-Object System.Windows.Forms.FolderBrowserDialog; "
            "$d.Description = '选择要导入的 txt/md 文件夹'; "
            "if ($d.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) { Write-Output $d.SelectedPath }"
        )
        p = subprocess.run(
            ["powershell.exe", "-NoProfile", "-STA", "-Command", ps],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
        )
        return (p.stdout or "").strip()

    # ======================= 流量 traffic =================================

    def traffic_overview(self, force: bool = False, platform: str = "github") -> dict[str, Any]:
        if str(platform).lower() == "gitee":
            data = self.traffic.cached(force=force, platform="gitee")
            out = dict(data)
            out["has_token"] = bool(data.get("has_token"))
            out["config_repos"] = [x.get("name") for x in (data.get("repos") or []) if x.get("name")]
            out["platform"] = "gitee"
            return out
        data = self.traffic.cached(force=force)
        cfg = self.traffic.load_config()
        # 给前端附上 current_repo 下标、是否已配 token（不含明文 token）
        out = dict(data)
        out["has_token"] = bool(cfg.get("token"))
        out["config_repos"] = list(cfg.get("repos") or [])
        return out

    def traffic_summary_for_agent(self, repo: str = "", platform: str = "github") -> dict[str, Any]:
        if str(platform).lower() == "gitee":
            return self._traffic_gitee_summary_for_agent(repo=repo)
        data = self.traffic.cached(force=False)
        items = list(data.get("repos") or [])
        r = normalize_repo(repo) if repo.strip() else ""
        if r:
            items = [x for x in items if str(x.get("name")) == r]
            if not items:
                raise ValueError(f"监控列表里没有仓库 {r}，当前监控：{', '.join(str(x.get('name')) for x in (data.get('repos') or []))}")
        slim = []
        for it in items:
            slim.append({
                "name": it.get("name"),
                "stars": it.get("stars"),
                "forks": it.get("forks"),
                "views_14d": (it.get("views") or {}).get("total") if it.get("views") else None,
                "visitors_14d": (it.get("views") or {}).get("uniques") if it.get("views") else None,
                "clones_14d": (it.get("clones") or {}).get("total") if it.get("clones") else None,
                "cloners_14d": (it.get("clones") or {}).get("uniques") if it.get("clones") else None,
                "downloads_total": it.get("downloads"),
                "release_count": it.get("release_count"),
                "longterm": it.get("longterm"),
                "referrers": it.get("referrers") or [],
                "paths": (it.get("paths") or [])[:5],
                "releases": (it.get("releases") or [])[:5],
                "daily_recent": (it.get("views") or {}).get("daily", [])[-7:] if it.get("views") else [],
                "snapshots_count": (it.get("snapshots") or {}).get("count"),
                "snapshots_last": (it.get("snapshots") or {}).get("last"),
                "status": it.get("status"),
                "error": it.get("error") or "",
            })
        return {
            "updated_at": data.get("at"),
            "from_cache": bool(data.get("cached")),
            "has_token": bool(self.traffic.load_config().get("token")),
            "repos": slim,
        }

    def _traffic_gitee_summary_for_agent(self, repo: str = "") -> dict[str, Any]:
        data = self.traffic.cached(force=False, platform="gitee")
        items = list(data.get("repos") or [])
        r = normalize_repo(repo) if repo.strip() else ""
        if r:
            items = [x for x in items if str(x.get("name")).lower() == r.lower()]
            if not items:
                raise ValueError(f"Gitee 监控列表里没有仓库 {r}，当前监控：{', '.join(str(x.get('name')) for x in (data.get('repos') or []))}")
        slim = []
        for it in items:
            slim.append({
                "platform": "gitee",
                "name": it.get("name"),
                "stars": it.get("stars"),
                "watchers": it.get("watchers"),
                "forks": it.get("forks"),
                "visits_ip_30d": (it.get("ip") or {}).get("total") if it.get("ip") else None,
                "visits_ip_today": (it.get("ip") or {}).get("today") if it.get("ip") else None,
                "pull_30d": (it.get("pull") or {}).get("total") if it.get("pull") else None,
                "push_30d": (it.get("push") or {}).get("total") if it.get("push") else None,
                "zip_download_30d": (it.get("zip") or {}).get("total") if it.get("zip") else None,
                "release_downloads_total": it.get("downloads"),
                "release_count": it.get("release_count"),
                "longterm_stitched": it.get("longterm"),
                "daily_ip_recent": (it.get("ip") or {}).get("daily", [])[-7:] if it.get("ip") else [],
                "snapshots_count": (it.get("snapshots") or {}).get("count"),
                "status": it.get("status"),
                "error": it.get("error") or "",
            })
        return {
            "platform": "gitee",
            "updated_at": data.get("at"),
            "from_cache": bool(data.get("cached")),
            "has_token": bool(data.get("has_token")),
            "note": "Gitee 官方口径：访问量(IP)、拉取(PULL)、推送(PUSH)、ZIP下载；API 覆盖最近 30 天（高防 IP 统计可能略有误差）",
            "repos": slim,
        }

    # ======================= 便利贴 notes =================================

    def notes_enabled(self) -> bool:
        try:
            return self.notes_flag_path.exists() and (
                self.notes_flag_path.read_text(encoding="utf-8", errors="ignore").strip().lower() == "on"
                or True
            )
        except OSError:
            return False

    def set_notes_enabled(self, enabled: bool) -> bool:
        try:
            if enabled:
                self.notes_flag_path.parent.mkdir(parents=True, exist_ok=True)
                self.notes_flag_path.write_text("on", encoding="utf-8")
            else:
                if self.notes_flag_path.exists():
                    self.notes_flag_path.unlink()
            with self._notes_cache_lock:
                self._notes_board_cache = None
            self._notify("notes")
            return True
        except OSError:
            return False

    def _run_notes_helper(self, action: str, args: dict[str, Any] | None = None,
                          timeout: int = 30, use_cache: bool = False) -> dict[str, Any]:
        if not self.notes_enabled():
            raise ValueError("微信便利贴未开启（请在设置页打开「微信便利贴」开关）")
        if not self.notes_dir.is_dir():
            raise ValueError(f"便利贴数据目录不存在：{self.notes_dir}")

        now = time.time()
        if action == "board" and use_cache:
            with self._notes_cache_lock:
                hit = self._notes_board_cache
                if hit and now - hit[0] < 4.0:
                    return {"ok": True, "data": hit[1]}

        helper = Path(__file__).resolve().with_name("workbench_notes_helper.py")
        # 优先用当前 Python 解释器的同级 python.exe（服务进程可能跑在 pythonw.exe 上）
        py_exe = sys.executable
        sibling_py = Path(sys.executable).with_name("python.exe")
        if Path(sys.executable).name.lower() == "pythonw.exe" and sibling_py.exists():
            py_exe = str(sibling_py)

        payload = json.dumps({"action": action, "wn_dir": str(self.notes_dir), "args": args or {}}, ensure_ascii=False)
        try:
            p = subprocess.run(
                [py_exe, str(helper)],
                input=payload.encode("utf-8"), capture_output=True, timeout=timeout,
                creationflags=_CREATE_NO_WINDOW,
            )
        except subprocess.TimeoutExpired:
            raise TimeoutError(f"便利贴操作超时（{timeout}s）")

        raw_out = (p.stdout or b"").decode("utf-8", "replace").strip()
        data: dict[str, Any] | None = None
        if raw_out.startswith("{") and raw_out.endswith("}"):
            try:
                obj = json.loads(raw_out)
                if isinstance(obj, dict):
                    data = obj
            except ValueError:
                data = None
        if data is None:
            # 回退按真正的 \n 分行（禁用 str.splitlines，避免 \u2028/\x85 切断 JSON 字符串）
            for line in reversed(raw_out.split("\n")):
                line = line.strip()
                if line.startswith("{") and line.endswith("}"):
                    try:
                        obj = json.loads(line)
                        if isinstance(obj, dict):
                            data = obj
                            break
                    except ValueError:
                        continue
        if data is None:
            err_tail = (p.stderr or b"").decode("utf-8", "replace").strip()[-300:]
            raise RuntimeError(f"便利贴子进程异常退出（code={p.returncode}）{('：' + err_tail) if err_tail else ''}")
        if action == "board" and data.get("ok"):
            with self._notes_cache_lock:
                self._notes_board_cache = (time.time(), data["data"])
        return data

    def notes_board(self, force: bool = False) -> dict[str, Any]:
        res = self._run_notes_helper("board", {"include_dismissed": True}, timeout=30, use_cache=not force)
        if not res.get("ok"):
            raise ValueError(str(res.get("error") or "读取便利贴失败"))
        board = dict(res["data"] or {})
        board["enabled"] = True
        return board

    def notes_action(self, action: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
        timeout = 200 if action == "sync" else 45
        res = self._run_notes_helper(action, args or {}, timeout=timeout)
        if action in ("status", "note_add", "note_resolve", "note_delete", "sync") and res.get("board"):
            with self._notes_cache_lock:
                self._notes_board_cache = (time.time(), res["board"])
            self._notify("notes")
        return res

    def notes_summary_for_agent(self, query: str = "", status: str = "", limit: int = 30,
                                include_notes: bool = True) -> dict[str, Any]:
        board = self.notes_board(force=False)
        posts = list(board.get("posts") or [])
        q = str(query or "").strip().lower()
        st = str(status or "").strip().lower()
        out: list[dict[str, Any]] = []
        for p in posts:
            p_status = "dismissed" if p.get("dismissed") else str(p.get("status") or "pending")
            if st == "todo":
                if not (p.get("needs_action") and p_status == "pending" and not p.get("expired")):
                    continue
            elif st and st != "all" and p_status != st:
                continue
            if q:
                hay = " ".join([
                    str(p.get("title") or ""), str(p.get("summary") or ""),
                    str(p.get("action_hint") or ""), str(p.get("label") or ""),
                    str(p.get("talker_name") or ""),
                    " ".join(str(m.get("text") or "") for m in (p.get("messages") or [])),
                ]).lower()
                if q not in hay:
                    continue
            dl = p.get("deadline")
            dl_str = ""
            if dl:
                from datetime import datetime
                dl_str = datetime.fromtimestamp(dl).strftime("%Y-%m-%d %H:%M")
            item = {
                "id": p.get("id"),
                "title": str(p.get("title") or "")[:90],
                "category": p.get("label") or p.get("category"),
                "room": p.get("talker_name") or "",
                "status": p_status,
                "deadline": dl_str,
                "deadline_is_action": bool(p.get("deadline_is_action", True)),
                "expired": bool(p.get("expired")),
                "issues": (p.get("issues") or [])[:4],
                "action_hint": str(p.get("action_hint") or "")[:120],
            }
            if include_notes:
                item["summary"] = str(p.get("summary") or "")[:150]
            out.append(item)
            if len(out) >= max(1, min(100, int(limit or 30))):
                break
        notes_by_post: dict[str, list[dict]] = {}
        if include_notes:
            for n in board.get("notes") or []:
                if n.get("resolved"):
                    continue
                notes_by_post.setdefault(str(n.get("post_id")), []).append({
                    "id": n.get("id"), "text": str(n.get("text") or "")[:120], "kind": n.get("kind"),
                })
        for it in out:
            ns = notes_by_post.get(str(it["id"]), [])
            if ns:
                it["user_notes"] = ns[:5]
        return {"stats": board.get("stats"), "count_returned": len(out), "posts": out}

    def note_detail_for_agent(self, post_id: str) -> dict[str, Any]:
        board = self.notes_board(force=False)
        p = next((x for x in (board.get("posts") or []) if str(x.get("id")) == post_id), None)
        if p is None:
            # 模糊匹配标题
            ql = str(post_id or "").lower()
            cand = [x for x in (board.get("posts") or []) if ql and ql in str(x.get("title") or "").lower()]
            if len(cand) == 1:
                p = cand[0]
            else:
                raise ValueError(f"找不到便利贴 {post_id}" + (f"，相似的有：{', '.join(str(x.get('title'))[:30] for x in cand[:5])}" if cand else ""))
        notes = [
            {"id": n.get("id"), "text": n.get("text"), "kind": n.get("kind"), "resolved": bool(n.get("resolved"))}
            for n in (board.get("notes") or []) if str(n.get("post_id")) == str(p.get("id"))
        ]
        from datetime import datetime
        msgs = []
        for m in (p.get("messages") or []):
            t = m.get("time")
            msgs.append({
                "id": m.get("id"),
                "sender": m.get("sender"),
                "time": datetime.fromtimestamp(t).strftime("%m-%d %H:%M") if t else "",
                "status": m.get("status"),
                "text": str(m.get("text") or "")[:600],
            })
        return {
            "id": p.get("id"), "title": p.get("title"), "summary": p.get("summary"),
            "category": p.get("label") or p.get("category"), "room": p.get("talker_name"),
            "status": "dismissed" if p.get("dismissed") else p.get("status"),
            "deadline": datetime.fromtimestamp(p["deadline"]).strftime("%Y-%m-%d %H:%M") if p.get("deadline") else "",
            "deadline_is_action": bool(p.get("deadline_is_action", True)),
            "issues": p.get("issues") or [], "links": p.get("links") or [],
            "action_hint": p.get("action_hint") or "", "messages": msgs, "user_notes": notes,
        }

    # ---- 头像转 data URL（前端 Star 墙头像懒加载，避免浏览器直连失败） ----

    def traffic_avatar_data_url(self, url: str) -> str:
        ctype, data = self.traffic.avatar_bytes(url)
        return f"data:{ctype};base64,{base64.b64encode(data).decode('ascii')}"


def get_workbench_store(app_data_dir: str | Path | None = None,
                        data_dir: str | Path | None = None) -> WorkbenchStore:
    """获取进程级共享单例（同一 data_dir 全局共用一份实例与一把锁）。"""
    ddir = Path(data_dir).expanduser() if data_dir else default_workbench_dir()
    key = str(ddir.resolve())
    with _STORE_LOCK:
        st = _STORES.get(key)
        if st is None:
            st = WorkbenchStore(data_dir=ddir, app_data_dir=app_data_dir)
            _STORES[key] = st
        elif app_data_dir is not None:
            st.app_data_dir = Path(app_data_dir).expanduser()
        return st


def reset_workbench_stores_for_test() -> None:
    with _STORE_LOCK:
        _STORES.clear()
