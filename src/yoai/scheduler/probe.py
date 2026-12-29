"""零 Token 探针先行（2026-12-30）：定时守望先用纯代码机械探测，正常直接 NO_REPLY 不唤醒模型。

只在探针真的发现异常（HTTP 非 2xx/3xx、超时、延迟超标、命中或缺失指定文本、页面正文变化）
或需要分析时才叫醒模型。探针状态（可见文本指纹）存进 ``job.state["probe_state"]`` 跨轮对比。

纯标准库实现（urllib），直连失败时若本机代理端口可达则自动回退走代理重试（国内访问 GitHub 等场景不误报）。
"""

from __future__ import annotations

import hashlib
import html
import re
import socket
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import urlsplit

MAX_PROBE_URLS = 10
DEFAULT_TIMEOUT_S = 12.0
DEFAULT_PROXY = "http://127.0.0.1:7891"
_USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) YoAiProbe/1.0"
_SCRIPT_STYLE_RE = re.compile(r"<(script|style|noscript)\b[^>]*>.*?</\1>", re.I | re.S)
_TAG_RE = re.compile(r"<[^>]+>")
_SPACE_RE = re.compile(r"\s+")
# 去掉常见每次必变的令牌/时间戳片段，降低「正文变化」误报
_VOLATILE_RE = re.compile(r"\b(csrf[-_]token|nonce|token|timestamp|_ts|t|v)=[a-zA-Z0-9%_-]{6,}")


@dataclass
class ProbeOutcome:
    triggered: bool                       # True = 叫醒模型分析；False = 零 Token 静默
    summary: str                          # 给人看的一行摘要（存 job.state["probe_last"]）
    prompt_context: str                   # 叫醒模型时附在 prompt 后面的实测事实
    next_state: dict[str, Any] = field(default_factory=dict)
    ok: bool = True


def normalize_probe_urls(raw: Any) -> list[str]:
    """把字符串（逗号/换行/空格分隔）或列表规范成 URL 列表并校验 http(s)。"""
    if isinstance(raw, str):
        parts = re.split(r"[\s,，]+", raw)
    elif isinstance(raw, (list, tuple)):
        parts = [str(x or "") for x in raw]
    else:
        parts = []
    urls: list[str] = []
    for p in parts:
        u = str(p or "").strip()
        if not u:
            continue
        scheme = urlsplit(u).scheme.lower()
        if scheme not in ("http", "https") or not urlsplit(u).netloc:
            raise ValueError(f"探针地址必须是有效的 http(s) URL：{u}")
        if u not in urls:
            urls.append(u)
        if len(urls) > MAX_PROBE_URLS:
            raise ValueError(f"纯探针最多配置 {MAX_PROBE_URLS} 个 URL")
    return urls


def build_probe_spec(urls: Any, *, max_latency_ms: int = 0,
                     expect_contains: str = "", watch_change: bool = False) -> dict[str, Any]:
    """构造并校验 job.probe 配置字典。urls 为空返回 {}。"""
    clean = normalize_probe_urls(urls)
    if not clean:
        return {}
    return {
        "urls": clean,
        "timeout_s": DEFAULT_TIMEOUT_S,
        "max_latency_ms": max(0, int(max_latency_ms or 0)),
        "expect_contains": str(expect_contains or "")[:300],
        "watch_change": bool(watch_change),
    }


def visible_text_fingerprint(body: str) -> tuple[str, str]:
    """提取可见文本（去 script/style/标签/动态令牌参数）返回 (sha256, 前600字预览)。"""
    text = _SCRIPT_STYLE_RE.sub(" ", body or "")
    text = html.unescape(_TAG_RE.sub(" ", text))
    text = _SPACE_RE.sub(" ", text).strip()
    text_norm = _VOLATILE_RE.sub(r"\1=REDACTED", text)[:20000]
    digest = hashlib.sha256(text_norm.encode("utf-8", errors="ignore")).hexdigest()
    return digest, text[:600]


def _proxy_reachable(proxy_url: str) -> bool:
    try:
        sp = urlsplit(proxy_url)
        port = int(sp.port or 7890)
        with socket.create_connection((sp.hostname or "127.0.0.1", port), timeout=0.4):
            return True
    except Exception:  # noqa: BLE001
        return False


def _http_fetch(url: str, timeout_s: float, proxy: str = "") -> tuple[int, str, str]:
    """返回 (status_code, body_text, error_str)。status=0 表示网络层异常。"""
    handlers: list[Any] = []
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    else:
        handlers.append(urllib.request.ProxyHandler({}))   # 明确绕过环境变量直连
    opener = urllib.request.build_opener(*handlers)
    req = urllib.request.Request(url, headers={
        "User-Agent": _USER_AGENT,
        "Accept": "text/html,application/json,text/plain,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.7",
    })
    try:
        with opener.open(req, timeout=timeout_s) as resp:
            raw = resp.read(128 * 1024)
            charset = resp.headers.get_content_charset() or "utf-8"
            try:
                body = raw.decode(charset, errors="replace")
            except LookupError:
                body = raw.decode("utf-8", errors="replace")
            return int(getattr(resp, "status", 200) or 200), body, ""
    except urllib.error.HTTPError as exc:
        try:
            snippet = exc.read(8192).decode("utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            snippet = ""
        return int(exc.code or 0), snippet, f"HTTP {exc.code}"
    except Exception as exc:  # noqa: BLE001
        return 0, "", f"{type(exc).__name__}: {str(exc)[:160]}"


def run_probe(spec: dict[str, Any] | None, prev_state: dict[str, Any] | None = None, *,
              fetch_fn: Callable[[str, float, str], tuple[int, str, str]] | None = None,
              proxy_fallback: str = DEFAULT_PROXY) -> ProbeOutcome:
    """执行一轮机械探针（同步函数，调用方用 asyncio.to_thread 放到线程池避免阻塞事件循环）。"""
    spec = spec or {}
    urls = normalize_probe_urls(spec.get("urls"))
    if not urls:
        return ProbeOutcome(False, "未配置探针 URL", "", prev_state or {})
    timeout_s = min(60.0, max(3.0, float(spec.get("timeout_s") or DEFAULT_TIMEOUT_S)))
    max_lat = max(0, int(spec.get("max_latency_ms") or 0))
    expect = str(spec.get("expect_contains") or "")
    forbid = str(spec.get("forbid_contains") or "")
    watch_change = bool(spec.get("watch_change"))
    prev_hashes = dict((prev_state or {}).get("hashes") or {})
    first_run = not prev_hashes and not bool((prev_state or {}).get("initialized"))

    fetcher = fetch_fn or _http_fetch
    use_proxy = bool(proxy_fallback) and _proxy_reachable(proxy_fallback) if proxy_fallback else False
    hashes: dict[str, str] = {}
    problems: list[dict[str, str]] = []
    changed: list[dict[str, str]] = []
    ok_count = 0
    max_latency_seen = 0

    for url in urls:
        t0 = time.monotonic()
        status, body, err = fetcher(url, timeout_s, "")
        lat = int((time.monotonic() - t0) * 1000)
        # 直连网络失败且本机代理可用：自动走代理重试一次，区分「真宕机」和「本地直连被墙」
        retried_proxy = False
        if status == 0 and use_proxy and not err.startswith("HTTP"):
            status, body, err = fetcher(url, timeout_s, proxy_fallback)
            lat = int((time.monotonic() - t0) * 1000)
            retried_proxy = True
        max_latency_seen = max(max_latency_seen, lat)
        reasons: list[str] = []
        if status == 0 or status >= 400:
            reasons.append(f"请求失败（HTTP {status or '连接失败'}{('，' + err) if err else ''}）")
        if status != 0 and max_lat > 0 and lat > max_lat:
            reasons.append(f"响应过慢 {lat}ms（阈值 {max_lat}ms）")
        if expect and expect not in body:
            reasons.append(f"正文未包含预期内容「{expect[:60]}」")
        if forbid and forbid in body:
            reasons.append(f"正文出现禁用内容「{forbid[:60]}」")
        fp, preview = visible_text_fingerprint(body) if body else ("", "")
        hashes[url] = fp
        if watch_change and not first_run and prev_hashes.get(url) and prev_hashes[url] != fp:
            changed.append({"url": url, "preview": preview})
        if reasons:
            problems.append({"url": url, "reason": "；".join(reasons), "preview": preview})
        elif not reasons and not (watch_change and changed and changed[-1]["url"] == url):
            ok_count += 1

    next_state = {"hashes": hashes, "initialized": True, "ts": time.time()}
    if not problems and not changed:
        return ProbeOutcome(
            False,
            f"探针正常 {ok_count}/{len(urls)} · 0 Token · 最慢 {max_latency_seen}ms",
            "", next_state, ok=True,
        )

    lines = [
        f"本轮纯 Python 探针已完成机械探测（未消耗任何模型 Token），发现 {len(problems)} 项异常、{len(changed)} 处内容变化：",
    ]
    for p in problems:
        lines.append(f"- 异常 {p['url']}：{p['reason']}" + (f"；正文开头片段：{p['preview'][:180]}" if p["preview"] else ""))
    for c in changed:
        lines.append(f"- 正文变化 {c['url']}：可见文本指纹与上次不同；当前正文开头：{c['preview'][:220]}")
    lines.append(
        "请结合以上事实做简明核实（必要时可用 web_search/web_fetch 进一步确认原因，但不要重做无意义的重复检查），"
        "给出不超过 4 行的中文告警（说明哪里出问题、可能原因、用户要不要管）。"
        "如果你判断只是页面日常动态噪音/无关紧要的波动或误报，只回复 NO_REPLY。"
    )
    return ProbeOutcome(True, f"探针异常 {len(problems)} / 变化 {len(changed)} → 已唤醒分析", "\n".join(lines), next_state, ok=False)
