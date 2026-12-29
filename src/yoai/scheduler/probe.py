"""零 Token 探针先行（2026-12-30）：定时守望先用纯代码机械探测，正常直接 NO_REPLY 不唤醒模型。

只在探针真的发现异常（HTTP 非 2xx/3xx、超时、延迟超标、命中或缺失指定文本、页面正文变化、
HTTPS 证书临期、响应显著变慢）时才叫醒模型。探针状态（可见文本指纹、历史延迟样本）存进
``job.state["probe_state"]`` 跨轮对比。

纯标准库实现（urllib + ssl），直连失败时若本机代理端口可达则自动回退走代理重试。
请求头（如 Authorization）与 POST body 只用于本地探测请求，绝不写进摘要或唤醒 prompt 明文。
"""

from __future__ import annotations

import hashlib
import html
import inspect
import json
import re
import socket
import ssl
import statistics
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import urlsplit

MAX_PROBE_URLS = 10
DEFAULT_TIMEOUT_S = 12.0
DEFAULT_PROXY = "http://127.0.0.1:7891"
ALLOWED_METHODS = ("GET", "POST", "PUT", "HEAD")
MAX_HEADERS = 20
MAX_BODY_BYTES = 32 * 1024
_HEADER_KEY_RE = re.compile(r"^[A-Za-z0-9-]{1,64}$")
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


def normalize_probe_headers(raw: Any) -> dict[str, str]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("探针请求头必须是 JSON 对象（键为请求头名，值为字符串）")
    out: dict[str, str] = {}
    for k, v in raw.items():
        key = str(k or "").strip()
        val = str(v if v is not None else "").strip()
        if not key:
            continue
        if not _HEADER_KEY_RE.match(key) or "\r" in val or "\n" in val:
            raise ValueError(f"非法请求头名称或值：{key[:30]}")
        if len(val) > 1024:
            raise ValueError(f"请求头 {key} 的值过长（上限 1024 字符）")
        out[key] = val
        if len(out) > MAX_HEADERS:
            raise ValueError(f"探针请求头最多 {MAX_HEADERS} 个")
    return out


def build_probe_spec(urls: Any, *, max_latency_ms: int = 0,
                     expect_contains: str = "", forbid_contains: str = "",
                     watch_change: bool = False, method: str = "GET",
                     headers: dict[str, str] | None = None, body: str = "",
                     tls_warn_days: int = 0, slowdown_factor: float = 0.0) -> dict[str, Any]:
    """构造并校验 job.probe 配置字典。urls 为空返回 {}。

    tls_warn_days > 0：HTTPS 证书剩余不足该天数时触发（默认推荐 14，0 关闭）。
    slowdown_factor > 0：样本积累满 4 次后，耗时超过近期中位数该倍数（且 >1.5s）触发（0 关闭）。
    """
    clean = normalize_probe_urls(urls)
    if not clean:
        return {}
    m = str(method or "GET").strip().upper()
    if m not in ALLOWED_METHODS:
        raise ValueError(f"探针请求方法只支持 {', '.join(ALLOWED_METHODS)}")
    hdrs = normalize_probe_headers(headers)
    body_str = str(body or "")
    if len(body_str.encode("utf-8", errors="ignore")) > MAX_BODY_BYTES:
        raise ValueError("探针请求体不能超过 32KB")
    if m in ("POST", "PUT") and body_str and not any(k.lower() == "content-type" for k in hdrs):
        hdrs["Content-Type"] = "application/json"
    try:
        tls_days = max(0, min(365, int(tls_warn_days or 0)))
    except (TypeError, ValueError) as exc:
        raise ValueError("证书预警天数必须是整数") from exc
    try:
        slow_factor = round(max(0.0, min(50.0, float(slowdown_factor or 0.0))), 1)
    except (TypeError, ValueError) as exc:
        raise ValueError("变慢倍数必须是数字") from exc
    if slow_factor > 0 and slow_factor < 1.5:
        slow_factor = 1.5
    return {
        "urls": clean,
        "timeout_s": DEFAULT_TIMEOUT_S,
        "max_latency_ms": max(0, int(max_latency_ms or 0)),
        "expect_contains": str(expect_contains or "")[:300],
        "forbid_contains": str(forbid_contains or "")[:300],
        "watch_change": bool(watch_change),
        "method": m,
        "headers": hdrs,
        "body": body_str,
        "tls_warn_days": tls_days,
        "slowdown_factor": slow_factor,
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


def _http_fetch(url: str, timeout_s: float, proxy: str = "", *,
                method: str = "GET", headers: dict[str, str] | None = None,
                body: str = "") -> tuple[int, str, str]:
    """返回 (status_code, body_text, error_str)。status=0 表示网络层异常。"""
    handlers: list[Any] = []
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    else:
        handlers.append(urllib.request.ProxyHandler({}))   # 明确绕过环境变量直连
    opener = urllib.request.build_opener(*handlers)
    hdrs: dict[str, str] = {
        "User-Agent": _USER_AGENT,
        "Accept": "text/html,application/json,text/plain,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.7",
    }
    for k, v in (headers or {}).items():
        # 替换同名默认头（大小写不敏感）
        for existing in list(hdrs.keys()):
            if existing.lower() == k.lower():
                hdrs.pop(existing)
        hdrs[k] = v
    data = body.encode("utf-8") if (body and method in ("POST", "PUT")) else None
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with opener.open(req, timeout=timeout_s) as resp:
            raw = resp.read(128 * 1024)
            charset = resp.headers.get_content_charset() or "utf-8"
            try:
                text = raw.decode(charset, errors="replace")
            except LookupError:
                text = raw.decode("utf-8", errors="replace")
            return int(getattr(resp, "status", 200) or 200), text, ""
    except urllib.error.HTTPError as exc:
        try:
            snippet = exc.read(8192).decode("utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            snippet = ""
        return int(exc.code or 0), snippet, f"HTTP {exc.code}"
    except Exception as exc:  # noqa: BLE001
        return 0, "", f"{type(exc).__name__}: {str(exc)[:160]}"


def _tls_days_remaining(url: str, timeout_s: float = 6.0) -> int | None:
    """返回 HTTPS 证书剩余整天数（<0 表示已过期）；非 https 或连接失败返回 None。"""
    sp = urlsplit(url)
    if sp.scheme.lower() != "https" or not sp.hostname:
        return None
    port = int(sp.port or 443)
    ctx = ssl.create_default_context()
    try:
        with socket.create_connection((sp.hostname, port), timeout=timeout_s) as sock:
            with ctx.wrap_socket(sock, server_hostname=sp.hostname) as ssock:
                cert = ssock.getpeercert() or {}
                not_after = cert.get("notAfter")
                if not not_after:
                    return None
                exp_ts = ssl.cert_time_to_seconds(not_after)
                return int((exp_ts - time.time()) // 86400)
    except Exception:  # noqa: BLE001 证书过期握手失败时证书检查不影响主请求已给出的报错
        return None


def _call_fetch(fetcher: Callable[..., tuple[int, str, str]], url: str, timeout_s: float,
                proxy: str, *, method: str, headers: dict[str, str], body: str) -> tuple[int, str, str]:
    """兼容只接受 3 个位置参数的旧测试 fetch_fn，以及支持扩展 kwargs 的 fetcher。"""
    try:
        sig = inspect.signature(fetcher)
        params = sig.parameters
        accepts_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        if accepts_kw or "method" in params:
            return fetcher(url, timeout_s, proxy, method=method, headers=headers, body=body)
    except (TypeError, ValueError):
        pass
    return fetcher(url, timeout_s, proxy)


def run_probe(spec: dict[str, Any] | None, prev_state: dict[str, Any] | None = None, *,
              fetch_fn: Callable[..., tuple[int, str, str]] | None = None,
              proxy_fallback: str = DEFAULT_PROXY,
              tls_check_fn: Callable[[str], int | None] | None = None) -> ProbeOutcome:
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
    method = str(spec.get("method") or "GET").strip().upper()
    if method not in ALLOWED_METHODS:
        method = "GET"
    headers = normalize_probe_headers(spec.get("headers"))
    req_body = str(spec.get("body") or "")
    tls_warn_days = max(0, min(365, int(spec.get("tls_warn_days") or 0)))
    try:
        slow_factor = float(spec.get("slowdown_factor") or 0.0)
    except (TypeError, ValueError):
        slow_factor = 0.0

    prev_hashes = dict((prev_state or {}).get("hashes") or {})
    first_run = not prev_hashes and not bool((prev_state or {}).get("initialized"))
    prev_lat_map = (prev_state or {}).get("latencies") or {}

    fetcher = fetch_fn or _http_fetch
    tls_checker = tls_check_fn or _tls_days_remaining
    use_proxy = bool(proxy_fallback) and _proxy_reachable(proxy_fallback) if proxy_fallback else False
    hashes: dict[str, str] = {}
    latencies: dict[str, list[int]] = {}
    problems: list[dict[str, str]] = []
    changed: list[dict[str, str]] = []
    ok_count = 0
    max_latency_seen = 0

    for url in urls:
        t0 = time.monotonic()
        status, body, err = _call_fetch(fetcher, url, timeout_s, "", method=method, headers=headers, body=req_body)
        lat = int((time.monotonic() - t0) * 1000)
        retried_proxy = False
        if status == 0 and use_proxy and not err.startswith("HTTP"):
            status, body, err = _call_fetch(fetcher, url, timeout_s, proxy_fallback,
                                            method=method, headers=headers, body=req_body)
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

        # 证书临期检查（仅 HTTPS 且开启时；纯本地 ssl 握手查询不耗 Token）
        tls_note = ""
        if tls_warn_days > 0 and urlsplit(url).scheme.lower() == "https":
            days = tls_checker(url)
            if days is not None:
                tls_note = f"证书剩 {days} 天"
                if days < 0:
                    reasons.append(f"HTTPS 证书已过期 {-days} 天")
                elif days < tls_warn_days:
                    reasons.append(f"HTTPS 证书仅剩 {days} 天到期（预警阈值 {tls_warn_days} 天）")

        # 变慢基线：满 4 个正常历史样本后才启用，中位数*倍数与 1500ms 双下限防抖动误报
        hist = prev_lat_map.get(url)
        samples = [int(x) for x in hist if isinstance(x, (int, float)) and int(x) > 0][-12:] if isinstance(hist, list) else []
        median_lat = statistics.median(samples) if samples else 0.0
        slow_note = ""
        if slow_factor > 0 and samples:
            slow_note = f"近期基线中位数 {int(median_lat)}ms（样本 {len(samples)}）"
        if (slow_factor > 0 and len(samples) >= 4 and status != 0 and status < 400
                and median_lat >= 100 and lat > max(1500, slow_factor * median_lat)):
            reasons.append(f"响应明显变慢：本轮 {lat}ms，近期中位数 {int(median_lat)}ms（超 {slow_factor:g} 倍）")

        fp, preview = visible_text_fingerprint(body) if body else ("", "")
        hashes[url] = fp
        if watch_change and not first_run and prev_hashes.get(url) and prev_hashes[url] != fp:
            changed.append({"url": url, "preview": preview})
        # 基线只采纳「本轮无异常且耗时 >0ms」的正常耗时，避免故障慢响应或亚毫秒 0 值污染基线
        if not reasons:
            latencies[url] = (samples + ([lat] if lat > 0 else []))[-12:]
        elif url in prev_lat_map and isinstance(prev_lat_map[url], list):
            latencies[url] = [int(x) for x in prev_lat_map[url] if isinstance(x, (int, float)) and int(x) > 0][-12:]

        if reasons:
            extra_meta = "；".join(x for x in (slow_note, tls_note) if x)
            problems.append({
                "url": url,
                "reason": "；".join(reasons),
                "preview": preview,
                "meta": extra_meta,
            })
        elif not (watch_change and changed and changed[-1]["url"] == url):
            ok_count += 1

    next_state = {"hashes": hashes, "latencies": latencies, "initialized": True, "ts": time.time()}
    method_label = f"{method} " if method != "GET" else ""
    if not problems and not changed:
        return ProbeOutcome(
            False,
            f"探针正常 {ok_count}/{len(urls)} · 0 Token · {method_label}最慢 {max_latency_seen}ms",
            "", next_state, ok=True,
        )

    hdr_names = f"自定义请求头键：{', '.join(sorted(headers.keys()))}" if headers else "未设自定义请求头"
    lines = [
        f"本轮纯 Python 探针已完成机械探测（未消耗任何模型 Token，{hdr_names}，POST体 {len(req_body.encode('utf-8')) if req_body else 0} 字节），"
        f"发现 {len(problems)} 项异常、{len(changed)} 处内容变化：",
    ]
    for p in problems:
        meta_str = f"（{p['meta']}）" if p.get("meta") else ""
        lines.append(f"- 异常 {p['url']}：{p['reason']}{meta_str}" + (f"；正文开头片段：{p['preview'][:180]}" if p["preview"] else ""))
    for c in changed:
        lines.append(f"- 正文变化 {c['url']}：可见文本指纹与上次不同；当前正文开头：{c['preview'][:220]}")
    lines.append(
        "请结合以上事实做简明核实（必要时可用 web_search/web_fetch 进一步确认原因，但不要重做无意义的重复检查），"
        "给出不超过 4 行的中文告警（说明哪里出问题、可能原因、用户要不要管；证书临期请提醒及时续签，变慢请说明基线对比）。"
        "如果你判断只是页面日常动态噪音/无关紧要的波动或误报，只回复 NO_REPLY。"
    )
    return ProbeOutcome(True, f"探针异常 {len(problems)} / 变化 {len(changed)} → 已唤醒分析", "\n".join(lines), next_state, ok=False)
