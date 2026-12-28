from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from yai_core.types import ModelResponse, ToolCallRequest
from yoai.models.fail_closed import (
    FailClosedModelProvider,
    ModelGatewayError,
    parse_inline_tool_calls,
)


def test_json_inside_dots_block_parsed_and_whitelist_enforced():
    raw = '<dots_function_call>{"name": "memory_query", "arguments": {"mode": "related", "topic": "book"}}</dots_function_call>'
    cleaned, calls = parse_inline_tool_calls(raw, {'memory_query'})
    assert len(calls) == 1 and calls[0].name == 'memory_query'
    assert calls[0].arguments['topic'] == 'book'
    assert 'dots_function_call' not in cleaned and 'memory_query' not in cleaned

    _, blocked = parse_inline_tool_calls(raw, {'other_tool'})
    assert blocked == []


class _AsyncFake:
    def __init__(self, seq):
        self.seq = list(seq)
        self.last_error = None
        self.calls = 0

    async def achat(self, messages, tools=None, tier='standard'):
        self.calls += 1
        item = self.seq.pop(0)
        return item


def _schemas():
    return [{'type': 'function', 'function': {'name': 'memory_query'}}]


def test_broken_allowed_markup_reasked_and_recovers():
    bad = ModelResponse(
        content='<dots_function_call><invoke name="memory_query">broken_unclosed',
        tool_calls=[],
    )
    good = ModelResponse(
        content='',
        tool_calls=[ToolCallRequest(id='t1', name='memory_query', arguments={'mode': 'related', 'topic': 'book'})],
    )
    target = _AsyncFake([bad, good])
    prov = FailClosedModelProvider(target)
    out = asyncio.run(prov.achat([{'role': 'user', 'content': 'q'}], tools=_schemas()))
    assert target.calls == 2
    assert len(out.tool_calls) == 1 and out.tool_calls[0].name == 'memory_query'


def test_broken_allowed_markup_persistent_failure_raises():
    bad1 = ModelResponse(content='<dots_function_call><invoke name="memory_query">oops', tool_calls=[])
    bad2 = ModelResponse(content='<dots_function_call><invoke name="memory_query">oops2', tool_calls=[])
    target = _AsyncFake([bad1, bad2])
    prov = FailClosedModelProvider(target)
    with pytest.raises(ModelGatewayError):
        asyncio.run(prov.achat([{'role': 'user', 'content': 'q'}], tools=_schemas()))


def test_non_whitelist_markup_never_reasked_or_executed():
    evil = ModelResponse(
        content='<dots_function_call><invoke name="evil_tool">payload</invoke></dots_function_call>',
        tool_calls=[],
    )
    target = _AsyncFake([evil])
    prov = FailClosedModelProvider(target)
    out = asyncio.run(prov.achat([{'role': 'user', 'content': 'q'}], tools=_schemas()))
    assert target.calls == 1
    assert out.tool_calls == []
    assert 'evil_tool' not in out.content and 'dots_function_call' not in out.content


def test_unclosed_markup_with_prefix_text_still_reasked():
    bad = ModelResponse(content='让我查一下：<dots_function_call><invoke name="memory_query">', tool_calls=[])
    good = ModelResponse(content='Becoming Nicole', tool_calls=[])
    target = _AsyncFake([bad, good])
    prov = FailClosedModelProvider(target)
    out = asyncio.run(prov.achat([{'role': 'user', 'content': 'q'}], tools=_schemas()))
    assert target.calls == 2
    assert out.content == 'Becoming Nicole' and '让我查一下' not in out.content

