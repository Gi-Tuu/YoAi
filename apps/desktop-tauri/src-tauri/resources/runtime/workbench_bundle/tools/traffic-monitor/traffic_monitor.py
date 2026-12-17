#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
GitHub Traffic Monitor — 多仓库桌面实时监控小部件
零依赖，仅需 Python 3.8+（tkinter 为标准库）。

用法:
  1. 去 GitHub -> Settings -> Developer settings -> Personal access tokens ->
     Tokens (classic) -> Generate new token，勾选 public_repo（公开仓库）或 repo（私有仓库）
  2. python3 github_traffic_monitor.py
  3. 首次运行填入 token 和仓库列表（每行一个 owner/repo），自动保存到本地配置
"""

import ctypes
import json
import os
import threading
import tkinter as tk
from tkinter import ttk, messagebox
from datetime import datetime, timezone, date, timedelta
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError


def enable_dpi_awareness():
    """Windows 高 DPI 感知：必须在创建 Tk 窗口前调用。
    让程序按真实分辨率渲染，避免 Windows 位图拉伸导致模糊。"""
    try:
        # Windows 8.1+: PER_MONITOR_AWARE_V2 = 2
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            # Windows Vista/7 fallback
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass

# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------
CONFIG_PATH = os.path.join(os.path.expanduser("~"), ".github_traffic_monitor.json")
DEFAULT_REFRESH = 300  # 秒
DEFAULT_REPOS = ["Gi-Tuu/AMBRACE", "Gi-Tuu/AMBRACE-plugin", "Gi-Tuu/AMBRACE-emoji"]


def load_config():
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            # 向后兼容：旧版 owner/repo 字段
            if "repos" not in cfg:
                owner = cfg.get("owner", "Gi-Tuu")
                repo = cfg.get("repo", "AMBRACE")
                cfg["repos"] = [f"{owner}/{repo}"] if repo else []
            cfg.setdefault("token", "")
            cfg.setdefault("refresh", DEFAULT_REFRESH)
            cfg.setdefault("always_on_top", True)
            cfg.setdefault("theme", "dark")
            cfg.setdefault("current_repo", 0)
            return cfg
        except Exception:
            pass
    return {
        "repos": list(DEFAULT_REPOS),
        "token": "",
        "refresh": DEFAULT_REFRESH,
        "always_on_top": True,
        "theme": "dark",
        "current_repo": 0,
    }


def save_config(cfg):
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2, ensure_ascii=False)


# ---------------------------------------------------------------------------
# GitHub API
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# 双周浏览量快照
#   GitHub Traffic 接口只保留近 14 天数据，每 14 天落盘一次即可拼出无缺口的长期曲线。
#   快照独立文件存储（与配置分离），结构 {repo_full_name: [snapshot, ...]}，按日期升序。
# ---------------------------------------------------------------------------
SNAPSHOT_PATH = os.path.join(os.path.expanduser("~"), ".github_traffic_snapshots.json")
SNAPSHOT_EVERY_DAYS = 14
# 时间段筛选选项：标签 -> 回看天数（0 = 全部）
RANGE_OPTIONS = {"全部": 0, "近1个月": 30, "近3个月": 90, "近半年": 180, "近一年": 365}


def load_snapshots(path=SNAPSHOT_PATH):
    """读取全部快照 {repo: [rows]}，按日期升序；文件缺失/损坏返回 {}。"""
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                clean = {}
                for k, v in data.items():
                    if isinstance(v, list):
                        rows = [r for r in v if isinstance(r, dict) and r.get("date")]
                        clean[k] = sorted(rows, key=lambda r: r["date"])
                return clean
        except Exception:
            pass
    return {}


def save_snapshots(data, path=SNAPSHOT_PATH):
    """原子写：先写 .tmp 再替换，避免写一半损坏历史。"""
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


def views_summary(repo_data):
    """从 fetch_repo 的结果取 (14天浏览总数, 独立访客, 每日桶)；无有效 views 返回 None。"""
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


def stitched_daily(rows, daily_key="daily"):
    """把多条快照（或一个实时窗口容器）里的每日桶按日期去重拼接，同日以后出现者为准。

    自动每 14 天落一条「近 14 天」快照，相邻快照窗口首尾相接、本不重叠；但当前实时窗口
    会与最近一条快照多日重叠，手动「现在存一次」/运行抖动也可能造成同日重复。统一按日期
    去重（同日以后出现者为准），才能得到幂等、无重复的长期序列。
    返回按日期升序的 [{"date","count","uniques"}]。
    """
    by_date = {}
    for r in rows or []:
        for b in (r.get(daily_key) or []):
            d = (b.get("timestamp") or "")[:10]
            if not d:
                continue
            by_date[d] = {"date": d,
                          "count": int(b.get("count", 0) or 0),
                          "uniques": int(b.get("uniques", 0) or 0)}
    return [by_date[d] for d in sorted(by_date)]


def longterm_from_daily(containers, daily_key):
    """快照每日桶 + 当前实时 14 天每日桶去重后的长期累计。

    返回 (累计量, 按日累计独立人次, 起始日, 覆盖天数)；无数据返回 (0,0,None,0)。
    注意：uniques 是「按日去重后跨日累加的人次」，GitHub 不提供跨天唯一人数，不能声称为总人数。
    """
    seq = stitched_daily(containers, daily_key)
    if not seq:
        return 0, 0, None, 0
    return (sum(b["count"] for b in seq),
            sum(b["uniques"] for b in seq),
            seq[0]["date"], len(seq))


def snapshot_due(last_date_str, today, every_days=SNAPSHOT_EVERY_DAYS):
    """纯函数：距上一条快照是否已满 every_days 天（无记录视为到期）。"""
    if not last_date_str:
        return True
    try:
        last = date.fromisoformat(last_date_str)
    except ValueError:
        return True
    return (today - last).days >= every_days


def maybe_store_snapshot(full_name, repo_data, path=SNAPSHOT_PATH, today=None, force=False):
    """到期（默认每 14 天）为某仓库落一条浏览量快照；同一天幂等不重复。

    force=True 用于手动“现在存一次”（忽略 14 天间隔，但同日仍只存一条）。
    返回 (status, record)，status ∈ {"stored","uptodate","nodata"}。
    """
    today = today or date.today()
    summ = views_summary(repo_data)
    if summ is None:
        return "nodata", None
    total, uniq, daily = summ
    _cl = repo_data.get("clones") if isinstance(repo_data, dict) else None
    _cl_ok = isinstance(_cl, dict) and not _cl.get("_error")
    clones_daily = (_cl.get("clones") or []) if _cl_ok else []
    clones_total = _cl.get("count") if _cl_ok else None
    clones_uniques = _cl.get("uniques") if _cl_ok else None
    snaps = load_snapshots(path)
    rows = snaps.get(full_name, [])
    today_str = today.isoformat()
    if rows and rows[-1].get("date") == today_str:
        return "uptodate", rows[-1]
    if not force and not snapshot_due(rows[-1].get("date") if rows else "", today):
        return "uptodate", rows[-1]
    rec = {
        "date": today_str,
        "saved_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "views_total": total,
        "uniques_total": uniq,
        "stars": (repo_data.get("repo") or {}).get("stargazers_count"),
        "daily": daily,  # 浏览近 14 天每日桶，快照每 14 天一条即可拼接无缺口长期曲线
        "clones_total": clones_total,            # 克隆窗口总量（旧快照无此字段，缺则长期克隆只从实时窗口累计）
        "clones_uniques_total": clones_uniques,
        "clones_daily": clones_daily,            # 克隆每日桶，同浏览口径用于长期拼接
    }
    rows.append(rec)
    rows.sort(key=lambda r: r["date"])
    snaps[full_name] = rows
    save_snapshots(snaps, path)
    return "stored", rec


def filter_by_range(rows, range_days, today=None):
    """纯函数：range_days=0 返回全部；否则只保留最近 range_days 天内的快照（升序）。"""
    if not range_days:
        return list(rows)
    today = today or date.today()
    cutoff = (today - timedelta(days=int(range_days))).isoformat()
    return [r for r in rows if r.get("date", "") >= cutoff]


API = "https://api.github.com"


def gh_get(path, token):
    req = Request(f"{API}{path}")
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("Authorization", f"Bearer {token}")
    req.add_header("X-GitHub-Api-Version", "2022-11-28")
    with urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_repo(full_name, token):
    """拉取单个仓库的全部数据，返回 dict。"""
    owner, repo = full_name.split("/", 1)
    result = {"repo_name": full_name, "ts": datetime.now().strftime("%H:%M:%S")}
    try:
        result["repo"] = gh_get(f"/repos/{owner}/{repo}", token)
        for key, ep in [
            ("views", "traffic/views"),
            ("clones", "traffic/clones"),
            ("referrers", "traffic/popular/referrers"),
            ("paths", "traffic/popular/paths"),
        ]:
            try:
                result[key] = gh_get(f"/repos/{owner}/{repo}/{ep}", token)
            except HTTPError as e:
                result[key] = {"_error": True, "code": e.code} if key in ("views", "clones") else []
        # Release 下载量：asset.download_count 是 GitHub 侧终身累计；翻页拉全部版本（原 per_page=5 会漏老版本）。
        # GitHub 无 daily downloads API；源码 zip/tarball 克隆不计入。失败静默。
        try:
            rel_rows = []; dl_total = 0; page = 1
            while page <= 10:  # 安全上限 1000 个 release
                batch = gh_get(f"/repos/{owner}/{repo}/releases?per_page=100&page={page}", token)
                if not isinstance(batch, list) or not batch:
                    break
                for r in batch:
                    if not isinstance(r, dict):
                        continue
                    assets = r.get("assets") or []
                    cnt = sum(int(a.get("download_count") or 0) for a in assets if isinstance(a, dict))
                    dl_total += cnt
                    rel_rows.append({"tag": r.get("tag_name", "?"), "name": r.get("name") or r.get("tag_name", "?"),
                                     "downloads": cnt, "published": (r.get("published_at") or "")[:10]})
                if len(batch) < 100:
                    break
                page += 1
            rel_rows.sort(key=lambda x: x.get("published", ""), reverse=True)
            result["downloads"] = {"total": dl_total, "releases": rel_rows, "release_count": len(rel_rows)}
        except (HTTPError, URLError, Exception):
            result["downloads"] = {"total": 0, "releases": [], "release_count": 0, "_error": True}

    except HTTPError as e:
        msg = e.read().decode("utf-8", errors="replace")
        result["error"] = f"HTTP {e.code}: {msg[:150]}"
    except URLError as e:
        result["error"] = f"网络错误: {e.reason}"
    except Exception as e:
        result["error"] = f"{type(e).__name__}: {e}"
    return result


def fetch_all(cfg):
    """并发拉取所有仓库。返回 {full_name: data}。"""
    token = cfg["token"]
    repos = cfg.get("repos", [])
    results = {}
    if not repos:
        return results
    lock = threading.Lock()

    def worker(name):
        r = fetch_repo(name, token)
        with lock:
            results[name] = r

    threads = [threading.Thread(target=worker, args=(n,), daemon=True) for n in repos]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    return results


# ---------------------------------------------------------------------------
# 主题
# ---------------------------------------------------------------------------
THEMES = {
    "dark": {
        "bg": "#0d1117", "card": "#161b22", "card_alt": "#1c2128",
        "fg": "#e6edf3", "muted": "#7d8590", "accent": "#58a6ff",
        "green": "#3fb950", "yellow": "#d29922", "red": "#f85149",
        "purple": "#bc8cff", "border": "#30363d",
        "bar": "#1f6feb", "bar_today": "#3fb950",
    },
    "light": {
        "bg": "#f6f8fa", "card": "#ffffff", "card_alt": "#f0f3f6",
        "fg": "#1f2328", "muted": "#656d76", "accent": "#0969da",
        "green": "#1a7f37", "yellow": "#9a6700", "red": "#cf222e",
        "purple": "#8250df", "border": "#d0d7de",
        "bar": "#0969da", "bar_today": "#1a7f37",
    },
}


class TrafficApp:
    def __init__(self, root):
        self.root = root
        self.cfg = load_config()
        self.t = THEMES[self.cfg.get("theme", "dark")]
        self.all_data = {}   # {full_name: data}
        self.current = self.cfg.get("current_repo", 0)
        self._refreshing = False
        self._after_id = None
        self._bars = []

        self.snapshots = load_snapshots()
        self._history_open = False
        root.title("GitHub Traffic Monitor")
        # DPI 缩放：窗口尺寸按真实 DPI 等比放大，保持视觉大小一致
        try:
            self.dpi_scale = root.winfo_fpixels("1i") / 96.0
        except Exception:
            self.dpi_scale = 1.0
        if self.dpi_scale < 1.0:
            self.dpi_scale = 1.0
        win_w = int(440 * self.dpi_scale)
        win_h = int(800 * self.dpi_scale)
        min_w = int(400 * self.dpi_scale)
        min_h = int(700 * self.dpi_scale)
        root.geometry(f"{win_w}x{win_h}")
        root.minsize(min_w, min_h)
        root.configure(bg=self.t["bg"])
        self.apply_topmost()

        self.build_ui()

        if not self.cfg["token"]:
            self.root.after(200, self.open_settings)
        else:
            self.schedule_refresh(100)

    # ------------------------------------------------------------------ UI
    def apply_topmost(self):
        self.root.attributes("-topmost", self.cfg.get("always_on_top", True))

    def build_ui(self):
        t = self.t
        # 顶栏
        top = tk.Frame(self.root, bg=t["card"], highlightbackground=t["border"], highlightthickness=1)
        top.pack(fill="x")

        # 仓库选择器
        sel = tk.Frame(top, bg=t["card"])
        sel.pack(side="left", padx=10, pady=8)
        tk.Label(sel, text="📦", bg=t["card"], fg=t["fg"], font=("Segoe UI", 12)).pack(side="left")
        self.repo_var = tk.StringVar()
        self.repo_combo = ttk.Combobox(
            sel, textvariable=self.repo_var, values=self.cfg.get("repos", []),
            state="readonly", width=24, font=("Segoe UI", 10),
        )
        self.repo_combo.pack(side="left", padx=(6, 0))
        self.repo_combo.bind("<<ComboboxSelected>>", self.on_repo_switch)
        if self.cfg.get("repos"):
            idx = min(self.current, len(self.cfg["repos"]) - 1)
            self.repo_combo.current(idx)

        btns = tk.Frame(top, bg=t["card"])
        btns.pack(side="right", padx=8)
        self.btn_refresh = tk.Button(
            btns, text="↻", command=lambda: self.schedule_refresh(0),
            bg=t["card"], fg=t["fg"], relief="flat", font=("Segoe UI", 13),
            activebackground=t["card_alt"], activeforeground=t["accent"],
            width=2, cursor="hand2",
        )
        self.btn_refresh.pack(side="left", padx=2)
        self.btn_pin = tk.Button(
            btns, text="📌", command=self.toggle_pin,
            bg=t["card"], fg=t["yellow"] if self.cfg.get("always_on_top") else t["muted"],
            relief="flat", font=("Segoe UI", 12),
            activebackground=t["card_alt"], width=2, cursor="hand2",
        )
        self.btn_pin.pack(side="left", padx=2)
        self.btn_settings = tk.Button(
            btns, text="⚙", command=self.open_settings,
            bg=t["card"], fg=t["fg"], relief="flat", font=("Segoe UI", 12),
            activebackground=t["card_alt"], width=2, cursor="hand2",
        )
        self.btn_settings.pack(side="left", padx=2)

        # 所有仓库星标总览条
        self.all_stars_frame = tk.Frame(self.root, bg=t["bg"])
        self.all_stars_frame.pack(fill="x", padx=10, pady=(8, 2))
        self.all_stars_labels = []

        # 实时指标卡
        self.metric_frame = tk.Frame(self.root, bg=t["bg"])
        self.metric_frame.pack(fill="x", padx=10, pady=(4, 4))
        self.card_stars = self._make_metric_card(self.metric_frame, "⭐ Stars", "—", 0)
        self.card_watch = self._make_metric_card(self.metric_frame, "👁 Watch", "—", 1)
        self.card_forks = self._make_metric_card(self.metric_frame, "🍴 Forks", "—", 2)

        # 今日数据
        today_frame = tk.Frame(self.root, bg=t["bg"])
        today_frame.pack(fill="x", padx=10, pady=4)
        self.card_views = self._make_metric_card(today_frame, "👀 今日浏览", "—", 0)
        self.card_clones = self._make_metric_card(today_frame, "📥 今日克隆", "—", 1)
        self.card_uv = self._make_metric_card(today_frame, "👤 独立访客", "—", 2)

        # 14 天图表
        chart_card = tk.Frame(self.root, bg=t["card"], highlightbackground=t["border"], highlightthickness=1)
        chart_card.pack(fill="both", expand=False, padx=10, pady=6)
        tk.Label(chart_card, text="近 14 天浏览量", bg=t["card"], fg=t["muted"],
                 font=("Segoe UI", 9), anchor="w").pack(fill="x", padx=10, pady=(8, 0))
        self.canvas = tk.Canvas(chart_card, bg=t["card"], height=int(110 * self.dpi_scale), highlightthickness=0)
        self.canvas.pack(fill="x", padx=8, pady=(4, 8))
        self.canvas.bind("<Motion>", self.on_chart_hover)
        self.canvas.bind("<Leave>", lambda e: self.hide_tooltip())

        # 14 天汇总
        self.lbl_summary = tk.Label(self.root, text="", bg=t["bg"], fg=t["muted"],
                                    font=("Segoe UI", 9), justify="left", anchor="w")
        self.lbl_summary.pack(fill="x", padx=14, pady=(2, 4))

        # 双周浏览量快照胶囊（默认收起，点击展开；展开体在 toggle_history 里按需 pack）
        self._build_history_panel()

        # 来源 + 热门页面
        lists_frame = tk.Frame(self.root, bg=t["bg"])
        lists_frame.pack(fill="both", expand=True, padx=10, pady=4)

        ref_card = tk.Frame(lists_frame, bg=t["card"], highlightbackground=t["border"], highlightthickness=1)
        ref_card.pack(side="left", fill="both", expand=True, padx=(0, 3))
        tk.Label(ref_card, text="🔗 来源 Top 5", bg=t["card"], fg=t["muted"],
                 font=("Segoe UI", 9), anchor="w").pack(fill="x", padx=8, pady=(6, 2))
        self.lbl_refs = tk.Label(ref_card, text="", bg=t["card"], fg=t["fg"],
                                 font=("Segoe UI", 9), justify="left", anchor="w")
        self.lbl_refs.pack(fill="both", expand=True, padx=8, pady=(0, 6))

        path_card = tk.Frame(lists_frame, bg=t["card"], highlightbackground=t["border"], highlightthickness=1)
        path_card.pack(side="left", fill="both", expand=True, padx=(3, 0))
        tk.Label(path_card, text="📄 热门页面 Top 5", bg=t["card"], fg=t["muted"],
                 font=("Segoe UI", 9), anchor="w").pack(fill="x", padx=8, pady=(6, 2))
        self.lbl_paths = tk.Label(path_card, text="", bg=t["card"], fg=t["fg"],
                                  font=("Segoe UI", 9), justify="left", anchor="w")
        self.lbl_paths.pack(fill="both", expand=True, padx=8, pady=(0, 6))

        # 底部状态栏
        self.lbl_status = tk.Label(self.root, text="准备就绪…", bg=t["card"], fg=t["muted"],
                                   font=("Segoe UI", 8), anchor="w")
        self.lbl_status.pack(fill="x", side="bottom")

        # tooltip
        self.tooltip = tk.Toplevel(self.root)
        self.tooltip.wm_overrideredirect(True)
        self.tooltip.withdraw()
        self.tooltip_lbl = tk.Label(self.tooltip, text="", bg=t["card_alt"], fg=t["fg"],
                                    font=("Segoe UI", 8), relief="solid", borderwidth=1, padx=6, pady=3)
        self.tooltip_lbl.pack()

    def _make_metric_card(self, parent, title, value, col):
        t = self.t
        card = tk.Frame(parent, bg=t["card"], highlightbackground=t["border"], highlightthickness=1)
        card.grid(row=0, column=col, sticky="nsew", padx=3, pady=3)
        parent.grid_columnconfigure(col, weight=1)
        tk.Label(card, text=title, bg=t["card"], fg=t["muted"], font=("Segoe UI", 8)).pack(pady=(6, 0))
        lbl_v = tk.Label(card, text=value, bg=t["card"], fg=t["fg"], font=("Segoe UI", 14, "bold"))
        lbl_v.pack(pady=(0, 6))
        return lbl_v

    # -------------------------------------------------------------- actions
    # ----------------------------------------------------- 双周快照胶囊
    def _current_repo_name(self):
        repos = self.cfg.get("repos", [])
        if not repos:
            return None
        return repos[min(max(self.current, 0), len(repos) - 1)]

    def _build_history_panel(self):
        t = self.t
        # 胶囊头（点击展开/收起）
        head = tk.Frame(self.root, bg=t["card"], highlightbackground=t["border"],
                        highlightthickness=1, cursor="hand2")
        head.pack(fill="x", padx=10, pady=(0, 4))
        self.history_head = head
        self.history_head_lbl = tk.Label(head, text="", bg=t["card"], fg=t["accent"],
                                         font=("Segoe UI", 9, "bold"), anchor="w")
        self.history_head_lbl.pack(fill="x", padx=10, pady=5)
        head.bind("<Button-1>", lambda e: self.toggle_history())
        self.history_head_lbl.bind("<Button-1>", lambda e: self.toggle_history())

        # 展开体（初始不 pack，展开时插到胶囊头之后）
        body = tk.Frame(self.root, bg=t["card"], highlightbackground=t["border"], highlightthickness=1)
        self.history_body = body
        row = tk.Frame(body, bg=t["card"])
        row.pack(fill="x", padx=8, pady=(6, 2))
        tk.Label(row, text="时间段", bg=t["card"], fg=t["muted"],
                 font=("Segoe UI", 8)).pack(side="left")
        self.range_var = tk.StringVar(value="全部")
        self.range_combo = ttk.Combobox(row, textvariable=self.range_var, state="readonly",
                                        values=list(RANGE_OPTIONS.keys()), width=8,
                                        font=("Segoe UI", 8))
        self.range_combo.current(0)
        self.range_combo.pack(side="left", padx=4)
        self.range_combo.bind("<<ComboboxSelected>>", lambda e: self.render_history())
        tk.Button(row, text="现在存一次", command=self.manual_snapshot, bg=t["card_alt"],
                  fg=t["fg"], relief="flat", font=("Segoe UI", 8), cursor="hand2",
                  activebackground=t["border"]).pack(side="right")

        listrow = tk.Frame(body, bg=t["card"])
        listrow.pack(fill="x", padx=8)
        sb = tk.Scrollbar(listrow)
        self.history_lb = tk.Listbox(
            listrow, height=5, yscrollcommand=sb.set, bg=t["card"], fg=t["fg"],
            selectbackground=t["card_alt"], selectforeground=t["accent"], relief="flat",
            highlightthickness=0, font=("Consolas", 9), activestyle="none",
        )
        sb.config(command=self.history_lb.yview)
        self.history_lb.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.history_summary = tk.Label(body, text="", bg=t["card"], fg=t["muted"],
                                        font=("Segoe UI", 8), anchor="w", justify="left")
        self.history_summary.pack(fill="x", padx=8, pady=(2, 6))
        self._update_history_head()

    def toggle_history(self):
        self._history_open = not self._history_open
        if self._history_open:
            self.history_body.pack(fill="x", padx=10, pady=(0, 4), after=self.history_head)
            self.render_history()
        else:
            self.history_body.pack_forget()
        self._update_history_head()

    def _update_history_head(self):
        name = self._current_repo_name()
        n = len(self.snapshots.get(name, [])) if name else 0
        arrow = "▾" if getattr(self, "_history_open", False) else "▸"
        self.history_head_lbl.config(text=f"📈 双周浏览记录 · 已存 {n} 期  {arrow}（点击展开）")

    def render_history(self):
        name = self._current_repo_name()
        rows = self.snapshots.get(name, []) if name else []
        days = RANGE_OPTIONS.get(self.range_var.get(), 0)
        sel = filter_by_range(rows, days)
        self.history_lb.delete(0, "end")
        for r in sel:
            total = int(r.get("views_total", 0) or 0)
            uniq = int(r.get("uniques_total", 0) or 0)
            idx = rows.index(r)
            prev = rows[idx - 1] if idx > 0 else None
            delta = ""
            if prev:
                pv = int(prev.get("views_total", 0) or 0)
                d = total - pv
                pct = (d / pv * 100) if pv else 0
                arrow = "↑" if d > 0 else ("↓" if d < 0 else "→")
                delta = f"   环比 {d:+d} {arrow} {pct:+.0f}%"
            self.history_lb.insert(
                "end", f"{r.get('date')}   浏览 {total:>5} · 独立 {uniq:>4}{delta}"
            )
        if not sel:
            self.history_lb.insert("end", "（该时间段暂无快照；每 14 天自动记录一次）")
        seq = stitched_daily(sel, "daily")  # 按日去重：兼容手动提前快照/抖动，同日只计一次
        if seq:
            day_counts = [b["count"] for b in seq]
            day_uniqs = [b["uniques"] for b in seq]
            peak = max(day_counts)
            peak_date = seq[day_counts.index(peak)]["date"]
            self.history_summary.config(
                text=(f"区间 {len(sel)} 期 · 去重后 {len(seq)} 天 · 浏览合计 {sum(day_counts)} · "
                      f"独立(按日) {sum(day_uniqs)} · 日均 {sum(day_counts)//len(seq)} · 峰值 {peak}（{peak_date}）")
            )
        else:
            self.history_summary.config(text="")
        self._update_history_head()

    def manual_snapshot(self):
        name = self._current_repo_name()
        data = self.all_data.get(name) if name else None
        if not data:
            self.history_summary.config(text="当前还没拉到数据，刷新成功后再存。")
            return
        status, _ = maybe_store_snapshot(name, data, force=True)
        self.snapshots = load_snapshots()
        self.render_history()
        if status == "stored":
            self.lbl_status.config(text=f"📈 已为 {name} 手动记录一条快照")
        elif status == "uptodate":
            self.lbl_status.config(text="今天已经记录过了（每日幂等）")

    def toggle_pin(self):
        self.cfg["always_on_top"] = not self.cfg.get("always_on_top", True)
        save_config(self.cfg)
        self.apply_topmost()
        self.btn_pin.config(fg=self.t["yellow"] if self.cfg["always_on_top"] else self.t["muted"])

    def on_repo_switch(self, event=None):
        self.current = self.repo_combo.current()
        self.cfg["current_repo"] = self.current
        save_config(self.cfg)
        self.render_current()

    def open_settings(self):
        dlg = tk.Toplevel(self.root)
        dlg.title("设置")
        dlg.configure(bg=self.t["bg"])
        dlg.geometry(f"{int(420 * self.dpi_scale)}x{int(420 * self.dpi_scale)}")
        dlg.transient(self.root)
        dlg.grab_set()

        tk.Label(dlg, text="仓库列表（每行一个 owner/repo）", bg=self.t["bg"], fg=self.t["fg"],
                 font=("Segoe UI", 9), anchor="w").pack(fill="x", padx=16, pady=(12, 2))
        repo_text = tk.Text(dlg, bg=self.t["card"], fg=self.t["fg"], insertbackground=self.t["fg"],
                            relief="flat", font=("Consolas", 10), height=8)
        repo_text.pack(fill="x", padx=16)
        repo_text.insert("1.0", "\n".join(self.cfg.get("repos", DEFAULT_REPOS)))

        tk.Label(dlg, text="Token (ghp_...)", bg=self.t["bg"], fg=self.t["fg"],
                 font=("Segoe UI", 9), anchor="w").pack(fill="x", padx=16, pady=(10, 2))
        token_e = tk.Entry(dlg, bg=self.t["card"], fg=self.t["fg"], insertbackground=self.t["fg"],
                           relief="flat", font=("Segoe UI", 10))
        token_e.insert(0, self.cfg.get("token", ""))
        token_e.pack(fill="x", padx=16, ipady=4)

        tk.Label(dlg, text="刷新间隔(秒)", bg=self.t["bg"], fg=self.t["fg"],
                 font=("Segoe UI", 9), anchor="w").pack(fill="x", padx=16, pady=(10, 2))
        refresh_e = tk.Entry(dlg, bg=self.t["card"], fg=self.t["fg"], insertbackground=self.t["fg"],
                             relief="flat", font=("Segoe UI", 10))
        refresh_e.insert(0, str(self.cfg.get("refresh", DEFAULT_REFRESH)))
        refresh_e.pack(fill="x", padx=16, ipady=4)

        def save():
            repos = [line.strip() for line in repo_text.get("1.0", "end").splitlines() if line.strip()]
            # 规范化：只保留 owner/repo 格式
            clean = []
            for r in repos:
                r = r.replace("https://github.com/", "").rstrip("/")
                if "/" in r:
                    clean.append(r)
            if not clean:
                clean = list(DEFAULT_REPOS)
            self.cfg["repos"] = clean
            self.cfg["token"] = token_e.get().strip()
            try:
                self.cfg["refresh"] = max(60, int(refresh_e.get()))
            except ValueError:
                self.cfg["refresh"] = DEFAULT_REFRESH
            self.cfg["current_repo"] = 0
            save_config(self.cfg)
            self.repo_combo["values"] = self.cfg["repos"]
            self.repo_combo.current(0)
            self.current = 0
            dlg.destroy()
            self.all_data = {}
            self.build_all_stars_strip()
            self.schedule_refresh(100)

        tk.Button(dlg, text="保存", command=save, bg=self.t["accent"], fg="white",
                  relief="flat", font=("Segoe UI", 10, "bold"), cursor="hand2",
                  padx=20, pady=4).pack(pady=12)

        hint = ("Token 需要 public_repo 权限（公开仓库）或 repo 权限（私有仓库）。\n"
                "配置仅保存在本机 ~/.github_traffic_monitor.json")
        tk.Label(dlg, text=hint, bg=self.t["bg"], fg=self.t["muted"],
                 font=("Segoe UI", 8), justify="left", wraplength=380).pack(fill="x", padx=16)

    # ------------------------------------------------------------- refresh
    def schedule_refresh(self, delay=0):
        if self._after_id:
            self.root.after_cancel(self._after_id)
        self._after_id = self.root.after(delay, self.refresh)

    def refresh(self):
        if self._refreshing:
            return
        self._refreshing = True
        self.btn_refresh.config(text="…")
        self.lbl_status.config(text="正在拉取数据…")

        def worker():
            data = fetch_all(self.cfg)
            self.root.after(0, lambda: self.on_data(data))

        threading.Thread(target=worker, daemon=True).start()

    def on_data(self, data):
        self._refreshing = False
        self.btn_refresh.config(text="↻")
        self.all_data = data

        # 双周快照：每 14 天自动为每个有效仓库落一条浏览量（失败静默，不影响刷新）
        try:
            for _rn, _rd in data.items():
                maybe_store_snapshot(_rn, _rd)
            self.snapshots = load_snapshots()
        except Exception:
            pass

        self.build_all_stars_strip()

        # 如果当前仓库出错且有其他仓库，自动切到第一个正常的
        repos = self.cfg.get("repos", [])
        cur_name = repos[self.current] if repos and self.current < len(repos) else None
        if cur_name and cur_name in data and "error" in data[cur_name]:
            for i, name in enumerate(repos):
                if name in data and "error" not in data[name]:
                    self.current = i
                    self.repo_combo.current(i)
                    break

        self.render_current()

        ok = sum(1 for d in data.values() if "error" not in d)
        err = sum(1 for d in data.values() if "error" in d)
        status = f"✅ {ok} 个仓库已更新"
        if err:
            status += f"  ·  ⚠ {err} 个失败"
        cur_data = data.get(repos[self.current], {}) if repos else {}
        status += f"  ·  更新于 {cur_data.get('ts', datetime.now().strftime('%H:%M:%S'))}"
        status += f"  ·  下次 {self.cfg['refresh']//60} 分钟后  ·  Traffic 每日更新"
        self.lbl_status.config(text=status)
        self.schedule_refresh(self.cfg["refresh"] * 1000)

    def build_all_stars_strip(self):
        for w in self.all_stars_frame.winfo_children():
            w.destroy()
        self.all_stars_labels = []
        t = self.t
        for i, name in enumerate(self.cfg.get("repos", [])):
            d = self.all_data.get(name, {})
            repo = d.get("repo", {}) if "error" not in d else {}
            stars = repo.get("stargazers_count")
            short = name.split("/", 1)[-1]
            is_cur = (i == self.current)
            bg = t["card_alt"] if is_cur else t["card"]
            chip = tk.Frame(self.all_stars_frame, bg=bg, highlightbackground=t["border"], highlightthickness=1,
                            cursor="hand2")
            chip.pack(side="left", padx=(0, 6))
            txt = f"{short}  "
            if stars is not None:
                txt += f"⭐{self._fmt(stars)}"
            elif "error" in d:
                txt += "⚠"
            else:
                txt += "…"
            lbl = tk.Label(chip, text=txt, bg=bg, fg=t["accent"] if is_cur else t["muted"],
                           font=("Segoe UI", 8, "bold" if is_cur else "normal"), padx=8, pady=3,
                           cursor="hand2")
            lbl.pack()
            # 点击切换
            def switch(idx=i):
                self.current = idx
                self.cfg["current_repo"] = idx
                save_config(self.cfg)
                self.repo_combo.current(idx)
                self.build_all_stars_strip()
                self.render_current()
            for w in (chip, lbl):
                w.bind("<Button-1>", lambda e, idx=i: switch(idx))

    def render_current(self):
        repos = self.cfg.get("repos", [])
        if not repos:
            return
        name = repos[min(self.current, len(repos) - 1)]
        data = self.all_data.get(name)
        if not data:
            return
        if "error" in data:
            self.lbl_status.config(text=f"❌ {name}: {data['error']}")
            return

        repo = data.get("repo", {})
        self.card_stars.config(text=self._fmt(repo.get("stargazers_count", 0)))
        self.card_watch.config(text=self._fmt(repo.get("subscribers_count", 0)))
        self.card_forks.config(text=self._fmt(repo.get("forks_count", 0)))

        views = data.get("views", {})
        clones = data.get("clones", {})
        view_buckets = views.get("views", []) if isinstance(views, dict) and not views.get("_error") else []
        clone_buckets = clones.get("clones", []) if isinstance(clones, dict) and not clones.get("_error") else []

        today_v = view_buckets[-1].get("count", 0) if view_buckets else 0
        today_u = view_buckets[-1].get("uniques", 0) if view_buckets else 0
        today_c = clone_buckets[-1].get("count", 0) if clone_buckets else 0
        self.card_views.config(text=str(today_v))
        self.card_clones.config(text=str(today_c))
        self.card_uv.config(text=str(today_u))

        self.draw_chart(view_buckets, bool(views.get("_error") if isinstance(views, dict) else False))

        total_v = views.get("count", 0) if isinstance(views, dict) and not views.get("_error") else 0
        total_u = views.get("uniques", 0) if isinstance(views, dict) and not views.get("_error") else 0
        total_c = clones.get("count", 0) if isinstance(clones, dict) and not clones.get("_error") else 0
        total_cu = clones.get("uniques", 0) if isinstance(clones, dict) and not clones.get("_error") else 0
        # 长期总计：双周快照每日桶 + 当前实时 14 天桶按日去重拼接（实时窗口与最近快照的重叠只计一次）
        snap_rows = self.snapshots.get(name, [])
        lt_v, lt_u, v_start, v_days = longterm_from_daily(list(snap_rows) + [{"daily": view_buckets}], "daily")
        lt_c, lt_cu, _, _ = longterm_from_daily(list(snap_rows) + [{"clones_daily": clone_buckets}], "clones_daily")
        if snap_rows and v_start:
            parts = [f"总计（自 {v_start}·{v_days} 天）：浏览 {self._fmt(lt_v)}  ·  克隆 {self._fmt(lt_c)}"]
        else:
            parts = [f"总计：浏览 {self._fmt(lt_v)}  ·  克隆 {self._fmt(lt_c)}（仅近 14 天，双周快照后自动累计）"]
        parts.append(f"近14天：浏览 {total_v}（{total_u} 独立）  ·  克隆 {total_c}（{total_cu} 独立）")
        if isinstance(views, dict) and views.get("_error"):
            parts.append("⚠ views 无权限" + (f"（HTTP {views.get('code')}）" if views.get('code') else ""))
        if isinstance(clones, dict) and clones.get("_error"):
            parts.append("⚠ clones 无权限" + (f"（HTTP {clones.get('code')}）" if clones.get('code') else ""))
        dl = data.get("downloads", {}) or {}
        if isinstance(dl, dict) and not dl.get("_error"):
            rc = dl.get("release_count", len(dl.get("releases") or []))
            parts.append("Release 累计下载: " + str(self._fmt(dl.get("total", 0) or 0))
                         + f"（全部 {rc} 版本）  ·  累计独立访客(按日): " + str(self._fmt(lt_u)))
            rels = dl.get("releases") or []
            if rels:
                rl = "  ·  ".join([str(r.get("tag","?")) + " " + str(self._fmt(r.get("downloads",0))) for r in rels[:3]])
                parts.append("最近 Release: " + rl)
            if snap_rows:
                parts.append("※ 独立访客为按日去重后跨日累加人次，GitHub 不提供跨天唯一人数")
        elif isinstance(dl, dict) and dl.get("_error"):
            parts.append("下载量需 public_repo 权限")
        self.lbl_summary.config(text="\n".join(parts))

        refs = data.get("referrers", [])
        if refs:
            lines = [f"{r.get('referrer','?')[:22]:<22} {r.get('count',0):>4} ({r.get('uniques',0)})"
                     for r in refs[:5]]
            self.lbl_refs.config(text="\n".join(lines))
        else:
            self.lbl_refs.config(text="（暂无数据）")

        paths = data.get("paths", [])
        if paths:
            lines = []
            for p in paths[:5]:
                pth = p.get("path", "?")
                if len(pth) > 24:
                    pth = "…" + pth[-23:]
                lines.append(f"{pth}\n  {p.get('title','')[:28]}  {p.get('count',0)}")
            self.lbl_paths.config(text="\n\n".join(lines))
        else:
            self.lbl_paths.config(text="（暂无数据）")

        # 双周快照面板跟随当前仓库刷新（展开则重列，收起只更新期数）
        if self._history_open:
            self.render_history()
        else:
            self._update_history_head()

    # --------------------------------------------------------------- chart
    def draw_chart(self, buckets, error=False):
        c = self.canvas
        c.delete("all")
        self._bars = []
        t = self.t
        c.update_idletasks()
        w = c.winfo_width() or int(400 * self.dpi_scale)
        h = int(110 * self.dpi_scale)
        pad_l, pad_r, pad_t, pad_b = 8, 8, 10, 18
        chart_w = w - pad_l - pad_r
        chart_h = h - pad_t - pad_b

        if not buckets:
            if error:
                c.create_text(w / 2, h / 2, text="流量接口无权限（token 需 public_repo / repo）",
                          fill=t["muted"], font=("Segoe UI", 9))
            else:
                c.create_text(w / 2, h / 2, text="近 14 天暂无流量数据",
                          fill=t["muted"], font=("Segoe UI", 9))
            return

        vals = [b.get("count", 0) for b in buckets]
        uniques = [b.get("uniques", 0) for b in buckets]
        max_v = max(vals) if vals else 1
        if max_v == 0:
            max_v = 1
        n = len(vals)
        gap = 2
        bar_w = (chart_w - gap * (n - 1)) / n

        c.create_line(pad_l, pad_t + chart_h, w - pad_r, pad_t + chart_h, fill=t["border"])

        today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        for i, (v, u) in enumerate(zip(vals, uniques)):
            x0 = pad_l + i * (bar_w + gap)
            x1 = x0 + bar_w
            bh = (v / max_v) * chart_h
            y0 = pad_t + chart_h - bh
            y1 = pad_t + chart_h
            is_today = buckets[i].get("timestamp", "").startswith(today_str)
            color = t["bar_today"] if is_today else t["bar"]
            c.create_rectangle(x0, y0, x1, y1, fill=color, outline="")
            if u > 0:
                uh = (u / max_v) * chart_h
                uy0 = pad_t + chart_h - uh
                c.create_rectangle(x0, uy0, x1, uy0 + 2, fill=t["yellow"], outline="")
            if i % 2 == 0 or is_today:
                ts = buckets[i].get("timestamp", "")[:10]
                c.create_text((x0 + x1) / 2, y1 + 12, text=ts[5:] if ts else "",
                              fill=t["muted"], font=("Segoe UI", 6))
            self._bars.append((x0, y0, x1, y1, buckets[i].get("timestamp", "")[:10], v, u))

    def on_chart_hover(self, event):
        for (x0, y0, x1, y1, day, v, u) in self._bars:
            if x0 <= event.x <= x1 and y0 <= event.y <= y1 + int(130 * self.dpi_scale):
                self.tooltip_lbl.config(text=f"{day}\n浏览 {v}  ·  独立 {u}")
                self.tooltip.wm_geometry(f"+{event.x_root + 12}+{event.y_root - 30}")
                self.tooltip.deiconify()
                return
        self.hide_tooltip()

    def hide_tooltip(self):
        self.tooltip.withdraw()

    # --------------------------------------------------------------- utils
    @staticmethod
    def _fmt(n):
        if n >= 10000:
            return f"{n/10000:.1f}w"
        if n >= 1000:
            return f"{n/1000:.1f}k"
        return str(n)


def main():
    enable_dpi_awareness()
    root = tk.Tk()
    # 按真实 DPI 设置 Tk 缩放（字体/点值自动跟随），替代旧的硬编码 1.2
    try:
        dpi = root.winfo_fpixels("1i")
        root.tk.call("tk", "scaling", dpi / 72.0)
    except Exception:
        pass
    # 让 ttk.Combobox 在深色背景下可读
    style = ttk.Style()
    try:
        style.theme_use("clam")
    except Exception:
        pass
    TrafficApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()