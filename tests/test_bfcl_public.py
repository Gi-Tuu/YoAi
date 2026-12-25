"""bench/run_bfcl_public.py 的纯离线单测（不下载数据、不发模型请求、不依赖本地缓存）。"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from unittest.mock import patch

import pytest

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "bench" / "run_bfcl_public.py"
spec = importlib.util.spec_from_file_location("run_bfcl_public", SCRIPT_PATH)
mod = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(mod)


def test_row_to_tools_converts_dict_type_and_dot_name():
    row = {
        "function": [
            {
                "name": "math.hypot",
                "description": "hypotenuse",
                "parameters": {
                    "type": "dict",
                    "properties": {
                        "meta": {"type": "dict", "properties": {"ratio": {"type": "float"}}},
                        "x": {"type": "integer"},
                    },
                    "required": ["x"],
                },
            }
        ]
    }
    tools = mod.row_to_tools(row)
    assert len(tools) == 1
    fn = tools[0]["function"]
    assert tools[0]["type"] == "function"
    assert fn["name"] == "math_hypot"
    assert fn["parameters"]["type"] == "object"
    assert fn["parameters"]["properties"]["meta"]["type"] == "object"
    assert fn["parameters"]["properties"]["meta"]["properties"]["ratio"]["type"] == "number"
    assert fn["parameters"]["required"] == ["x"]


def test_row_to_messages_uses_shared_system_prompt():
    row = {"question": [[{"role": "user", "content": "hello"}]]}
    msgs = mod.row_to_messages(row)
    assert msgs[0] == {"role": "system", "content": mod.SYSTEM_PROMPT}
    assert msgs[1] == {"role": "user", "content": "hello"}


def test_relevance_and_irrelevance_rules_match_official():
    row = {"id": "r1", "function": [{"name": "f", "parameters": {}}]}
    ok_irr_empty, _ = mod.score_calls("live_irrelevance", row, None, [])
    ok_irr_call, _ = mod.score_calls("live_irrelevance", row, None, [("f", {})])
    assert ok_irr_empty and not ok_irr_call

    ok_rel_empty, _ = mod.score_calls("live_relevance", row, None, [])
    ok_rel_call, _ = mod.score_calls("live_relevance", row, None, [("f", {"a": 1})])
    assert not ok_rel_empty and ok_rel_call


def test_ast_score_calls_uses_official_checker_and_flags_hallucinated_exceptions():
    class FakeLang:
        PYTHON = "python"

    def fake_checker(fn_desc, mo, ground, lang, cat, model_name):
        assert cat == "simple_python"
        assert mo == [{"f": {"x": 1}}]
        return {"valid": True, "error": []}

    row = {"id": "s1", "function": [{"name": "f", "parameters": {"properties": {}}}]}
    with patch.object(mod, "get_checker", return_value=(fake_checker, FakeLang)):
        passed, errs = mod.score_calls("simple_python", row, [{"f": {"x": [1]}}], [("f", {"x": 1})])
    assert passed and errs == []

    def raising_checker(*args, **kwargs):
        raise KeyError("hallucinated function not found")

    with patch.object(mod, "get_checker", return_value=(raising_checker, FakeLang)):
        passed2, errs2 = mod.score_calls("simple_python", row, [{"f": {"x": [1]}}], [("ghost", {})])
    assert not passed2 and errs2


def test_summarize_excludes_infra_failed_from_denominator():
    details = [
        {"mode": "raw", "category": "simple_python", "pass": True, "infra_failed": False, "total_tokens": 100, "model_requests": 1},
        {"mode": "raw", "category": "simple_python", "pass": False, "infra_failed": True, "total_tokens": 0, "model_requests": 0},
        {"mode": "raw", "category": "simple_python", "pass": False, "infra_failed": False, "total_tokens": 200, "model_requests": 2},
    ]
    s = mod.summarize(details, ["simple_python"], ["raw"])
    ov = s["raw"]["overall"]
    assert ov["passed"] == 1
    assert ov["scored"] == 2
    assert ov["infra_failed"] == 1
    assert ov["accuracy"] == 0.5
    assert ov["total_model_requests"] == 3
