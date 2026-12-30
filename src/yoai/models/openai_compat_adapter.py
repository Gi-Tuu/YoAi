"""通用 OpenAI 兼容网关适配器（chat/completions）· L2 真接入。

类名历史：原名 SuanliAdapter（算里网关），2026-12-09 改为通用名
OpenAICompatAdapter——它本就读 Core .env 的 OPENAI_BASE_URL / API_KEY /
LLM_MODEL，与具体供应商无关；当前 .env 指向讯飞 MaaS（spark-x2.6）。
旧名 `SuanliAdapter` 作为兼容别名保留（见 suanli_adapter.py shim）。

环境来源（Core 的 .env，或 YOAI_BASE_URL/YOAI_API_KEY/YOAI_MODEL 整体覆盖）：
  OPENAI_BASE_URL = <供应商 endpoint>
  OPENAI_API_KEY = <key>
  LLM_MODEL = <模型名>
key 从 .env 读到内存后使用，不回显、不写日志、不进结果。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

from yoai.adapters.base import AdapterResult, PeerAdapter
from yoai.models.http_base import (

    ModelHTTPError,
    ModelTransportError,
    friendly_http_error,
    post_json,
    read_env_file,
    retry_delay,
)


def open_stream(req, timeout):  # noqa: ANN001 - 与 urlopen 调用签名保持一致
    """流式 HTTP 打开接缝：默认走 keep-alive 连接池；测试可 monkeypatch 本模块符号。"""
    from yoai.models import http_pool
    return http_pool.open_stream(req, timeout)


def _default_core_env() -> Path:
    """定位 Core 的 .env：环境变量优先，其次按常见相对位置探测。

    - ``YAI_CORE_ENV``：直接指定 .env 文件；
    - ``YAI_CORE_SRC``：Core 源码根目录，取其中的 .env；
    - 本仓库父目录下的 ``YAI Agent Core`` / ``yai-agent-core``：取其中的 .env。

    都不存在时返回一个不存在的占位路径，``available()`` 会如实返回 False。
    """
    explicit = os.environ.get("YAI_CORE_ENV")
    if explicit:
        return Path(explicit).expanduser()
    core_src = os.environ.get("YAI_CORE_SRC")
    if core_src:
        base = Path(core_src).expanduser()
        # 兼容两种口径：YAI_CORE_SRC=Core 根目录 → <root>/.env；
        # YAI_CORE_SRC=Core/src（本机实际口径）→ <src>/../.env。
        direct = base / ".env"
        if direct.exists():
            return direct
        parent_env = base.parent / ".env"
        if parent_env.exists():
            return parent_env
        return direct  # 都不存在时返回 direct，available() 会如实 False

    # 从 sys.path 里已注入的 Core/src 反推根目录（src 的上一层）
    for entry in sys.path:
        if not entry:
            continue
        try:
            path = Path(entry)
        except OSError:
            continue
        if (path / "yai_core").is_dir():
            candidate = path.parent / ".env"
            if candidate.exists():
                return candidate

    here = Path(__file__).resolve()
    for parent in here.parents:
        for name in ("YAI Agent Core", "yai-agent-core", "yai_agent_core"):
            candidate = parent / name / ".env"
            if candidate.exists():
                return candidate
    return Path(".env")


DEFAULT_CORE_ENV = _default_core_env()


class OpenAICompatAdapter(PeerAdapter):
    """走 OpenAI chat/completions 协议的通用网关（供应商由 .env 决定）。"""

    level = "L2"

    # 类级累计：所有实例共享（评测每题新建 adapter，进程级汇总用）。
    # 不影响任何答题行为，只做旁路统计。调用 reset_usage_stats() 可清零。
    usage_stats: dict[str, int] = {
        "calls": 0, "prompt_tokens": 0, "completion_tokens": 0,
        "total_tokens": 0, "cached_tokens": 0, "reasoning_tokens": 0,
    }

    @classmethod
    def reset_usage_stats(cls) -> None:
        cls.usage_stats = {k: 0 for k in cls.usage_stats}

    @classmethod
    def add_usage(cls, usage: dict[str, Any]) -> None:
        if not isinstance(usage, dict):
            return
        cls.usage_stats["calls"] += 1
        for k in ("prompt_tokens", "completion_tokens", "total_tokens",
                  "cached_tokens", "reasoning_tokens"):
            cls.usage_stats[k] += int(usage.get(k, 0) or 0)

    RETRYABLE_HTTP_STATUS = frozenset({408, 425, 429, 500, 502, 503, 504, 524})

    # 预算不足时不再发起注定失败的尝试/重试；保证单次调用能被 deadline 截断。
    MIN_ATTEMPT_TIMEOUT_S = 1.0
    MIN_RETRY_REMAINDER_S = 2.0

    def __init__(
        self,
        name: str = "OpenAI 兼容网关",
        *,
        env_path: str | Path = DEFAULT_CORE_ENV,
        enabled: bool = True,
        timeout_s: float | None = None,
        max_tokens: int | None = None,   # None=读 YOAI_MAX_TOKENS，默认 32000
        temperature: float | None = None,
        transport_retries: int | None = None,
        provider_config: dict[str, Any] | None = None,
    ) -> None:
        if timeout_s is None:
            try:
                timeout_s = float(os.environ.get("YOAI_MODEL_TIMEOUT", "60").strip())
            except ValueError:
                timeout_s = 60.0
        super().__init__(name, enabled=enabled, timeout_s=timeout_s)
        if transport_retries is None:
            try:
                transport_retries = int(os.environ.get("YOAI_MODEL_RETRIES", "2").strip())
            except ValueError:
                transport_retries = 2
        self.env_path = Path(env_path)
        # 多模型编排：传入 provider_config 时绑定这一份供应商档案，
        # 不再依赖共享环境变量（多供应商/故障转移时每个适配器各用各的）。
        self._provider_config = dict(provider_config) if isinstance(provider_config, dict) else None
        # max_tokens 是单次模型输出上限（含 tool_calls 的 arguments JSON）。
        # 默认 1024 会让"把整份源码写进 proj_write(content=...)"这类调用被截断：
        # JSON 参数没写完 → 解析成空 {} → 工具报"path/content 必填"（2026-11-25 实测）。
        # 默认 32000，可用 YOAI_MAX_TOKENS 覆盖。
        if max_tokens is None:
            try:
                self.max_tokens = int(os.environ.get("YOAI_MAX_TOKENS", "32000").strip())
            except ValueError:
                self.max_tokens = 32000
        else:
            self.max_tokens = max_tokens
        # None=不传该字段（保持网关默认与既有行为）；显式值用于稳定抽取实验。
        # AMBRACE extractor.py:582 用 temperature=0.1 做记忆抽取，借鉴此思路。
        self.temperature = temperature
        # transport 错误 + 限流/瞬态网关错误（429/408/5xx）按退避重试；
        # 401/402/403 等认证/额度错误绝不重试，避免放大问题。
        self.transport_retries = max(0, transport_retries)
        self.last_status = ""
        # 最近一次 send 的可观测指标（不含任何密钥）：耗时、首 token、重试次数、是否触发预算截断。
        self.last_call: dict[str, Any] = {}
        # 流式 outbox（2026-11-24）：OpenAI 兼容 SSE 增量暂存，
        # YoAiAgent.poller drain 成 delta 事件 → UI 逐字显示。
        # 网关不支持 stream 时设 YOAI_STREAM=0 回退一次性 post_json。
        self.stream = os.environ.get("YOAI_STREAM", "1") != "0"
        self.text_outbox: list[tuple[int, str]] = []
        self.thinking_outbox: list[str] = []
        self.stream_round = -1

    def _config(self) -> tuple[str, str, str]:
        if self._provider_config is not None:
            return (
                str(self._provider_config.get("base_url", "") or "").strip().rstrip("/"),
                str(self._provider_config.get("api_key", "") or "").strip(),
                str(self._provider_config.get("model", "") or "").strip(),
            )
        env = read_env_file(self.env_path)
        # 环境变量覆盖：仅当显式设置时才生效，用于评测切换网关而不改桌面默认配置。
        # 三个变量必须同时设置才整体覆盖，避免只改了 key 却用旧 base_url 的错配。
        override = (
            os.environ.get("YOAI_BASE_URL"),
            os.environ.get("YOAI_API_KEY"),
            os.environ.get("YOAI_MODEL"),
        )
        if all(override):
            base, key, model = override
            return base.rstrip("/"), key, model
        return (
            env.get("OPENAI_BASE_URL", "").rstrip("/"),
            env.get("OPENAI_API_KEY", ""),
            env.get("LLM_MODEL", ""),
        )

    def available(self) -> bool:
        if not self.enabled:
            return False
        base, key, model = self._config()
        return bool(base and key and model)

    def capabilities(self) -> list[str]:
        return ["chat", "auto_reply", "openai_compat", "usage", "tool_calls"]

    @staticmethod
    def _is_timeout_text(text: str) -> bool:
        low = str(text or "").lower()
        return any(k in low for k in ("timeout", "timed out", "超时", "deadline"))

    def _record_call(self, *, ok: bool, status: str, started: float,
                     attempts: int, timeout_s: float, ttft_ms: int | None,
                     deadline_hit: bool, stream: bool) -> dict[str, Any]:
        """记录最近一次调用的指标（无密钥），并返回快照供 meta 透传。"""
        import time as _time
        self.last_call = {
            "ok": bool(ok),
            "status": status,
            "attempts": int(attempts),
            "elapsed_ms": int(round((_time.monotonic() - started) * 1000)),
            "ttft_ms": ttft_ms,
            "timeout_s": round(float(timeout_s), 2),
            "deadline_hit": bool(deadline_hit),
            "stream": bool(stream),
        }
        return dict(self.last_call)

    def _remaining_budget(self, deadline_monotonic: float | None) -> float | None:
        if deadline_monotonic is None:
            return None
        import time as _time
        return float(deadline_monotonic) - _time.monotonic()

    def send(
        self,
        message: str,
        *,
        tools: list[dict[str, Any]] | None = None,
        messages: list[dict[str, Any]] | None = None,
        deadline_monotonic: float | None = None,
        max_tokens: int | None = None,
    ) -> AdapterResult:
        """发送。tools 为 OpenAI 形状工具 schema；messages 为完整对话（含 tool 结果）。

        messages 优先于 message —— Core 的工具循环会把 tool 结果放进历史，
        必须原样透传，模型才能基于工具结果给最终答案。

        deadline_monotonic：可选的总预算截止点（``time.monotonic()`` 口径）。
        设置后每次尝试的 socket 超时都会被剩余预算裁剪，预算不足时不再发起
        注定失败的请求或退避等待，保证单次调用不会越过任务截止时间。
        """
        import time as _time
        started = _time.monotonic()
        if not self.enabled:
            call = self._record_call(ok=False, status="disabled", started=started,
                                     attempts=0, timeout_s=self.timeout_s, ttft_ms=None,
                                     deadline_hit=False, stream=bool(self.stream))
            return AdapterResult(False, level=self.level, detail="适配器已禁用",
                                 meta={"call": call})
        base, key, model = self._config()
        if not (base and key and model):
            call = self._record_call(ok=False, status="unconfigured", started=started,
                                     attempts=0, timeout_s=self.timeout_s, ttft_ms=None,
                                     deadline_hit=False, stream=bool(self.stream))
            return AdapterResult(False, level=self.level,
                                 detail="缺少 OPENAI_BASE_URL / API_KEY / LLM_MODEL 配置",
                                 meta={"call": call})
        effective_max_tokens = self.max_tokens
        if max_tokens is not None:
            try:
                mt = int(max_tokens)
                if mt > 0:
                    effective_max_tokens = mt
            except (TypeError, ValueError):
                pass
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages if messages is not None else [{"role": "user", "content": message}],
            "max_tokens": effective_max_tokens,
        }
        if self.temperature is not None:
            payload["temperature"] = self.temperature
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        if self.stream:
            return self._send_stream(base, key, payload,
                                     deadline_monotonic=deadline_monotonic, started=started)
        data = None
        http_error: ModelHTTPError | None = None
        transport_error: ModelTransportError | None = None
        attempts = 0
        deadline_hit = False
        attempt_timeout = float(self.timeout_s)
        for attempt in range(self.transport_retries + 1):
            remaining = self._remaining_budget(deadline_monotonic)
            if remaining is not None:
                if remaining <= self.MIN_ATTEMPT_TIMEOUT_S:
                    deadline_hit = True
                    if transport_error is None and http_error is None:
                        transport_error = ModelTransportError("deadline exceeded before request")
                    break
                attempt_timeout = max(0.2, min(float(self.timeout_s), remaining))
            else:
                attempt_timeout = float(self.timeout_s)
            attempts += 1
            try:
                data = post_json(
                    base + "/chat/completions", payload,
                    {"Authorization": "Bearer " + key}, attempt_timeout,
                )
                http_error = None
                transport_error = None
                break   # 成功，跳出重试
            except ModelHTTPError as exc:
                http_error = exc
                if exc.status not in self.RETRYABLE_HTTP_STATUS or attempt >= self.transport_retries:
                    break
                delay = retry_delay(exc, attempt)
                remaining = self._remaining_budget(deadline_monotonic)
                if remaining is not None:
                    if remaining <= delay + 0.2:
                        deadline_hit = True
                        break
                    delay = min(delay, max(0.0, remaining - 0.2))
                print(f"[yoai-adapter] HTTP {exc.status} 限流/瞬态错误，第 {attempt + 1} 次重试前等待 {delay:.1f}s",
                      file=sys.stderr, flush=True)
                _time.sleep(delay)
            except ModelTransportError as exc:
                transport_error = exc
                if attempt >= self.transport_retries:
                    break
                delay = retry_delay(exc, attempt)
                remaining = self._remaining_budget(deadline_monotonic)
                if remaining is not None:
                    if remaining <= delay + self.MIN_ATTEMPT_TIMEOUT_S:
                        deadline_hit = True
                        break
                    delay = min(delay, max(0.0, remaining - self.MIN_ATTEMPT_TIMEOUT_S))
                _time.sleep(delay)
        if http_error is not None:
            self.last_status = f"http_{http_error.status}"
            call = self._record_call(ok=False, status=self.last_status, started=started,
                                     attempts=attempts, timeout_s=attempt_timeout, ttft_ms=None,
                                     deadline_hit=deadline_hit, stream=False)
            return AdapterResult(False, level=self.level,
                                 detail=friendly_http_error(http_error.status, http_error.message),
                                 meta={"http_status": http_error.status, "call": call,
                                       "attempts": attempts})
        if data is None:
            msg = str(transport_error or "")
            is_timeout = self._is_timeout_text(msg)
            self.last_status = "timeout" if is_timeout else "transport_error"
            call = self._record_call(ok=False, status=self.last_status, started=started,
                                     attempts=attempts, timeout_s=attempt_timeout, ttft_ms=None,
                                     deadline_hit=deadline_hit, stream=False)
            if is_timeout:
                if deadline_hit:
                    detail = f"模型调用超时：剩余时间预算不足（{msg or 'deadline exceeded'}）"
                else:
                    detail = f"网关连接失败：{transport_error}（已重试）"
            else:
                detail = (f"网关连接失败：{transport_error}（已重试）"
                          if transport_error else "网关连接失败")
            return AdapterResult(False, level=self.level, detail=detail,
                                 meta={"call": call, "timeout": is_timeout,
                                       "attempts": attempts, "deadline_hit": deadline_hit})

        finish_reason = ""
        _choices = data.get("choices") if isinstance(data, dict) else None
        if isinstance(_choices, list) and _choices and isinstance(_choices[0], dict):
            finish_reason = str(_choices[0].get("finish_reason") or "")
        text, usage = _extract_text(data, finish_reason=finish_reason)
        tool_calls = _extract_tool_calls(data)
        self.add_usage(usage)   # 旁路统计，不影响答题
        self.last_status = "ok"
        call = self._record_call(ok=True, status="ok", started=started,
                                 attempts=attempts, timeout_s=attempt_timeout, ttft_ms=None,
                                 deadline_hit=deadline_hit, stream=False)
        meta: dict[str, Any] = {"usage": usage, "call": call, "finish_reason": finish_reason}
        if not text and not tool_calls:
            if finish_reason == "length":
                meta["truncated_reasoning"] = True
                return AdapterResult(True, text="", level=self.level, meta=meta, tool_calls=[])
            return AdapterResult(False, level=self.level, detail="网关返回空文本", meta=meta)
        return AdapterResult(True, text=text, level=self.level, meta=meta,
                             tool_calls=tool_calls)


    def _send_stream(self, base: str, key: str, payload: dict[str, Any], *,
                     deadline_monotonic: float | None = None,
                     started: float | None = None) -> AdapterResult:
        """OpenAI 兼容 SSE 流式发送：增量推 outbox，聚合结果走既有提取逻辑。

        网关实测（讯飞 spark-x2.6）：思考模型的增量在 delta.reasoning_content，
        正式回答在 delta.content——两者都推（reasoning 进 thinking_outbox）。
        tool_calls 的 arguments 以 JSON 片段增量出现，按 index 聚合。

        重连：transport 失败按 transport_retries 指数退避重放，失败轮已推入
        outbox 的增量会回滚，避免 UI 重复显示半截回答。默认**不设总时长上限**：
        "卡住"由 socket 读超时（timeout_s，连续无增量即失败）发现；调用方显式
        传入 deadline_monotonic 时，每次尝试与退避都会受剩余预算约束。
        """
        import json as _json
        import time as _time
        import urllib.error as _urlerr
        import urllib.request as _urlreq

        started = started if started is not None else _time.monotonic()
        attempt_timeout = float(self.timeout_s)
        attempts = 0
        deadline_hit = False
        ttft_ms: int | None = None
        self.stream_round += 1
        round_id = self.stream_round
        payload = {**payload, "stream": True}
        body = _json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = _urlreq.Request(
            base + "/chat/completions", data=body,
            headers={"Content-Type": "application/json", "User-Agent": "YoAi/1.0",
                     "Authorization": "Bearer " + key},
            method="POST",
        )
        content_parts: list[str] = []
        reasoning_parts: list[str] = []
        tool_calls: dict[int, dict[str, Any]] = {}
        usage: dict[str, Any] = {}
        finish_reason = ""
        last_http_error: ModelHTTPError | None = None
        last_transport_error: Exception | None = None

        for attempt in range(self.transport_retries + 1):
            remaining = self._remaining_budget(deadline_monotonic)
            if remaining is not None:
                if remaining <= self.MIN_ATTEMPT_TIMEOUT_S:
                    deadline_hit = True
                    if last_transport_error is None and last_http_error is None:
                        last_transport_error = TimeoutError("deadline exceeded before request")
                    break
                attempt_timeout = max(0.2, min(float(self.timeout_s), remaining))
            else:
                attempt_timeout = float(self.timeout_s)
            attempts += 1
            # 每次重连整轮重放，聚合状态与 UI 增量都从零开始
            content_parts = []
            reasoning_parts = []
            tool_calls = {}
            usage = {}
            finish_reason = ""
            first_delta_at: float | None = None
            outbox_mark = (len(self.text_outbox), len(self.thinking_outbox))
            try:
                with open_stream(req, attempt_timeout) as resp:
                    for raw_line in resp:
                        line = raw_line.decode("utf-8", "replace").strip()
                        if not line.startswith("data:"):
                            continue
                        data_str = line[5:].strip()
                        if data_str == "[DONE]":
                            break
                        try:
                            chunk = _json.loads(data_str)
                        except Exception:  # noqa: BLE001 - 坏块跳过，不能中断整轮
                            continue
                        if isinstance(chunk.get("usage"), dict):
                            usage = chunk["usage"]
                        choices = chunk.get("choices") or []
                        if not choices:
                            continue
                        delta = (choices[0] or {}).get("delta") or {}
                        fr = (choices[0] or {}).get("finish_reason")
                        if fr:
                            finish_reason = str(fr)
                        text = delta.get("content") or ""
                        reasoning = delta.get("reasoning_content") or ""
                        delta_calls = delta.get("tool_calls") or []
                        if (text or reasoning or delta_calls) and first_delta_at is None:
                            first_delta_at = _time.monotonic()
                        if text:
                            content_parts.append(text)
                            self.text_outbox.append((round_id, text))
                        if reasoning:
                            reasoning_parts.append(reasoning)
                            self.thinking_outbox.append(reasoning)
                        for call in delta_calls:
                            idx = int(call.get("index", 0))
                            slot = tool_calls.setdefault(idx, {
                                "id": "", "type": "function",
                                "function": {"name": "", "arguments": ""},
                            })
                            if call.get("id"):
                                slot["id"] = call["id"]
                            fn = call.get("function") or {}
                            if fn.get("name"):
                                slot["function"]["name"] = fn["name"]
                            if fn.get("arguments"):
                                slot["function"]["arguments"] += fn["arguments"]
                last_transport_error = None
                last_http_error = None
                if first_delta_at is not None:
                    ttft_ms = int(round((first_delta_at - started) * 1000))
                break
            except _urlerr.HTTPError as exc:
                # 流式 urlopen 抛的是 HTTPError，之前误当成 transport 盲目重试。
                raw = ""
                try:
                    raw = exc.read().decode("utf-8", "replace")[:200]
                except Exception:  # noqa: BLE001
                    pass
                from yoai.models.http_base import _parse_retry_after
                retry_after = _parse_retry_after(
                    exc.headers.get("Retry-After") if exc.headers else None)
                last_http_error = ModelHTTPError(exc.code, raw or f"HTTP {exc.code}",
                                                 retry_after=retry_after)
                last_transport_error = None
                del self.text_outbox[outbox_mark[0]:]
                del self.thinking_outbox[outbox_mark[1]:]
                if last_http_error.status not in self.RETRYABLE_HTTP_STATUS or attempt >= self.transport_retries:
                    break
                delay = retry_delay(last_http_error, attempt)
                remaining = self._remaining_budget(deadline_monotonic)
                if remaining is not None:
                    if remaining <= delay + 0.2:
                        deadline_hit = True
                        break
                    delay = min(delay, max(0.0, remaining - 0.2))
                _time.sleep(delay)
            except ModelHTTPError as exc:
                last_http_error = exc
                del self.text_outbox[outbox_mark[0]:]
                del self.thinking_outbox[outbox_mark[1]:]
                if exc.status not in self.RETRYABLE_HTTP_STATUS or attempt >= self.transport_retries:
                    break
                delay = retry_delay(exc, attempt)
                remaining = self._remaining_budget(deadline_monotonic)
                if remaining is not None:
                    if remaining <= delay + 0.2:
                        deadline_hit = True
                        break
                    delay = min(delay, max(0.0, remaining - 0.2))
                _time.sleep(delay)
            except (Exception,) as exc:  # noqa: BLE001 - 含 URLError/socket.timeout
                last_transport_error = exc
                del self.text_outbox[outbox_mark[0]:]
                del self.thinking_outbox[outbox_mark[1]:]
                if attempt >= self.transport_retries:
                    break
                delay = retry_delay(exc, attempt)
                remaining = self._remaining_budget(deadline_monotonic)
                if remaining is not None:
                    if remaining <= delay + self.MIN_ATTEMPT_TIMEOUT_S:
                        deadline_hit = True
                        break
                    delay = min(delay, max(0.0, remaining - self.MIN_ATTEMPT_TIMEOUT_S))
                _time.sleep(delay)

        if last_http_error is not None:
            self.last_status = f"http_{last_http_error.status}"
            call = self._record_call(ok=False, status=self.last_status, started=started,
                                     attempts=attempts, timeout_s=attempt_timeout, ttft_ms=None,
                                     deadline_hit=deadline_hit, stream=True)
            return AdapterResult(False, level=self.level,
                                 detail=friendly_http_error(last_http_error.status,
                                                            last_http_error.message),
                                 meta={"http_status": last_http_error.status, "call": call,
                                       "attempts": attempts})
        if last_transport_error is not None:
            msg = f"{type(last_transport_error).__name__}: {last_transport_error}"
            is_timeout = self._is_timeout_text(msg)
            self.last_status = "timeout" if is_timeout else "transport_error"
            call = self._record_call(ok=False, status=self.last_status, started=started,
                                     attempts=attempts, timeout_s=attempt_timeout, ttft_ms=None,
                                     deadline_hit=deadline_hit, stream=True)
            if is_timeout:
                detail = (f"模型调用超时：剩余时间预算不足（{msg}）" if deadline_hit
                          else f"网关连接失败：{msg}（已重试）")
            elif self.transport_retries:
                detail = f"网关连接失败：{msg}（已重试）"
            else:
                detail = f"网关连接失败：{msg}"
            return AdapterResult(False, level=self.level, detail=detail,
                                 meta={"call": call, "timeout": is_timeout,
                                       "attempts": attempts, "deadline_hit": deadline_hit})

        # 聚合：正常 finish 且 content 为空时才降级用 reasoning_content（兼容 deepseek 思考模型）；
        # 但 finish_reason == "length"（思考撞 max_tokens 截断）时，半截 reasoning 绝不是最终答复，
        # 绝不冒充正文（否则 Gateway 会把思考草稿当正式回复交给用户且跳过重试）。
        body_text = "".join(content_parts).strip()
        full_text = body_text or ("" if finish_reason == "length" else "".join(reasoning_parts).strip())
        calls = flatten_stream_tool_calls(tool_calls)
        usage_norm = _normalize_usage(usage)
        self.add_usage(usage_norm)
        self.last_status = "ok"
        meta: dict[str, Any] = {"usage": usage_norm, "finish_reason": finish_reason}
        if finish_reason == "length" and not body_text and not calls:
            meta["truncated_reasoning"] = True
        if not full_text and not calls:
            if finish_reason == "length":
                call = self._record_call(ok=True, status="ok", started=started,
                                         attempts=attempts, timeout_s=attempt_timeout, ttft_ms=ttft_ms,
                                         deadline_hit=deadline_hit, stream=True)
                meta["call"] = call
                return AdapterResult(True, text="", level=self.level, meta=meta, tool_calls=[])
            call = self._record_call(ok=False, status="empty", started=started,
                                     attempts=attempts, timeout_s=attempt_timeout, ttft_ms=ttft_ms,
                                     deadline_hit=deadline_hit, stream=True)
            meta["call"] = call
            return AdapterResult(False, level=self.level, detail="网关返回空文本", meta=meta)
        call = self._record_call(ok=True, status="ok", started=started,
                                 attempts=attempts, timeout_s=attempt_timeout, ttft_ms=ttft_ms,
                                 deadline_hit=deadline_hit, stream=True)
        meta["call"] = call
        return AdapterResult(True, text=full_text, level=self.level,
                             meta=meta, tool_calls=calls)

    def drain_text(self) -> list[tuple[int, str]]:
        """取走并清空流式文本增量 [(round, delta), ...]（UI 逐字显示用）。"""
        items = list(self.text_outbox)
        self.text_outbox.clear()
        return items

    def drain_thinking(self) -> list[str]:
        """取走并清空流式思考增量（reasoning_content）。"""
        items = list(self.thinking_outbox)
        self.thinking_outbox.clear()
        return items


def _extract_text(data: dict[str, Any], *, finish_reason: str = "") -> tuple[str, dict[str, Any]]:
    choices = data.get("choices", []) if isinstance(data, dict) else []
    if not finish_reason and choices and isinstance(choices[0], dict):
        finish_reason = str(choices[0].get("finish_reason") or "")
    text = ""
    if choices and isinstance(choices[0], dict):
        msg = choices[0].get("message", {})
        if isinstance(msg, dict):
            content = msg.get("content", "")
            text = content if isinstance(content, str) else ""
            if not text.strip() and finish_reason != "length":
                # 思考模型（deepseek-v4.1-flash 等）有时把 content 留成 None，
                # 把最终回答写进 reasoning_content。此时若直接判"空文本"会白丢一轮。
                # 仅在正式 content 缺失时降级到 reasoning，有 content 绝不取思考过程。
                reasoning = msg.get("reasoning_content", "")
                if isinstance(reasoning, str) and reasoning.strip():
                    text = reasoning.strip()
    usage = _normalize_usage(data.get("usage", {})) if isinstance(data, dict) else _normalize_usage({})
    return text.strip(), usage


def _normalize_usage(usage_raw: Any) -> dict[str, Any]:
    """统一归一化流式与非流式 usage：补缓存命中与思考 token，并区分“未上报”与“0”。

    - cached_reported：上游明确给了 prompt_tokens_details.cached_tokens / cached_tokens /
      DeepSeek prompt_cache_hit_tokens 才为 True；为 True 时 cached_tokens 才是真实值（可能为 0）。
    - reasoning_reported：同理区分 reasoning_tokens 是否真实返回。
    附加字段不影响既有只读 prompt_tokens/completion_tokens/total_tokens/cached_tokens 的消费方。
    """
    if not isinstance(usage_raw, dict) or not usage_raw:
        return {
            "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0,
            "cached_tokens": 0, "cached_reported": False,
            "reasoning_tokens": 0, "reasoning_reported": False,
        }
    from yoai.models.call_ledger import extract_usage_details
    info = extract_usage_details(usage_raw)
    return {
        "prompt_tokens": info["prompt_tokens"],
        "completion_tokens": info["completion_tokens"],
        "total_tokens": info["total_tokens"],
        "cached_tokens": int(info["cached_tokens"] or 0) if info["cached_reported"] else 0,
        "cached_reported": bool(info["cached_reported"]),
        "reasoning_tokens": int(info["reasoning_tokens"] or 0) if info["reasoning_reported"] else 0,
        "reasoning_reported": bool(info["reasoning_reported"]),
    }


def _repair_truncated_json(raw: str) -> dict[str, Any] | None:
    """尽力修复被 max_tokens 截断的 tool_calls arguments JSON。

    常见截断：字符串值写到一半断掉、缺结尾引号/括号。逐位回退补齐 " / } / ]，
    解析成功则返回 dict；实在救不回返回 None（由调用方带 _parse_error 明示）。
    """
    s = raw.strip()
    if not s.startswith("{"):
        return None
    candidates = [s]
    # 截断常见形态：缺右引号 / 缺右括号 / 两者都缺，以及尾部逗号
    for suffix in ('"', '}', '"]', '"}', '"}]', '}]', '",', '"}'):
        candidates.append(s + suffix)
    # 逐步去掉不完整的尾部键值片段再补括号
    for cut in range(1, min(40, len(s)) + 1):
        head = s[:-cut].rstrip().rstrip(",")
        for suffix in ('"', '"}', '}', '"}]', ']}'):
            candidates.append(head + suffix)
    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
        except (ValueError, TypeError):
            continue
        if isinstance(parsed, dict) and parsed:
            # 空 dict 不算"修复成功"——那等于参数全丢，正是要避免的静默失败
            return parsed
    return None


def flatten_stream_tool_calls(raw_calls: dict[int, dict[str, Any]]) -> list[dict[str, Any]]:
    """流式 SSE 聚合结果与 GatewayModelProvider 期望对齐（扁平 name/arguments）。

    OpenAI 增量格式是 {"function":{"name":..,"arguments":"<json>"}}；
    GatewayModelProvider 读 tc["name"]/tc["arguments"]，不扁平化会被静默丢弃——
    这正是"模型决定调工具但工具从不执行"的根因。
    """
    out: list[dict[str, Any]] = []
    for idx in sorted(raw_calls):
        slot = raw_calls[idx]
        fn = slot.get("function") or {}
        arguments = fn.get("arguments")
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments)
            except (ValueError, TypeError):
                # 关键：不能静默变成 {}——那会让工具报"必填参数缺失"，
                # 模型误判为"参数注入问题"并放弃（2026-11-25 实测）。
                # 尽力修复被截断的 JSON（补引号/括号），实在不行把原始片段
                # 放进 _parse_error 让调用方/模型看到真实原因。
                repaired = _repair_truncated_json(arguments)
                if repaired is not None:
                    arguments = repaired
                else:
                    arguments = {"_parse_error": (
                        "tool_calls arguments JSON 解析失败（疑似 max_tokens 截断）："
                        f"{arguments[:120]!r}…（原始长度 {len(arguments)}）"
                    )}
        out.append({
            "id": str(slot.get("id", "")),
            "name": str(fn.get("name", "")),
            "arguments": arguments if isinstance(arguments, dict) else {},
        })
    return out


def _extract_tool_calls(data: dict[str, Any]) -> list[dict[str, Any]]:
    """从 OpenAI chat/completions 响应解析 tool_calls。arguments 是 JSON 字符串。"""
    out: list[dict[str, Any]] = []
    choices = data.get("choices", [])
    if not choices or not isinstance(choices[0], dict):
        return out
    msg = choices[0].get("message", {})
    if not isinstance(msg, dict):
        return out
    for call in msg.get("tool_calls", []) or []:
        if not isinstance(call, dict):
            continue
        fn = call.get("function", {})
        if not isinstance(fn, dict) or not fn.get("name"):
            continue
        args = fn.get("arguments", "{}")
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except (ValueError, TypeError):
                repaired = _repair_truncated_json(args)
                args = repaired if repaired is not None else {
                    "_parse_error": (
                        "tool_calls arguments JSON 解析失败（疑似 max_tokens 截断）："
                        f"{args[:120]!r}…（原始长度 {len(args)}）"
                    )
                }
        if not isinstance(args, dict):
            args = {
                "_parse_error": (
                    f"tool_calls arguments 不是 JSON 对象而是 {type(args).__name__}，"
                    "请按函数参数 schema 重新输出 JSON 对象参数"
                )
            }
        out.append({
            "id": str(call.get("id", "")),
            "name": str(fn["name"]),
            "arguments": args,
        })
    return out
