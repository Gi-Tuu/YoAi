"""工作台「流量」模块纯数据服务（GitHub Traffic + Release + 快照 + Star 墙）。

只含取数与持久化逻辑，无 tkinter / 无 GUI 死代码、无 HTTP 服务。
配置与快照文件沿用原路径（~/.github_traffic_monitor.json、~/.github_traffic_snapshots.json），
缓存文件沿用工作台数据目录下的 traffic-cache.json，用户现有配置与历史快照不丢。
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

DEFAULT_REFRESH = 300
DEFAULT_REPOS = ["Gi-Tuu/AMBRACE", "Gi-Tuu/AMBRACE-plugin", "Gi-Tuu/AMBRACE-emoji"]
SNAPSHOT_EVERY_DAYS = 14
CACHE_SECONDS = 120
API = "https://api.github.com"
REPO_RE = re.compile(r"^[A-Za-z0-9-]+/[A-Za-z0-9_.-]+$")

_HOME = Path.home()


def default_config_path() -> Path:
    return _HOME / ".github_traffic_monitor.json"


def default_snapshot_path() -> Path:
    return _HOME / ".github_traffic_snapshots.json"


def normalize_repo(raw: str) -> str:
    s = str(raw or "").strip()
    for prefix in ("https://github.com/", "http://github.com/", "github.com/", "git@github.com:"):
        if s.lower().startswith(prefix):
            s = s[len(prefix):]
            break
    if s.endswith(".git"):
        s = s[:-4]
    s = s.strip().strip("/")
    return s


def is_valid_repo(repo: str) -> bool:
    if not REPO_RE.match(repo or ""):
        return False
    name = repo.split("/", 1)[1]
    return name not in (".", "..")


class WorkbenchTraffic:
    """线程安全的流量数据服务；config_path / snapshot_path 可注入以便测试隔离。"""

    def __init__(self, data_dir: Path, config_path: Path | None = None,
                 snapshot_path: Path | None = None, on_change=None) -> None:
        self.data_dir = Path(data_dir)
        self.disk_cache_path = self.data_dir / "traffic-cache.json"
        self.config_path = Path(config_path) if config_path else default_config_path()
        self.snapshot_path = Path(snapshot_path) if snapshot_path else default_snapshot_path()
        self._on_change = on_change
        self._lock = threading.RLock()
        self._write_lock = threading.Lock()
        self._cache: dict = {"data": None, "at": 0.0}
        self._refreshing = False
        self._star_cache: dict[str, tuple[float, dict]] = {}
        self._avatar_cache: dict[str, tuple[float, str, bytes]] = {}

    # ---- 基础配置与快照 -------------------------------------------------

    def load_config(self) -> dict:
        with self._lock:
            try:
                if self.config_path.exists():
                    cfg = json.loads(self.config_path.read_text(encoding="utf-8"))
                    if isinstance(cfg, dict):
                        if "repos" not in cfg:
                            owner = cfg.get("owner", "Gi-Tuu")
                            repo = cfg.get("repo", "AMBRACE")
                            cfg["repos"] = [f"{owner}/{repo}"] if repo else []
                        cfg.setdefault("token", "")
                        cfg.setdefault("refresh", DEFAULT_REFRESH)
                        cfg.setdefault("current_repo", 0)
                        return cfg
            except Exception:  # noqa: BLE001
                pass
            return {
                "repos": list(DEFAULT_REPOS), "token": "", "refresh": DEFAULT_REFRESH,
                "always_on_top": True, "theme": "dark", "current_repo": 0,
            }

    def _write_config(self, cfg: dict) -> None:
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.config_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.config_path)

    def load_snapshots(self) -> dict:
        try:
            if self.snapshot_path.exists():
                data = json.loads(self.snapshot_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    clean = {}
                    for k, v in data.items():
                        if isinstance(v, list):
                            rows = [r for r in v if isinstance(r, dict) and r.get("date")]
                            clean[k] = sorted(rows, key=lambda r: r["date"])
                    return clean
        except Exception:  # noqa: BLE001
            pass
        return {}

    def _save_snapshots(self, data: dict) -> None:
        self.snapshot_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = str(self.snapshot_path) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        os.replace(tmp, self.snapshot_path)

    # ---- GitHub API ------------------------------------------------------

    @staticmethod
    def gh_get(path: str, token: str) -> object:
        req = Request(f"{API}{path}", headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "yoai-workbench",
        })
        with urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def fetch_repo(self, full_name: str, token: str) -> dict:
        owner, repo = full_name.split("/", 1)
        result: dict = {"repo_name": full_name, "ts": datetime.now().strftime("%H:%M:%S")}
        try:
            result["repo"] = self.gh_get(f"/repos/{owner}/{repo}", token)
            for key, ep in [
                ("views", "traffic/views"),
                ("clones", "traffic/clones"),
                ("referrers", "traffic/popular/referrers"),
                ("paths", "traffic/popular/paths"),
            ]:
                try:
                    result[key] = self.gh_get(f"/repos/{owner}/{repo}/{ep}", token)
                except HTTPError as e:
                    result[key] = {"_error": True, "code": e.code} if key in ("views", "clones") else []
            try:
                rel_rows: list[dict] = []
                dl_total = 0
                page = 1
                while page <= 10:
                    batch = self.gh_get(
                        f"/repos/{owner}/{repo}/releases?per_page=100&page={page}", token)
                    if not isinstance(batch, list) or not batch:
                        break
                    for r in batch:
                        if not isinstance(r, dict):
                            continue
                        assets = r.get("assets") or []
                        cnt = sum(int(a.get("download_count") or 0)
                                  for a in assets if isinstance(a, dict))
                        dl_total += cnt
                        rel_rows.append({
                            "tag": r.get("tag_name", "?"),
                            "name": r.get("name") or r.get("tag_name", "?"),
                            "downloads": cnt,
                            "published": (r.get("published_at") or "")[:10],
                        })
                    if len(batch) < 100:
                        break
                    page += 1
                rel_rows.sort(key=lambda x: x.get("published", ""), reverse=True)
                result["downloads"] = {
                    "total": dl_total, "releases": rel_rows, "release_count": len(rel_rows)}
            except Exception:  # noqa: BLE001
                result["downloads"] = {"total": 0, "releases": [], "release_count": 0, "_error": True}
        except HTTPError as e:
            msg = e.read().decode("utf-8", errors="replace")
            result["error"] = f"HTTP {e.code}: {msg[:150]}"
        except URLError as e:
            result["error"] = f"网络错误: {e.reason}"
        except Exception as e:  # noqa: BLE001
            result["error"] = f"{type(e).__name__}: {e}"
        return result

    def fetch_all(self, cfg: dict) -> dict[str, dict]:
        token = cfg.get("token", "")
        repos = list(cfg.get("repos") or [])
        results: dict[str, dict] = {}
        if not repos:
            return results
        lock = threading.Lock()
        with ThreadPoolExecutor(max_workers=min(8, len(repos))) as pool:
            futs = {pool.submit(self.fetch_repo, name, token): name for name in repos}
            for fut, name in futs.items():
                try:
                    r = fut.result(timeout=35)
                except Exception as e:  # noqa: BLE001
                    r = {"repo_name": name, "error": f"{type(e).__name__}: {e}"}
                with lock:
                    results[name] = r
        return results

    # ---- 快照与长期拼接（纯函数逻辑保持原版口径） -----------------------

    @staticmethod
    def views_summary(repo_data: dict):
        views = repo_data.get("views") if isinstance(repo_data, dict) else None
        if not isinstance(views, dict) or views.get("_error"):
            return None
        daily = views.get("views") or []
        total = views.get("count")
        uniq = views.get("uniques")
        if total is None:
            total = sum(int(b.get("count", 0) or 0) for b in daily)
        if uniq is None:
            uniq = sum(int(b.get("uniques", 0) or 0) for b in daily)
        return int(total or 0), int(uniq or 0), daily

    @staticmethod
    def stitched_daily(rows: list[dict], daily_key: str = "daily") -> list[dict]:
        by_date: dict[str, dict] = {}
        for r in rows or []:
            for b in (r.get(daily_key) or []):
                d = (b.get("timestamp") or "")[:10]
                if not d:
                    continue
                by_date[d] = {
                    "date": d,
                    "count": int(b.get("count", 0) or 0),
                    "uniques": int(b.get("uniques", 0) or 0),
                }
        return [by_date[d] for d in sorted(by_date)]

    def longterm_from_daily(self, containers: list[dict], daily_key: str) -> tuple[int, int, str | None, int]:
        seq = self.stitched_daily(containers, daily_key)
        if not seq:
            return 0, 0, None, 0
        return (
            sum(b["count"] for b in seq),
            sum(b["uniques"] for b in seq),
            seq[0]["date"],
            len(seq),
        )

    def snapshot_due(self, last_date_str: str | None, today: date,
                     every_days: int = SNAPSHOT_EVERY_DAYS) -> bool:
        if not last_date_str:
            return True
        try:
            last = date.fromisoformat(last_date_str)
        except ValueError:
            return True
        return (today - last).days >= every_days

    def maybe_store_snapshot(self, full_name: str, repo_data: dict, today: date | None = None,
                             force: bool = False) -> tuple[str, dict | None]:
        with self._write_lock:
            today = today or date.today()
            summ = self.views_summary(repo_data)
            if summ is None:
                return "nodata", None
            total, uniq, daily = summ
            _cl = repo_data.get("clones") if isinstance(repo_data, dict) else None
            _cl_ok = isinstance(_cl, dict) and not _cl.get("_error")
            clones_daily = (_cl.get("clones") or []) if _cl_ok else []
            clones_total = _cl.get("count") if _cl_ok else None
            clones_uniques = _cl.get("uniques") if _cl_ok else None
            snaps = self.load_snapshots()
            rows = snaps.get(full_name, [])
            today_str = today.isoformat()
            if rows and rows[-1].get("date") == today_str:
                return "uptodate", rows[-1]
            last_date = rows[-1].get("date") if rows else ""
            if not force and not self.snapshot_due(last_date, today):
                return "uptodate", rows[-1]
            rec = {
                "date": today_str,
                "saved_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "views_total": total,
                "uniques_total": uniq,
                "stars": (repo_data.get("repo") or {}).get("stargazers_count"),
                "daily": daily,
                "clones_total": clones_total,
                "clones_uniques_total": clones_uniques,
                "clones_daily": clones_daily,
            }
            rows.append(rec)
            rows.sort(key=lambda r: r["date"])
            snaps[full_name] = rows
            self._save_snapshots(snaps)
            return "stored", rec

    # ---- 聚合与缓存 ------------------------------------------------------

    def build_payload(self) -> dict:
        cfg = self.load_config()
        repos = cfg.get("repos") or []
        results = self.fetch_all(cfg)
        snaps = self.load_snapshots()
        items: list[dict] = []
        for full in repos:
            raw = results.get(full)
            if raw is None or raw.get("error"):
                items.append({
                    "name": full,
                    "url": f"https://github.com/{full}",
                    "error": str((raw or {}).get("error") or "无返回")[:200],
                    "stars": 0, "forks": 0, "views": None, "clones": None,
                    "downloads": 0, "release_count": 0,
                    "referrers": [], "paths": [], "releases": [],
                    "longterm": {}, "snapshot_warning": False,
                    "snapshots": {"count": 0, "last": None, "list": []},
                    "status": "error",
                })
                continue
            repo = raw.get("repo") or {}
            v = self.views_summary(raw)
            _cl = raw.get("clones")
            c = self.views_summary({"views": {**_cl, "views": _cl.get("clones") or []}}) \
                if isinstance(_cl, dict) else None
            v_err = raw.get("views") if isinstance(raw.get("views"), dict) else {}
            item: dict = {
                "name": full,
                "url": repo.get("html_url") or f"https://github.com/{full}",
                "description": repo.get("description") or "",
                "stars": int(repo.get("stargazers_count") or 0),
                "forks": int(repo.get("forks_count") or 0),
                "views": None,
                "clones": None,
                "downloads": (raw.get("downloads") or {}).get("total", 0),
                "release_count": (raw.get("downloads") or {}).get("release_count", 0),
                "status": "ok" if v is not None else ("restricted" if v_err.get("_error") else "ok"),
            }
            if v:
                total, uniq, daily = v
                rows = [{
                    "date": (b.get("timestamp") or "")[:10],
                    "count": int(b.get("count") or 0),
                    "uniques": int(b.get("uniques") or 0),
                } for b in daily]
                item["views"] = {"total": total, "uniques": uniq, "daily": rows}
            if c:
                total, uniq, daily = c
                rows = [{
                    "date": (b.get("timestamp") or "")[:10],
                    "count": int(b.get("count") or 0),
                    "uniques": int(b.get("uniques") or 0),
                } for b in daily]
                item["clones"] = {"total": total, "uniques": uniq, "daily": rows}
            containers = list(snaps.get(full) or [])
            item["snapshot_warning"] = False
            item["longterm"] = {}
            for metric, key in (("views", "daily"), ("clones", "clones_daily")):
                current = item[metric] or {}
                live = [dict(b, timestamp=b["date"]) for b in current.get("daily", [])]
                total, uniq, start, days = self.longterm_from_daily(containers + [{key: live}], key)
                prefix = "" if metric == "views" else "clone_"
                item["longterm"].update({
                    metric: total, prefix + "uniques": uniq,
                    prefix + "start": start, prefix + "days": days,
                })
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
            rows = snaps.get(full, []) if isinstance(snaps, dict) else []
            item["snapshots"] = {
                "count": len(rows),
                "last": rows[-1].get("date") if rows else None,
                "list": [{
                    "date": r.get("date"), "views": int(r.get("views_total") or 0),
                    "uniques": int(r.get("uniques_total") or 0),
                    "daily": [{"d": (b.get("timestamp") or "")[:10],
                               "c": int(b.get("count") or 0),
                               "u": int(b.get("uniques") or 0)}
                              for b in (r.get("daily") or [])],
                    "stars": r.get("stars"), "clones": r.get("clones_total"),
                    "clone_daily": [{"d": (b.get("timestamp") or "")[:10],
                                     "c": int(b.get("count") or 0),
                                     "u": int(b.get("uniques") or 0)}
                                    for b in (r.get("clones_daily") or [])],
                } for r in rows],
            }
            items.append(item)
        return {
            "at": time.strftime("%H:%M:%S"),
            "repos": items,
            "refresh": int(cfg.get("refresh") or DEFAULT_REFRESH),
        }

    def _load_disk_cache(self) -> dict | None:
        try:
            if self.disk_cache_path.exists():
                data = json.loads(self.disk_cache_path.read_text(encoding="utf-8"))
                if isinstance(data, dict) and "repos" in data and isinstance(data.get("repos"), list):
                    return data
        except Exception:  # noqa: BLE001
            pass
        return None

    def _save_disk_cache(self, data: dict) -> None:
        try:
            self.data_dir.mkdir(parents=True, exist_ok=True)
            tmp = self.disk_cache_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.disk_cache_path)
        except Exception:  # noqa: BLE001
            pass

    def _notify(self) -> None:
        cb = self._on_change
        if cb is not None:
            try:
                cb("traffic")
            except Exception:  # noqa: BLE001
                pass

    def refresh(self) -> dict:
        data = self.build_payload()
        self._save_disk_cache(data)
        with self._lock:
            self._cache["data"] = data
            self._cache["at"] = time.time()
        out = dict(data)
        out["cached"] = False
        return out

    def refresh_async(self, notify: bool = True) -> bool:
        with self._lock:
            if self._refreshing:
                return False
            self._refreshing = True

        def run() -> None:
            try:
                self.refresh()
                if notify:
                    self._notify()
            except Exception:  # noqa: BLE001
                pass
            finally:
                with self._lock:
                    self._refreshing = False

        threading.Thread(target=run, daemon=True, name="yoai-traffic-refresh").start()
        return True

    def cached(self, force: bool = False) -> dict:
        now = time.time()
        with self._lock:
            if self._cache["data"] is None:
                disk = self._load_disk_cache()
                if disk:
                    self._cache["data"] = disk
                    self._cache["at"] = 0.0
            if not force and self._cache["data"] and now - self._cache["at"] < CACHE_SECONDS:
                out = dict(self._cache["data"])
                out["cached"] = True
                out["refreshing"] = self._refreshing
                return out
            stale = dict(self._cache["data"]) if self._cache["data"] else None
        if stale is not None and not force:
            stale["cached"] = True
            stale["refreshing"] = True
            self.refresh_async(notify=True)
            return stale
        return self.refresh()

    # ---- 配置修改 / 手动快照 / Star 墙 / 头像 -----------------------------

    def config_view(self) -> dict:
        cfg = self.load_config()
        token = str(cfg.get("token") or "")
        from yoai.model_config import mask_key
        return {
            "repos": list(cfg.get("repos") or []),
            "refresh": int(cfg.get("refresh") or DEFAULT_REFRESH),
            "token_masked": mask_key(token),
            "has_token": bool(token),
            # 仅本机前端密码框编辑时取明文；工具层禁止返回此字段
            "token": token,
        }

    def save_config(self, repos: list | str | None = None, token: str | None = None,
                    refresh: int | str | None = None) -> dict:
        with self._lock:
            cfg = self.load_config()
            if repos is not None:
                raw_list = repos.replace(",", "\n").splitlines() if isinstance(repos, str) else list(repos)
                cleaned: list[str] = []
                seen: set[str] = set()
                bad: list[str] = []
                for item in raw_list:
                    r = normalize_repo(str(item))
                    if not r:
                        continue
                    if not is_valid_repo(r):
                        bad.append(str(item)[:40])
                        continue
                    if r not in seen:
                        seen.add(r)
                        cleaned.append(r)
                if bad:
                    raise ValueError(f"仓库格式不对（应为 owner/repo）：{', '.join(bad[:3])}")
                cfg["repos"] = cleaned
            if token is not None and str(token).strip():
                t = str(token).strip()
                if "*" not in t:
                    cfg["token"] = t
            elif token == "":
                # 显式传空串表示清除 token 仅在 UI 显式操作时；工具层不允许空串清 token
                pass
            if refresh is not None and str(refresh).strip() != "":
                try:
                    cfg["refresh"] = max(60, int(refresh))
                except (TypeError, ValueError):
                    pass
            cfg["current_repo"] = 0
            self._write_config(cfg)
            self._cache["data"] = None
            self._cache["at"] = 0.0
        self.refresh_async(notify=True)
        return self.config_view()

    def snapshot_now(self, repo: str = "") -> dict:
        cfg = self.load_config()
        token = str(cfg.get("token") or "")
        repos = list(cfg.get("repos") or [])
        targets = [normalize_repo(repo)] if repo.strip() else repos
        targets = [r for r in targets if is_valid_repo(r)]
        if not targets:
            raise ValueError("没有可保存快照的仓库，请先添加监控仓库")
        results: list[dict] = []
        for name in targets:
            raw = self.fetch_repo(name, token)
            status, rec = self.maybe_store_snapshot(name, raw, force=True)
            if status == "nodata":
                err = raw.get("error") or f"{name} 暂无可保存的浏览数据，请检查 token 的 repo 权限"
                results.append({"repo": name, "ok": False, "status": status, "error": err})
            else:
                results.append({
                    "repo": name, "ok": True, "status": status,
                    "count": rec.get("views_total") if rec else None,
                    "last": rec.get("date") if rec else None,
                })
        self._cache["at"] = 0.0
        self.refresh_async(notify=True)
        ok_all = all(r["ok"] for r in results)
        return {"ok": ok_all, "results": results}

    def stars_payload(self, repo: str, force: bool = False) -> dict:
        repo = normalize_repo(repo)
        if not is_valid_repo(repo):
            raise ValueError("仓库名应为 owner/repo 格式")
        now = time.time()
        with self._lock:
            hit = self._star_cache.get(repo)
            if hit and not force and now - hit[0] < 300:
                out = dict(hit[1])
                out["cached"] = True
                return out
        token = str(self.load_config().get("token") or "")
        out: list[dict] = []
        for page in (1, 2):
            url = f"{API}/repos/{repo}/stargazers?per_page=100&page={page}"
            headers = {
                "Accept": "application/vnd.github.star+json",
                "User-Agent": "yoai-workbench",
            }
            if token:
                headers["Authorization"] = f"Bearer {token}"
            req = Request(url, headers=headers)
            with urlopen(req, timeout=20) as r:
                rows = json.loads(r.read().decode("utf-8"))
            if not rows:
                break
            for it in rows:
                u = it.get("user") or {}
                out.append({
                    "login": u.get("login"), "avatar": u.get("avatar_url"),
                    "url": u.get("html_url"), "starred_at": it.get("starred_at"),
                })
            if len(rows) < 100:
                break
        data = {"repo": repo, "count": len(out), "stars": out, "cached": False}
        with self._lock:
            self._star_cache[repo] = (now, data)
        return data

    def avatar_bytes(self, url: str) -> tuple[str, bytes]:
        if not str(url).startswith("https://avatars.githubusercontent.com/"):
            raise ValueError("只代理 githubusercontent 头像")
        now = time.time()
        with self._lock:
            hit = self._avatar_cache.get(url)
            if hit and now - hit[0] < 3600:
                return hit[1], hit[2]
        req = Request(url, headers={"User-Agent": "yoai-workbench"})
        with urlopen(req, timeout=15) as r:
            ctype = r.headers.get("Content-Type") or "image/png"
            data = r.read()
        if len(data) > 512 * 1024:
            raise ValueError("头像过大")
        with self._lock:
            if len(self._avatar_cache) > 300:
                self._avatar_cache.clear()
            self._avatar_cache[url] = (now, ctype, data)
        return ctype, data
