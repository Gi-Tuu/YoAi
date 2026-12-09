"""向后兼容 shim：SuanliAdapter → OpenAICompatAdapter。

2026-12-09：算里免费活动结束，实际后端已换成 Core .env 里的通用 OpenAI
兼容网关（当前讯飞 MaaS / spark-x2.6）。类名去掉算里品牌，实现迁到
``openai_compat_adapter.py``；本文件只保留旧导入路径，避免破坏外部引用。

通过 sys.modules 别名把整个模块对象指向新实现——这样不仅 `SuanliAdapter`
可用，辅助函数（`flatten_stream_tool_calls` / `_extract_text` 等）和
monkeypatch 模块属性也都照旧工作，旧测试与旧代码零改动。

新代码请用 ``from yoai.models import OpenAICompatAdapter``。
"""

from __future__ import annotations

import sys

from yoai.models import openai_compat_adapter as _impl

# 类别名：同一类型，行为完全一致
_impl.SuanliAdapter = _impl.OpenAICompatAdapter
sys.modules[__name__] = _impl
