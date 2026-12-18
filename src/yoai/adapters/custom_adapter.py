"""自定义外部智能体（OpenAI 兼容 /chat/completions）。"""

from __future__ import annotations

import time
from typing import Any

from yoai.adapters.base import AdapterResult, PeerAdapter
from yoai.models.http_base import (
    ModelHTTPError,
    ModelTransportError,
    friendly_http_error,
    post_json,
)

RETRYABLE_HTTP = frozenset({408, 425, 429, 500, 502, 503, 504, 524})


class OpenAICompatCustomAdapter(PeerAdapter):
    """用户自建的外部智能体：任意 OpenAI 兼容网关 + 模型。"""

    level = "L2"

    def __init__(
        self,
        name: str,
        *,
        base_url: str,
        api_key: str,
        model: str,
        system_prompt: str = "",
        max_tokens: int = 1024,
        timeout_s: float = 60.0,
        enabled: bool = True,
        retries: int = 1,
    ) -> None:
        super().__init__(name, enabled=enabled, timeout_s=timeout_s)
        self.base_url = base_url.rstrip("/")
        self._api_key = api_key
        self.model = model
        self.system_prompt = system_prompt
        self.max_tokens = int(max_tokens)
        self.retries = max(0, int(retries))
        self.last_status = ""

    def _endpoint(self) -> str:
        if self.base_url.endswith("/chat/completions"):
            return self.base_url
        return self.base_url + "/chat/completions"

    def available(self) -> bool:
        return bool(self.enabled and self.base_url and self._api_key and self.model)

    def capabilities(self) -> list[str]:
        return ["chat", "auto_reply", "openai_compat", f"model:{self.model}"]

    def send(self, message: str) -> AdapterResult:
        if not self.enabled:
            return AdapterResult(False, level=self.level, detail="适配器已停用")
        if not self.available():
            return AdapterResult(False, level=self.level, detail="配置不完整（缺少地址 / 密钥 / 模型）")
        messages: list[dict[str, Any]] = []
        if self.system_prompt.strip():
            messages.append({"role": "system", "content": self.system_prompt.strip()})
        messages.append({"role": "user", "content": message})
        payload = {
            "model": self.model,
            "messages": messages,
            "max_tokens": self.max_tokens,
        }
        headers = {"Authorization": f"Bearer {self._api_key}", "Accept": "application/json"}
        last_err = ""
        for attempt in range(self.retries + 1):
            try:
                data = post_json(self._endpoint(), payload, headers, self.timeout_s)
                text = ""
                usage: dict[str, Any] = {}
                if isinstance(data, dict):
                    choices = data.get("choices")
                    if isinstance(choices, list) and choices:
                        msg = choices[0].get("message") if isinstance(choices[0], dict) else None
                        if isinstance(msg, dict):
                            content = msg.get("content", "")
                            if isinstance(content, str):
                                text = content
                            elif isinstance(content, list):  # 部分网关返回分段数组
                                text = "".join(
                                    str(p.get("text", "")) for p in content if isinstance(p, dict)
                                )
                    if isinstance(data.get("usage"), dict):
                        usage = data["usage"]
                self.last_status = "ok"
                if not text.strip():
                    return AdapterResult(False, level=self.level, detail="网关返回空文本",
                                         meta={"usage": usage})
                return AdapterResult(True, text=text.strip(), level=self.level,
                                     meta={"usage": usage})
            except ModelHTTPError as exc:
                self.last_status = f"http_{exc.status}"
                last_err = friendly_http_error(exc.status, exc.message)
                if exc.status in RETRYABLE_HTTP and attempt < self.retries:
                    time.sleep(min(3.0, 0.5 * (2 ** attempt)))
                    continue
                return AdapterResult(False, level=self.level, detail=last_err,
                                     meta={"http_status": exc.status})
            except ModelTransportError as exc:
                self.last_status = "transport_error"
                last_err = f"连接失败：{exc}"
                if attempt < self.retries:
                    time.sleep(min(3.0, 0.5 * (2 ** attempt)))
                    continue
                return AdapterResult(False, level=self.level, detail=last_err)
        return AdapterResult(False, level=self.level, detail=last_err or "调用失败")