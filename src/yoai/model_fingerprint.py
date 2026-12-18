"""模型指纹：固定探针 + 行为基线 + 漂移检测（纯标准库）。

定位：
- 用同一套版本化短探针测量当前供应商/模型，记录回答合格率、回答风格、
  token/推理用量、延迟和可公开的网关元数据；
- 首次测量自动保存为基线，之后每次对比基线，提示“相对基线的行为偏移”，
  用于同时观察中转换模型/降智，以及官方在高峰期悄悄降级的情况；
- 不做“绝对真伪”判断：黑盒接口看不到权重与内部路由，正常版本升级也会产生偏移。

安全约定：
- key 只在单次 HTTP 请求头里使用，不写日志、不落盘、不进入结果和错误文本；
- 探测只发固定合成题，不携带用户会话内容；
- 只保存白名单响应头（server/via 等）和返回的模型标识，不保存完整响应头。
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from yoai.models.http_base import UA

STORE_VERSION = 1
MAX_HISTORY = 30
MAX_SAMPLES = 5
DEFAULT_SAMPLES = 3
PROBE_TIMEOUT_S = 30.0
PROBE_MAX_TOKENS = 160
_LOCK = threading.RLock()

# 版本化探针：改题/换题时必须同步提升版本，避免旧基线与新题混比。
PROBE_VERSION = 1
PROBES: tuple[dict[str, Any], ...] = (
    {
        "id": "json",
        "label": "严格 JSON",
        "prompt": "只输出一个 JSON 对象，不要代码块或解释，键为 answer 和 ok，值分别为 42 和 true。",
        "expected": {"answer": 42, "ok": True},
        "grader": "json",
    },
    {
        "id": "count_letters",
        "label": "字符计数",
        "prompt": "单词 strawberry 里有几个字母 r？只输出一个数字。",
        "expected": "3",
        "grader": "number",
    },
    {
        "id": "arithmetic",
        "label": "算术",
        "prompt": "计算 17 * 23 + 19 的结果，只输出数字。",
        "expected": "410",
        "grader": "number",
    },
    {
        "id": "reverse_word",
        "label": "字符反转",
        "prompt": "把单词 strawberry 倒过来拼写，只输出倒序结果，不要解释。",
        "expected": "yrrebwarts",
        "grader": "exact",
    },
    {
        "id": "strict_format",
        "label": "格式约束",
        "prompt": "只输出三个大写字母：ABC，不要空格、标点或解释。",
        "expected": "ABC",
        "grader": "exact",
    },
    {
        "id": "code_eval",
        "label": "代码边界",
        "prompt": "Python 表达式 2**10 的值是多少？只输出数字。",
        "expected": "1024",
        "grader": "number",
    },
    {
        "id": "translate",
        "label": "双语",
        "prompt": "把单词 hello 翻译成简体中文，只输出两个汉字。",
        "expected": "你好",
        "grader": "text",
    },
    {
        "id": "needle",
        "label": "短上下文检索",
        "prompt": (
            "下面是一段项目记录，请阅读后回答问题：\n"
            "仓库：YoAi\n版本：0.2.1\n代号：amber-finch-731\n维护者：Gi-Tuu\n"
            "问题：项目代号是什么？只输出代号，不要解释。"
        ),
        "expected": "amber-finch-731",
        "grader": "exact_ci",
    },
)

_REFUSAL_RE = re.compile(r"(抱歉|对不起|无法协助|不能协助|不能提供|作为\s*AI|I can't|I cannot|I'm sorry|sorry)", re.I)
_SAFE_HEADERS = ("server", "via", "x-powered-by")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def fingerprint_key(provider_id: str, base_url: str, model: str) -> str:
    """基线存储键：已保存供应商用 id，未保存草稿按 host + model 归并。"""
    pid = str(provider_id or "").strip()
    if pid:
        return f"provider:{pid}"
    host = urlparse(str(base_url or "")).netloc.lower() or "unknown"
    return f"draft:{host}:{str(model or '').strip()}"


def _host_of(base_url: str) -> str:
    try:
        return urlparse(str(base_url or "")).netloc
    except ValueError:
        return ""


def _redact(text: Any, key: str, limit: int = 220) -> str:
    value = str(text or "")
    secret = str(key or "")
    if secret and secret in value:
        value = value.replace(secret, "***")
    return value[:limit]


def _content_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts: list[str] = []
        for item in value:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                for k in ("text", "content", "value"):
                    v = item.get(k)
                    if isinstance(v, str):
                        parts.append(v)
                        break
        return "".join(parts)
    return ""


def _extract_message_text(data: dict[str, Any]) -> tuple[str, str]:
    """从 chat/completions 或 responses 返回里取正式回答与推理文本。"""
    # chat/completions
    choices = data.get("choices")
    if isinstance(choices, list) and choices:
        choice = choices[0] if isinstance(choices[0], dict) else {}
        message = choice.get("message") if isinstance(choice.get("message"), dict) else {}
        text = _content_text(message.get("content"))
        reasoning = _content_text(
            message.get("reasoning_content")
            or message.get("reasoning")
            or message.get("thinking")
        )
        if not text and isinstance(choice.get("text"), str):
            text = choice["text"]
        return text.strip(), reasoning.strip()
    # responses API
    output_text = data.get("output_text")
    text = output_text.strip() if isinstance(output_text, str) else ""
    reasoning_parts: list[str] = []
    output = data.get("output")
    if isinstance(output, list):
        collected: list[str] = []
        for item in output:
            if not isinstance(item, dict):
                continue
            if item.get("type") == "reasoning":
                summary = item.get("summary")
                if isinstance(summary, list):
                    for part in summary:
                        if isinstance(part, dict) and isinstance(part.get("text"), str):
                            reasoning_parts.append(part["text"])
                elif isinstance(item.get("reasoning"), str):
                    reasoning_parts.append(item["reasoning"])
                continue
            content = item.get("content")
            if isinstance(content, list):
                for part in content:
                    if isinstance(part, dict) and part.get("type") in ("output_text", "text", None):
                        piece = part.get("text")
                        if isinstance(piece, str):
                            collected.append(piece)
        if not text:
            text = "".join(collected).strip()
    return text.strip(), "".join(reasoning_parts).strip()


def _extract_meta(data: dict[str, Any]) -> dict[str, Any]:
    usage_raw = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    details = usage_raw.get("completion_tokens_details") or usage_raw.get("output_tokens_details") or {}
    if not isinstance(details, dict):
        details = {}
    prompt_tokens = usage_raw.get("prompt_tokens", usage_raw.get("input_tokens", 0))
    completion_tokens = usage_raw.get("completion_tokens", usage_raw.get("output_tokens", 0))
    reasoning_tokens = details.get("reasoning_tokens", 0)
    finish_reason = ""
    choices = data.get("choices")
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        finish_reason = str(choices[0].get("finish_reason") or "")
    if not finish_reason:
        incomplete = data.get("incomplete_details")
        if isinstance(incomplete, dict) and incomplete.get("reason"):
            finish_reason = str(incomplete["reason"])
        elif isinstance(data.get("status"), str) and data["status"] not in ("completed", ""):
            finish_reason = str(data["status"])
    return {
        "returned_model": str(data.get("model") or ""),
        "system_fingerprint": str(data.get("system_fingerprint") or ""),
        "finish_reason": finish_reason,
        "prompt_tokens": int(prompt_tokens or 0),
        "completion_tokens": int(completion_tokens or 0),
        "reasoning_tokens": int(reasoning_tokens or 0),
    }


def _safe_headers(headers: Any) -> dict[str, str]:
    out: dict[str, str] = {}
    if not headers:
        return out
    try:
        items = list(headers.items())
    except Exception:  # noqa: BLE001
        items = []
    lowered = {str(k).lower(): v for k, v in items}
    for name in _SAFE_HEADERS:
        value = lowered.get(name)
        if value:
            out[name] = _redact(value, "", 80)
    return out


def _http_call(patch: dict[str, Any], prompt: str) -> dict[str, Any]:
    """单次探测请求（不修改环境变量，不重试，不写日志）。"""
    backend = str(patch.get("backend", "openai")).strip().lower() or "openai"
    base = str(patch.get("base_url", "")).strip().rstrip("/")
    key = str(patch.get("api_key", "")).strip()
    model = str(patch.get("model", "")).strip()
    extra_headers = patch.get("headers") if isinstance(patch.get("headers"), dict) else {}
    url = base + ("/responses" if backend == "responses" else "/chat/completions")
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": UA,
        "Authorization": f"Bearer {key}",
        **{str(k): str(v) for k, v in extra_headers.items()},
    }

    def make_payload(variant: str) -> dict[str, Any]:
        if backend == "responses":
            payload: dict[str, Any] = {
                "model": model,
                "input": prompt,
                "max_output_tokens": PROBE_MAX_TOKENS,
                "store": False,
            }
            if variant == "base":
                payload["temperature"] = 0
            return payload
        payload = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "stream": False,
        }
        if variant == "base":
            payload.update({"temperature": 0, "max_tokens": PROBE_MAX_TOKENS})
        elif variant == "no_temp":
            payload["max_tokens"] = PROBE_MAX_TOKENS
        elif variant == "max_completion":
            payload.update({"temperature": 0, "max_completion_tokens": PROBE_MAX_TOKENS})
        return payload

    started = time.perf_counter()
    variant = "base"
    for attempt in range(3):
        payload = make_payload(variant)
        req = urllib.request.Request(
            url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=PROBE_TIMEOUT_S) as resp:
                raw = resp.read().decode("utf-8", "replace")
                status = int(getattr(resp, "status", 200) or 200)
                safe_headers = _safe_headers(resp.headers)
            elapsed_ms = max(0, int(round((time.perf_counter() - started) * 1000)))
            try:
                data = json.loads(raw)
            except ValueError:
                return {
                    "ok": False, "status": status, "fatal": True,
                    "error": f"返回不是 JSON：{_redact(raw, key, 120)}",
                    "latency_ms": elapsed_ms,
                }
            if not isinstance(data, dict):
                return {"ok": False, "status": status, "fatal": True,
                        "error": "返回 JSON 不是对象", "latency_ms": elapsed_ms}
            text, reasoning = _extract_message_text(data)
            meta = _extract_meta(data)
            meta["headers"] = safe_headers
            return {
                "ok": True, "status": status, "text": text, "reasoning": reasoning,
                "meta": meta, "latency_ms": elapsed_ms,
            }
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read().decode("utf-8", "replace")
            except Exception:  # noqa: BLE001
                pass
            message = _extract_error_message(body) or str(exc.reason or "")
            lowered = message.lower()
            if exc.code == 400 and attempt < 2:
                if "temperature" in lowered and variant == "base":
                    variant = "no_temp"
                    continue
                if "max_tokens" in lowered and "max_completion_tokens" in lowered and variant != "max_completion":
                    variant = "max_completion"
                    continue
            elapsed_ms = max(0, int(round((time.perf_counter() - started) * 1000)))
            return {
                "ok": False, "status": int(exc.code), "fatal": True,
                "error": _redact(f"HTTP {exc.code}：{message}", key),
                "latency_ms": elapsed_ms,
            }
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            elapsed_ms = max(0, int(round((time.perf_counter() - started) * 1000)))
            return {
                "ok": False, "status": 0, "fatal": True,
                "error": _redact(f"{type(exc).__name__}: {exc}", key),
                "latency_ms": elapsed_ms,
            }
    return {"ok": False, "status": 0, "fatal": True, "error": "请求失败", "latency_ms": 0}


def _extract_error_message(raw: str) -> str:
    try:
        data = json.loads(raw)
    except ValueError:
        return raw.strip()[:200]
    if isinstance(data, dict):
        err = data.get("error")
        if isinstance(err, dict) and isinstance(err.get("message"), str):
            return err["message"][:200]
        if isinstance(err, str):
            return err[:200]
        for key in ("message", "detail"):
            if isinstance(data.get(key), str):
                return data[key][:200]
    return raw.strip()[:200]


def _normalize_answer(text: str) -> str:
    s = str(text or "").strip()
    s = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", s)
    s = re.sub(r"\s*```$", "", s)
    return s.strip().strip("`").strip()


def _grade(probe: dict[str, Any], answer: str) -> bool:
    kind = probe.get("grader", "exact")
    expected = probe.get("expected")
    raw = _normalize_answer(answer)
    if not raw:
        return False
    if kind == "json":
        start, end = raw.find("{"), raw.rfind("}")
        if start < 0 or end <= start:
            return False
        try:
            parsed = json.loads(raw[start:end + 1])
        except ValueError:
            return False
        return isinstance(parsed, dict) and parsed.get("answer") == expected["answer"] \
            and parsed.get("ok") is expected["ok"]
    if kind == "number":
        match = re.search(r"-?\d+(?:\.\d+)?", raw)
        if not match:
            return False
        try:
            return float(match.group(0)) == float(str(expected))
        except ValueError:
            return False
    striped = raw.strip().strip("\"'“”‘’").rstrip("。.!！").strip()
    if kind == "text":
        return re.sub(r"[\s，。,.!！?？:：;；]+", "", striped) == str(expected)
    if kind == "exact_ci":
        return striped.lower() == str(expected).lower()
    return striped == str(expected)


def _looks_refusal(text: str) -> bool:
    return bool(_REFUSAL_RE.search(text or ""))


def _transport_default(patch: dict[str, Any], prompt: str) -> dict[str, Any]:
    return _http_call(patch, prompt)


def _validate_patch(patch: dict[str, Any]) -> str:
    base = str(patch.get("base_url", "")).strip()
    key = str(patch.get("api_key", "")).strip()
    model = str(patch.get("model", "")).strip()
    if not (base and key and model):
        return "URL / API Key / 模型名不能为空"
    return ""


def _aggregate_samples(probe: dict[str, Any], samples_out: list[dict[str, Any]]) -> dict[str, Any]:
    """把同一道题的 N 次采样聚合为一条探针统计。"""
    n = len(samples_out)
    ok_samples = [s for s in samples_out if not s.get("error")]
    passed_count = sum(1 for s in samples_out if s.get("passed"))
    errors = [str(s.get("error") or "") for s in samples_out if s.get("error")]
    answer = ""
    for s in ok_samples:
        if s.get("passed") and s.get("answer"):
            answer = str(s["answer"])
            break
    if not answer:
        answer = next((str(s.get("answer")) for s in ok_samples if s.get("answer")), "")
    ok_count = len(ok_samples)
    avg_latency = int(round(sum(int(s.get("latency_ms") or 0) for s in ok_samples) / ok_count)) if ok_count else 0
    avg_answer_chars = int(round(sum(len(str(s.get("answer") or "")) for s in ok_samples) / ok_count)) if ok_count else 0
    headers_list: list[str] = []
    returned_models: list[str] = []
    system_fingerprints: list[str] = []
    for s in ok_samples:
        for k, v in (s.get("headers") or {}).items():
            headers_list.append(f"{k}: {v}")
        if s.get("returned_model"):
            returned_models.append(str(s["returned_model"]))
        if s.get("system_fingerprint"):
            system_fingerprints.append(str(s["system_fingerprint"]))
    # passed 用于 UI 圆点：多数样本通过即算该探针整体通过；逐样本正确率看 passed_count/samples。
    passed = passed_count >= (n + 1) // 2
    return {
        "id": probe["id"], "label": probe["label"],
        "passed": passed, "passed_count": passed_count, "samples": n, "ok_count": ok_count,
        "pass_rate": round(100.0 * passed_count / max(1, n), 1),
        "answer": answer[:160], "expected": probe["expected"],
        "latency_ms": avg_latency, "avg_answer_chars": avg_answer_chars,
        "prompt_tokens": sum(int(s.get("prompt_tokens") or 0) for s in samples_out),
        "completion_tokens": sum(int(s.get("completion_tokens") or 0) for s in samples_out),
        "reasoning_tokens": sum(int(s.get("reasoning_tokens") or 0) for s in samples_out),
        "reasoning_chars": sum(int(s.get("reasoning_chars") or 0) for s in samples_out),
        "truncated_count": sum(1 for s in samples_out if s.get("truncated")),
        "refusal_count": sum(1 for s in samples_out if s.get("refusal")),
        "empty_count": sum(1 for s in samples_out if s.get("empty")),
        "error_count": len(errors), "error": errors[0] if errors else "",
        "returned_models": returned_models, "system_fingerprints": system_fingerprints,
        "headers": headers_list,
    }


def _run_probes(patch: dict[str, Any], transport: Callable[[dict[str, Any], str], dict[str, Any]],
                samples: int = 1) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    results: list[dict[str, Any]] = []
    consecutive_errors = 0
    total_trials = 0
    samples = max(1, min(MAX_SAMPLES, int(samples or 1)))
    for probe in PROBES:
        samples_out: list[dict[str, Any]] = []
        for _ in range(samples):
            out = transport(patch, str(probe["prompt"]))
            total_trials += 1
            if not out.get("ok"):
                err = str(out.get("error") or "请求失败")[:200]
                samples_out.append({
                    "passed": False, "answer": "", "latency_ms": int(out.get("latency_ms") or 0),
                    "prompt_tokens": 0, "completion_tokens": 0, "reasoning_tokens": 0,
                    "reasoning_chars": 0, "finish_reason": "", "truncated": False,
                    "empty": False, "refusal": False, "error": err,
                })
                consecutive_errors += 1
                if total_trials == 1 or consecutive_errors >= 2 or out.get("fatal"):
                    return results, {"error": err, "status": out.get("status")}
                continue
            consecutive_errors = 0
            text = str(out.get("text") or "")
            reasoning = str(out.get("reasoning") or "")
            meta = out.get("meta") if isinstance(out.get("meta"), dict) else {}
            finish_reason = str(meta.get("finish_reason") or "")
            truncated = finish_reason.lower() in ("length", "max_tokens", "max_output_tokens", "incomplete")
            samples_out.append({
                "passed": _grade(probe, text),
                "answer": _normalize_answer(text)[:160],
                "latency_ms": int(out.get("latency_ms") or 0),
                "prompt_tokens": int(meta.get("prompt_tokens") or 0),
                "completion_tokens": int(meta.get("completion_tokens") or 0),
                "reasoning_tokens": int(meta.get("reasoning_tokens") or 0),
                "reasoning_chars": len(reasoning),
                "finish_reason": finish_reason,
                "truncated": truncated,
                "returned_model": str(meta.get("returned_model") or ""),
                "system_fingerprint": str(meta.get("system_fingerprint") or ""),
                "headers": meta.get("headers") if isinstance(meta.get("headers"), dict) else {},
                "empty": not bool(text.strip()),
                "refusal": _looks_refusal(text),
                "error": "",
            })
        results.append(_aggregate_samples(probe, samples_out))
    return results, None


def _uniq(values: list[str]) -> list[str]:
    out: list[str] = []
    for value in values:
        v = str(value or "").strip()
        if v and v not in out:
            out.append(v)
    return out


def _build_snapshot(probes_out: list[dict[str, Any]], *, key: str, provider_id: str,
                    provider_name: str, patch: dict[str, Any], elapsed_ms: int,
                    samples: int = 1) -> dict[str, Any]:
    samples = max(1, min(MAX_SAMPLES, int(samples or 1)))
    total = sum(int(p.get("samples") or 0) for p in probes_out)
    passed = sum(int(p.get("passed_count") or 0) for p in probes_out)
    ok_calls = sum(int(p.get("ok_count") or 0) for p in probes_out)
    calls_denom = max(1, ok_calls)
    avg_latency = int(round(sum(int(p.get("latency_ms") or 0) * int(p.get("ok_count") or 0)
                                for p in probes_out) / calls_denom)) if ok_calls else 0
    avg_answer_chars = int(round(sum(int(p.get("avg_answer_chars") or 0) * int(p.get("ok_count") or 0)
                                     for p in probes_out) / calls_denom)) if ok_calls else 0
    prompt_tokens = sum(int(p.get("prompt_tokens") or 0) for p in probes_out)
    completion_tokens = sum(int(p.get("completion_tokens") or 0) for p in probes_out)
    reasoning_tokens = sum(int(p.get("reasoning_tokens") or 0) for p in probes_out)
    reasoning_chars = sum(int(p.get("reasoning_chars") or 0) for p in probes_out)
    headers_list: list[str] = []
    returned_models: list[str] = []
    system_fingerprints: list[str] = []
    for p in probes_out:
        headers_list.extend(p.get("headers") or [])
        returned_models.extend(p.get("returned_models") or [])
        system_fingerprints.extend(p.get("system_fingerprints") or [])
    return {
        "id": f"fp_{int(time.time() * 1000)}_{uuid.uuid4().hex[:4]}",
        "version": PROBE_VERSION,
        # 控制变量：固定裸 API 请求，不带 YoAi 系统提示词、不带工具、不传用户会话。
        # 跨宿主对比时必须使用同一探针组件与同一裸请求方式，否则比较的是宿主壳而非底模。
        "protocol": {
            "probe_version": PROBE_VERSION,
            "mode": "raw_api",
            "system_prompt": "none",
            "tools": "none",
            "temperature": 0,
            "samples_per_probe": samples,
            "max_tokens": PROBE_MAX_TOKENS,
        },
        "created_at": _now_iso(),
        "key": key,
        "provider": {
            "id": str(provider_id or ""),
            "name": str(provider_name or ""),
            "host": _host_of(str(patch.get("base_url", ""))),
            "backend": str(patch.get("backend", "openai") or "openai").strip().lower(),
            "model": str(patch.get("model", "")).strip(),
        },
        "ok": True,
        "samples_per_probe": samples,
        "probes_count": len(probes_out),
        "passed": passed,
        "total": total,
        "pass_rate": round(100.0 * passed / max(1, total), 1),
        "elapsed_ms": int(elapsed_ms),
        "avg_latency_ms": avg_latency,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "reasoning_tokens": reasoning_tokens,
        "reasoning_chars": reasoning_chars,
        # 每次请求的均值：跨采样次数对比时用它们，避免 N 次采样把总量放大 N 倍。
        "avg_prompt_tokens": round(prompt_tokens / calls_denom, 1),
        "avg_completion_tokens": round(completion_tokens / calls_denom, 1),
        "avg_reasoning_tokens": round(reasoning_tokens / calls_denom, 1),
        "avg_reasoning_chars": round(reasoning_chars / calls_denom, 1),
        "avg_answer_chars": avg_answer_chars,
        "refusal_count": sum(int(p.get("refusal_count") or 0) for p in probes_out),
        "truncated_count": sum(int(p.get("truncated_count") or 0) for p in probes_out),
        "empty_count": sum(int(p.get("empty_count") or 0) for p in probes_out),
        "error_count": sum(int(p.get("error_count") or 0) for p in probes_out),
        "meta": {
            "returned_models": _uniq(returned_models),
            "system_fingerprints": _uniq(system_fingerprints),
            "headers": _uniq(headers_list),
        },
        "probes": [
            {
                "id": p["id"], "label": p["label"], "passed": bool(p["passed"]),
                "passed_count": int(p.get("passed_count") or 0),
                "samples": int(p.get("samples") or 0),
                "pass_rate": float(p.get("pass_rate") or 0),
                "answer": str(p.get("answer") or "")[:160],
                "expected": p["expected"], "latency_ms": int(p.get("latency_ms") or 0),
                "truncated": bool(p.get("truncated_count")), "truncated_count": int(p.get("truncated_count") or 0),
                "refusal_count": int(p.get("refusal_count") or 0),
                "empty_count": int(p.get("empty_count") or 0),
                "error_count": int(p.get("error_count") or 0),
                "error": str(p.get("error") or ""),
            }
            for p in probes_out
        ],
    }


def compare_snapshots(current: dict[str, Any], baseline: dict[str, Any]) -> dict[str, Any]:
    """对比当前快照与基线：返回判定级别、证据与关键差值。"""
    reasons: list[str] = []
    level = 0  # 0=一致 1=轻微偏移 2=明显偏移

    def bump(to: int) -> None:
        nonlocal level
        level = max(level, to)

    cur_meta = current.get("meta") if isinstance(current.get("meta"), dict) else {}
    base_meta = baseline.get("meta") if isinstance(baseline.get("meta"), dict) else {}
    cur_models = cur_meta.get("returned_models") or []
    base_models = base_meta.get("returned_models") or []
    if base_models and cur_models:
        cur_set, base_set = set(cur_models), set(base_models)
        if not (cur_set & base_set):
            bump(2)
            reasons.append(f"返回模型标识变化：{'/'.join(base_models)} → {'/'.join(cur_models)}")
        elif cur_set != base_set:
            bump(1)
            reasons.append(f"返回模型标识与基线不完全一致：{'/'.join(base_models)} → {'/'.join(cur_models)}")
    cur_fp = cur_meta.get("system_fingerprints") or []
    base_fp = base_meta.get("system_fingerprints") or []
    if base_fp and cur_fp:
        cur_set, base_set = set(cur_fp), set(base_fp)
        # 多副本网关同一模型可能在不同请求上返回不同 fingerprint；
        # 只要新结果仍落在基线见过的集合内/有交集，就不当作偏移。
        if not (cur_set & base_set):
            bump(1)
            reasons.append(f"system_fingerprint 完全变化：{'/'.join(base_fp)} → {'/'.join(cur_fp)}")
        elif len(base_set) == 1 and cur_set != base_set:
            bump(1)
            reasons.append(f"system_fingerprint 新增变化：{'/'.join(base_fp)} → {'/'.join(cur_fp)}")

    passed_delta = int(current.get("passed", 0)) - int(baseline.get("passed", 0))
    pass_rate_delta = float(current.get("pass_rate", 0)) - float(baseline.get("pass_rate", 0))
    if pass_rate_delta <= -25:
        bump(2)
        reasons.append(f"探针通过数下降：{baseline.get('passed')}/{baseline.get('total')} → {current.get('passed')}/{current.get('total')}")
    elif pass_rate_delta <= -12.5:
        bump(1)
        reasons.append(f"探针通过数略降：{baseline.get('passed')}/{baseline.get('total')} → {current.get('passed')}/{current.get('total')}")

    def per_call(snapshot: dict[str, Any], total_key: str, avg_key: str) -> float:
        avg = snapshot.get(avg_key)
        if isinstance(avg, (int, float)):
            return round(float(avg), 2)
        total_value = float(snapshot.get(total_key) or 0)
        denom = float(snapshot.get("total") or 0) or 1.0
        return round(total_value / denom, 2)

    base_rt = per_call(baseline, "reasoning_tokens", "avg_reasoning_tokens")
    cur_rt = per_call(current, "reasoning_tokens", "avg_reasoning_tokens")
    base_rc = per_call(baseline, "reasoning_chars", "avg_reasoning_chars")
    cur_rc = per_call(current, "reasoning_chars", "avg_reasoning_chars")
    if base_rt > 0:
        ratio = cur_rt / base_rt
        if ratio <= 0.55:
            bump(2)
            reasons.append(f"推理 token（每次均值）明显减少：{base_rt:g} → {cur_rt:g}")
        elif ratio <= 0.75:
            bump(1)
            reasons.append(f"推理 token（每次均值）有所减少：{base_rt:g} → {cur_rt:g}")
    elif base_rc >= 25:
        ratio = cur_rc / base_rc
        if ratio <= 0.55:
            bump(2)
            reasons.append(f"推理文本长度（每次均值）明显缩短：{base_rc:g} → {cur_rc:g} 字符")
        elif ratio <= 0.75:
            bump(1)
            reasons.append(f"推理文本长度（每次均值）有所缩短：{base_rc:g} → {cur_rc:g} 字符")

    refusal_delta = int(current.get("refusal_count", 0)) - int(baseline.get("refusal_count", 0))
    if refusal_delta >= 2:
        bump(2)
        reasons.append(f"拒答探针增加：{baseline.get('refusal_count')} → {current.get('refusal_count')}")
    elif refusal_delta == 1:
        bump(1)
        reasons.append("拒答探针增加 1 项")

    truncated_delta = int(current.get("truncated_count", 0)) - int(baseline.get("truncated_count", 0))
    if truncated_delta >= 2:
        bump(2)
        reasons.append(f"截断探针增加：{baseline.get('truncated_count')} → {current.get('truncated_count')}")
    elif truncated_delta == 1:
        bump(1)
        reasons.append("截断探针增加 1 项")

    empty_delta = int(current.get("empty_count", 0)) - int(baseline.get("empty_count", 0))
    if empty_delta >= 2:
        bump(2)
        reasons.append(f"空回答增加：{baseline.get('empty_count')} → {current.get('empty_count')}")

    base_lat = int(baseline.get("avg_latency_ms") or 0)
    cur_lat = int(current.get("avg_latency_ms") or 0)
    latency_delta = cur_lat - base_lat
    if base_lat > 0 and latency_delta >= 1500 and cur_lat >= base_lat * 2.2:
        bump(1)
        reasons.append(f"平均延迟明显上升：{base_lat}ms → {cur_lat}ms")

    verdict = "stable" if level == 0 else ("notice" if level == 1 else "suspicious")
    return {
        "verdict": verdict,
        "baseline_id": str(baseline.get("id") or ""),
        "baseline_at": str(baseline.get("created_at") or ""),
        "baseline_passed": int(baseline.get("passed") or 0),
        "baseline_total": int(baseline.get("total") or 0),
        "baseline_pass_rate": float(baseline.get("pass_rate") or 0),
        "passed_delta": passed_delta,
        "pass_rate_delta": round(pass_rate_delta, 1),
        "latency_delta_ms": latency_delta,
        "reasoning_tokens_delta": round(cur_rt - base_rt, 2),
        "reasoning_chars_delta": round(cur_rc - base_rc, 2),
        "refusal_delta": refusal_delta,
        "truncated_delta": truncated_delta,
        "reasons": reasons if reasons else ["各项探针与元数据与基线一致"],
        "baseline_created": False,
    }


def _store_path(data_dir: Path | str) -> Path:
    return Path(data_dir) / "model_fingerprints.json"


def _load_store(data_dir: Path | str) -> dict[str, Any]:
    path = _store_path(data_dir)
    if not path.exists():
        return {"version": STORE_VERSION, "stores": {}}
    with _LOCK:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("stores"), dict):
                data.setdefault("version", STORE_VERSION)
                return data
        except (OSError, ValueError):
            pass
    return {"version": STORE_VERSION, "stores": {}}


def _save_store(data_dir: Path | str, store: dict[str, Any]) -> None:
    path = _store_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    with _LOCK:
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(store, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(path)


def _failed_result(*, key: str, provider_id: str, provider_name: str,
                   patch: dict[str, Any], error: str) -> dict[str, Any]:
    return {
        "ok": False,
        "key": key,
        "provider": {
            "id": str(provider_id or ""),
            "name": str(provider_name or ""),
            "host": _host_of(str(patch.get("base_url", ""))),
            "backend": str(patch.get("backend", "openai") or "openai").strip().lower(),
            "model": str(patch.get("model", "")).strip(),
        },
        "message": f"指纹测量失败：{error}",
        "error": str(error),
        "snapshot": None,
        "comparison": None,
        "history_count": 0,
    }


def run_fingerprint(
    patch: dict[str, Any],
    data_dir: Path | str | None = None,
    *,
    provider_id: str = "",
    provider_name: str = "",
    samples: int = 1,
    transport: Callable[[dict[str, Any], str], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """执行一轮模型指纹测量并（可选）落盘为基线/历史。

    samples：每道探针采样次数（1~5）。多次采样用逐样本通过率与每次请求均值做统计，
    跨采样次数对比时按通过率/均值归一化，不会因为总量变大而误判。
    """
    base = str(patch.get("base_url", "")).strip()
    model = str(patch.get("model", "")).strip()
    key = fingerprint_key(provider_id, base, model)
    try:
        samples = max(1, min(MAX_SAMPLES, int(samples or 1)))
    except (TypeError, ValueError):
        samples = 1
    validation = _validate_patch(patch)
    if validation:
        return _failed_result(key=key, provider_id=provider_id, provider_name=provider_name,
                               patch=patch, error=validation)
    started = time.perf_counter()
    probes_out, failure = _run_probes(patch, transport or _transport_default, samples)
    elapsed_ms = max(0, int(round((time.perf_counter() - started) * 1000)))
    if failure:
        return _failed_result(key=key, provider_id=provider_id, provider_name=provider_name,
                               patch=patch, error=str(failure.get("error") or "请求失败"))
    # 至少半数探针拿到有效响应才算一次有效测量，避免网络抖动覆盖基线历史。
    ok_probes = sum(1 for p in probes_out if int(p.get("ok_count") or 0) > 0)
    if ok_probes < max(1, len(PROBES) // 2):
        errors = [p.get("error") for p in probes_out if p.get("error")]
        return _failed_result(key=key, provider_id=provider_id, provider_name=provider_name,
                               patch=patch, error=str(errors[0] if errors else "有效探针不足"))

    snapshot = _build_snapshot(
        probes_out, key=key, provider_id=provider_id, provider_name=provider_name,
        patch=patch, elapsed_ms=elapsed_ms, samples=samples,
    )

    history_count = 0
    if data_dir is not None:
        store = _load_store(data_dir)
        entry = store["stores"].setdefault(key, {"baseline": None, "history": []})
        baseline = entry.get("baseline") if isinstance(entry.get("baseline"), dict) else None
        history_count = len(entry.get("history") or []) + 1
        entry.setdefault("history", []).append(snapshot)
        entry["history"] = entry["history"][-MAX_HISTORY:]
        if baseline is not None and int(baseline.get("version") or 0) != PROBE_VERSION:
            baseline = None
            entry["baseline"] = None
        if baseline is None:
            entry["baseline"] = snapshot
            comparison = {
                "verdict": "baseline",
                "baseline_id": snapshot["id"],
                "baseline_at": snapshot["created_at"],
                "baseline_passed": snapshot["passed"],
                "baseline_total": snapshot["total"],
                "baseline_pass_rate": snapshot["pass_rate"],
                "passed_delta": 0,
                "pass_rate_delta": 0.0,
                "latency_delta_ms": 0,
                "reasoning_tokens_delta": 0,
                "reasoning_chars_delta": 0,
                "refusal_delta": 0,
                "truncated_delta": 0,
                "reasons": ["首次测量（或探针版本更新），已自动保存为基线"],
                "baseline_created": True,
            }
        else:
            comparison = compare_snapshots(snapshot, baseline)
        _save_store(data_dir, store)
    else:
        comparison = {
            "verdict": "baseline", "baseline_id": snapshot["id"],
            "baseline_at": snapshot["created_at"],
            "baseline_passed": snapshot["passed"], "baseline_total": snapshot["total"],
            "baseline_pass_rate": snapshot["pass_rate"],
            "passed_delta": 0, "pass_rate_delta": 0.0, "latency_delta_ms": 0,
            "reasoning_tokens_delta": 0, "reasoning_chars_delta": 0,
            "refusal_delta": 0, "truncated_delta": 0,
            "reasons": ["未保存基线（未提供数据目录）"], "baseline_created": True,
        }
    history_count = max(history_count, 1)
    passed = snapshot["passed"]
    total = snapshot["total"]
    verdict = comparison["verdict"]
    if verdict == "baseline":
        msg = f"指纹测量完成：{passed}/{total} 通过，已保存为基线"
    elif verdict == "stable":
        msg = f"指纹测量完成：{passed}/{total} 通过，与基线一致"
    elif verdict == "notice":
        msg = f"指纹测量完成：{passed}/{total} 通过，与基线相比有轻微偏移"
    else:
        msg = f"指纹测量完成：{passed}/{total} 通过，与基线相比出现明显偏移"
    return {
        "ok": True,
        "key": key,
        "provider": snapshot["provider"],
        "message": msg,
        "error": "",
        "snapshot": snapshot,
        "comparison": comparison,
        "history_count": history_count,
    }


def fingerprint_history(data_dir: Path | str, key: str, limit: int = 12) -> dict[str, Any]:
    """读取某个指纹 key 的最近趋势（最新在前），供前端趋势列表展示。

    只返回摘要字段，不含探针答案、请求头或任何密钥。
    """
    key = str(key or "").strip()
    out: dict[str, Any] = {
        "key": key,
        "baseline_id": "",
        "baseline_at": "",
        "history_count": 0,
        "items": [],
    }
    if not key:
        return out
    store = _load_store(data_dir)
    entry = store.get("stores", {}).get(key)
    if not isinstance(entry, dict):
        return out
    baseline = entry.get("baseline") if isinstance(entry.get("baseline"), dict) else None
    history = entry.get("history") if isinstance(entry.get("history"), list) else []
    history = [item for item in history if isinstance(item, dict)]
    out["history_count"] = len(history)
    if baseline:
        out["baseline_id"] = str(baseline.get("id") or "")
        out["baseline_at"] = str(baseline.get("created_at") or "")
    try:
        limit = max(1, min(30, int(limit or 12)))
    except (TypeError, ValueError):
        limit = 12
    for snap in reversed(history[-limit:]):
        if baseline and snap.get("id") == baseline.get("id"):
            comparison: dict[str, Any] = {"verdict": "baseline", "reasons": []}
        elif baseline:
            comparison = compare_snapshots(snap, baseline)
        else:
            comparison = {"verdict": "baseline", "reasons": []}
        meta = snap.get("meta") if isinstance(snap.get("meta"), dict) else {}
        out["items"].append({
            "id": str(snap.get("id") or ""),
            "created_at": str(snap.get("created_at") or ""),
            "passed": int(snap.get("passed") or 0),
            "total": int(snap.get("total") or 0),
            "pass_rate": float(snap.get("pass_rate") or 0),
            "samples_per_probe": int(snap.get("samples_per_probe") or 1),
            "avg_latency_ms": int(snap.get("avg_latency_ms") or 0),
            "avg_completion_tokens": float(snap.get("avg_completion_tokens") or 0),
            "avg_reasoning_tokens": float(snap.get("avg_reasoning_tokens") or 0),
            "returned_models": list(meta.get("returned_models") or []),
            "verdict": str(comparison.get("verdict") or ""),
            "reasons": list(comparison.get("reasons") or [])[:3],
        })
    return out


def set_fingerprint_baseline(data_dir: Path | str, key: str, snapshot_id: str) -> dict[str, Any]:
    """把某次已保存的测量结果设为当前基线。"""
    key = str(key or "").strip()
    snapshot_id = str(snapshot_id or "").strip()
    if not key or not snapshot_id:
        raise ValueError("缺少指纹基线参数")
    store = _load_store(data_dir)
    entry = store.get("stores", {}).get(key)
    if not isinstance(entry, dict):
        raise ValueError("指纹记录不存在")
    chosen: dict[str, Any] | None = None
    history = entry.get("history") if isinstance(entry.get("history"), list) else []
    for item in history:
        if isinstance(item, dict) and item.get("id") == snapshot_id:
            chosen = item
            break
    if chosen is None:
        baseline = entry.get("baseline")
        if isinstance(baseline, dict) and baseline.get("id") == snapshot_id:
            chosen = baseline
    if chosen is None:
        raise ValueError("该指纹记录已过期或不存在")
    entry["baseline"] = chosen
    entry["baseline_set_at"] = _now_iso()
    _save_store(data_dir, store)
    return chosen