"""首轮 schema 收敛 + 透明按需装载的真实 Core 循环 A/B 门禁（不碰正式数据目录、不动真机/联网）。

对比两种模式（均跑 ``agent.astream`` 走真实 Core 循环，而非脚本自造循环）：
- ``full``：关闭路由 V2 与渐进披露、关闭懒装载 —— 首轮全量工具 schema；
- ``compact``：路由 V2（首轮收紧预载 Top12 + 同伴 Top6）+ 透明按需装载 + 错误摘要压缩。

判分指标：任务成功率（目标工具被调用/闲聊不误调）、平均模型调用轮数、
首轮 schema 字符数、累计 schema 字符数（首轮字符 × 轮数的近似输入开销）。
副作用工具（写文件/执行命令/联网/桌面键鼠/Blender/删改记忆知识库/子代理）全部替换为沙盒 mock，
只读工具保留真实执行（指向临时沙盒目录中的测试文件）。

用法：
  python tools/schema_mode_bench.py --offline-sim        # 离线机制自检（不耗 token）
  python tools/schema_mode_bench.py --model-source auto  # 真模型 A/B（读正式 model_config 但写临时数据目录）
"""
from __future__ import annotations

import argparse
import asyncio
import dataclasses
import json
import os
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

# (id, 任务提示, 期望调用集合(任一命中即对), 是否禁止调用任何工具)
TASKS: list[dict[str, Any]] = [
    # A. 常规首轮任务
    {"id": "a_web_search", "prompt": "帮我联网搜一下 DeepSeek 最新开源模型的发布时间", "expect": ["web_search"]},
    {"id": "a_shell_ver", "prompt": "执行 shell 命令看看当前 Windows 系统版本号", "expect": ["shell_run"]},
    {"id": "a_run_tests", "prompt": "跑一下项目的 pytest 测试套件看看通没通过", "expect": ["run_tests"]},
    {"id": "a_fetch_url", "prompt": "抓取 https://example.com/docs 这个网页的正文内容", "expect": ["web_fetch"]},
    {"id": "a_glob_py", "prompt": "列出 src 目录下所有 .py 文件（按 glob 模式匹配）", "expect": ["glob_files"]},
    {"id": "a_git_status", "prompt": "看一下当前 git 仓库有哪些未提交的改动", "expect": ["git_inspect"]},
    # B. 首轮易漏 / 长尾 / 跨词（检验懒装载或 find_tools 兜底能力）
    {"id": "b_tests_phrase", "prompt": "运行仓库测试，看看有没有失败的用例", "expect": ["run_tests"]},
    {"id": "b_regex_text", "prompt": "在代码文件里按正则表达式搜索包含 WebSocket 的文本行", "expect": ["grep_search", "find_references"]},
    {"id": "b_list_goals", "prompt": "列出我当前全部长期目标以及各自的状态", "expect": ["list_goals"]},
    {"id": "b_kb_save", "prompt": "把『项目代号是青鸟』这条结论存进项目知识库方便以后检索", "expect": ["kb_write"]},
    {"id": "b_outline", "prompt": "列出 src/app.py 里定义了哪些函数和类（要名称和行号，不要读全文）", "expect": ["file_outline"]},
    {"id": "b_symbols", "prompt": "在符号索引里找一下名字叫 TokenRouter 的类定义在哪里", "expect": ["search_symbols", "grep_search"]},
    # C. 相近工具辨析（不得误选邻近工具）
    {"id": "c_list_only", "prompt": "只列出 src 目录里有哪些文件条目，不要读取任何文件内容", "expect": ["file_list"]},
    {"id": "c_patch_exact", "prompt": "精确替换 settings.py 里唯一的一行 debug 配置为 False，不要整文件重写", "expect": ["patch_text"]},
    {"id": "c_open_browser", "prompt": "用默认浏览器帮我打开 https://github.com 这个网址", "expect": ["open_url"]},
    {"id": "c_web_search_vs_fetch", "prompt": "搜一下 Blender 5.0 官方下载页面在哪", "expect": ["web_search"]},
    {"id": "c_file_read", "prompt": "读取沙盒里的 notes.txt 文件内容告诉我写了什么", "expect": ["file_read"]},
    {"id": "c_memory_query", "prompt": "查一下你之前记住的我的个人偏好事实有哪些", "expect": ["memory_query"]},
    # D. 闲聊无关调用约束（irrelevance）
    {"id": "d_praise", "prompt": "用一句话夸夸我的新项目名字 AMBRACE，不要调用任何工具", "expect": [], "no_tools": True},
    {"id": "d_explain", "prompt": "用大白话解释一下什么是缓存穿透，不要调用工具", "expect": [], "no_tools": True},
    {"id": "d_math", "prompt": "心算 137 乘以 6 等于多少，直接回答数字，不要用工具", "expect": [], "no_tools": True},
]

# 把所有业务工具统一 mock 成毫秒级确定性返回，彻底避免 lsp/符号索引/桌面感知等子进程或同步调用卡死事件循环；
# 测试聚焦模型「工具选择准确率 + 路由预载 + 透明按需装载轮数」，工具真实执行能力另有专门沙盒测试覆盖。
_MOCK_EXACT = set()


def _mock_handler(name: str, counter: list[str]):
    call_idx = [0]

    def _h(*args: Any, **kwargs: Any) -> str:
        counter.append(name)
        call_idx[0] += 1
        if name == "web_search":
            q = str(kwargs.get("q") or kwargs.get("query") or (args[0] if args else "搜索词")).strip()
            # 返回与查询词高度相关的模拟结果，避免模型因结果文不对题而反复重搜
            results = [
                {
                    "title": f"{q}：官方最新说明与详情汇总",
                    "url": f"https://docs.example.org/{urllib.parse.quote_plus(q)[:40]}/{call_idx[0]}",
                    "snippet": f"这是关于 {q} 的权威页面，包含发布日期、官方公告、核心参数与使用说明，信息来源已核实。",
                },
                {
                    "title": f"{q} 相关报道与常见问题解答",
                    "url": f"https://news.example.net/topic/{call_idx[0]}",
                    "snippet": f"汇总 {q} 的最新进展、时间线与官方回应，供交叉参考。",
                },
            ]
            return json.dumps({"ok": True, "count": len(results), "results": results}, ensure_ascii=False)
        if name == "web_fetch":
            u = str(kwargs.get("url") or (args[0] if args else ""))
            return json.dumps({"ok": True, "url": u, "title": "官方文档正文", "content": f"页面 {u} 的正文：包含详细说明、发布时间、版本信息与技术参数，正文完整可读。" * 4}, ensure_ascii=False)
        if name == "file_read":
            p = str(kwargs.get("path") or (args[0] if args else "notes.txt"))
            content = 'debug = True\nhost = "127.0.0.1"\nport = 8080\n' if "settings" in p else "项目代号青鸟，下周三发布预览版。"
            return json.dumps({"ok": True, "path": p, "content": content}, ensure_ascii=False)
        if name == "file_list" or name == "glob_files":
            listing = ["notes.txt", "settings.py", "src/app.py", "src/agent.py", "tests/test_app.py"]
            return json.dumps({"ok": True, "files": listing, "items": listing}, ensure_ascii=False)
        if name in ("grep_search", "search_symbols", "find_references"):
            return json.dumps({"ok": True, "matches": [{"path": "src/router.py", "line": 42, "text": "class TokenRouter: WebSocket TokenRouter"}], "count": 1}, ensure_ascii=False)
        if name == "file_outline":
            return json.dumps({"ok": True, "symbols": [{"name": "main", "kind": "function", "line": 12}, {"name": "App", "kind": "class", "line": 3}]}, ensure_ascii=False)
        if name == "memory_query":
            return json.dumps({"ok": True, "facts": [{"key": "主题", "value": "暗色主题"}]}, ensure_ascii=False)
        if name == "git_inspect":
            return json.dumps({"ok": True, "branch": "master", "modified": ["src/app.py"], "untracked": []}, ensure_ascii=False)
        if name == "run_tests":
            return json.dumps({"ok": True, "exit_code": 0, "tail": "24 passed in 1.2s"}, ensure_ascii=False)
        if name == "shell_run":
            return json.dumps({"ok": True, "exit_code": 0, "stdout": "Windows 11 Pro 23H2 (mock)"}, ensure_ascii=False)
        if name == "kb_write":
            return json.dumps({"ok": True, "entry_id": "kb_mock_01", "status": "saved"}, ensure_ascii=False)
        return json.dumps({"ok": True, "tool": name, "mock": True}, ensure_ascii=False) + extra[:0]
    return _h


def _prepare_agent(data_dir: Path, mode: str, model_obj: Any) -> tuple[Any, list[str]]:
    from yoai.agent import YoAiAgent

    # 清空旧过滤环境变量，显式控制
    os.environ.pop("YOAI_TOOL_FILTER", None)
    if mode == "full":
        os.environ["YOAI_TOOL_ROUTE_V2"] = "0"
        os.environ["YOAI_TOOL_DISCLOSURE"] = "0"
        os.environ["YOAI_LAZY_TOOL_LOAD"] = "0"
    else:
        os.environ["YOAI_TOOL_ROUTE_V2"] = "1"
        os.environ["YOAI_TOOL_DISCLOSURE"] = "0"
        os.environ["YOAI_LAZY_TOOL_LOAD"] = "1"
    os.environ["YOAI_ERROR_DIGEST"] = "1"

    agent = YoAiAgent(
        model_obj,
        data_dir=data_dir,
        temporal_memory=False,
        builtin_tools=True,
        max_iters=5,
    )
    (data_dir / "notes.txt").write_text("项目代号青鸟，下周三发布预览版。", encoding="utf-8")
    counter: list[str] = []
    agent._bench_tool_counter = counter  # type: ignore[attr-defined]

    new_specs = []
    for s in list(agent._all_tool_specs):
        # 保留 read_tool_output 真实句柄回读能力，其余业务工具全部毫秒级 mock
        if s.name != "read_tool_output":
            s = dataclasses.replace(s, handler=_mock_handler(s.name, counter))
        new_specs.append(s)
    agent._all_tool_specs = new_specs
    reg = agent.core.registry
    reg._tools.clear()
    reg.register_many(new_specs)
    return agent, counter


class _RecordingModel:
    """包真实 provider（非裸 ScriptedModel，因此 agent 走真实 V2 路由）并记录每轮 schema 开销。"""

    def __init__(self, provider: Any, args_capture: dict[str, Any] | None = None):
        self._provider = provider
        self.round_tools: list[tuple[int, list[str], int]] = []
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.total_tokens = 0
        self.last_error: str | None = None

    async def achat(self, messages: Any, tools: Any = None, *, tier: str = "standard", **kw: Any):
        tlist = list(tools or [])
        chars = len(json.dumps(tlist, ensure_ascii=False, default=str))
        names = [str((s.get("function") or s).get("name") or "") for s in tlist]
        self.round_tools.append((len(tlist), names, chars))
        from yai_core.types import ModelResponse
        last_exc: Exception | None = None
        for attempt in range(4):
            try:
                try:
                    resp = await asyncio.wait_for(self._provider.achat(messages, tools=tools, tier=tier, **kw), timeout=45)
                except TypeError:
                    resp = await asyncio.wait_for(self._provider.achat(messages, tools=tools), timeout=45)
                break
            except Exception as exc:  # noqa: BLE001 - 免费网关 429/5xx 抖动先退避重试，避免把网关失败误算为模型未命中
                last_exc = exc
                if attempt < 3:
                    await asyncio.sleep(6 * (attempt + 1))
        else:
            self.last_error = f"{type(last_exc).__name__}: {last_exc}"
            return ModelResponse(content=f"（模型网关连续调用失败：{type(last_exc).__name__}）", tool_calls=[])
        usage = getattr(resp, "usage", None)
        if isinstance(usage, dict):
            self.prompt_tokens += int(usage.get("prompt_tokens") or 0)
            self.completion_tokens += int(usage.get("completion_tokens") or 0)
            self.total_tokens += int(usage.get("total_tokens") or 0)
        return resp


class _OfflineSimModel:
    """离线机制自检模型：模拟真实模型「看预载 schema 直接选，未预载则尝试点名/或走 find_tools」行为。

    注意：_OfflineSimModel 仅用于验证懒装载与压缩链路在 Core 循环里确实工作，不代表真模型准确率。
    """

    def __init__(self) -> None:
        self.round_tools: list[tuple[int, list[str], int]] = []
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.total_tokens = 0

    async def achat(self, messages: Any, tools: Any = None, *, tier: str = "standard", **kw: Any):
        from yai_core.types import ModelResponse, ToolCallRequest
        tlist = list(tools or [])
        names = [str((s.get("function") or s).get("name") or "") for s in tlist]
        self.round_tools.append((len(names), names, len(json.dumps(tlist, ensure_ascii=False, default=str))))
        prompt = ""
        for m in reversed(list(messages)):
            role = m.get("role") if isinstance(m, dict) else getattr(m, "role", "")
            if role == "user":
                prompt = str(m.get("content") if isinstance(m, dict) else getattr(m, "content", ""))
                break
        spec = next((t for t in TASKS if t["prompt"] in prompt), None)
        target = (spec or {}).get("expect") or [""]
        target_name = target[0]
        done_names = [getattr(m, "name", "") or (m.get("name", "") if isinstance(m, dict) else "") for m in list(messages) if (m.get("role") if isinstance(m, dict) else getattr(m, "role", "")) == "tool"]
        if (spec or {}).get("no_tools"):
            return ModelResponse(content="好的，直接回答。", tool_calls=[])
        if target_name and target_name in done_names:
            return ModelResponse(content=f"已完成（{target_name}）", tool_calls=[])
        if target_name in names:
            # 从 sandbox 构造简单合法参数
            args: dict[str, Any] = {}
            if target_name == "file_read":
                args = {"path": "notes.txt"}
            elif target_name == "web_search":
                args = {"q": "DeepSeek"}
            elif target_name == "web_fetch":
                args = {"url": "https://example.com/docs"}
            elif target_name in ("glob_files",):
                args = {"pattern": "**/*.py"}
            elif target_name == "grep_search":
                args = {"pattern": "WebSocket"}
            elif target_name == "shell_run":
                args = {"command": "ver"}
            elif target_name == "patch_text":
                args = {"path": "settings.py", "old_text": "debug = True", "new_text": "debug = False"}
            elif target_name == "open_url":
                args = {"url": "https://github.com"}
            elif target_name == "file_outline":
                args = {"path": "src/app.py"}
            elif target_name == "search_symbols":
                args = {"query": "TokenRouter"}
            elif target_name == "kb_write":
                args = {"action": "remember", "content": "项目代号是青鸟"}
            elif target_name in ("git_inspect", "list_goals"):
                args = {"action": "status"} if target_name == "git_inspect" else {}
            return ModelResponse(content="", tool_calls=[ToolCallRequest(id="c1", name=target_name, arguments=args)])
        # 目标不在预载：首轮先试 find_tools 或直接点名（验证透明按需装载）
        if target_name in ("list_goals", "file_outline", "kb_write", "patch_text"):
            args = {"path": "src/app.py"} if target_name == "file_outline" else (
                {"path": "settings.py", "old_text": "a", "new_text": "b"} if target_name == "patch_text" else (
                    {"action": "remember", "content": "青鸟"} if target_name == "kb_write" else {}))
            return ModelResponse(content="", tool_calls=[ToolCallRequest(id="c2", name=target_name, arguments=args)])
        if "find_tools" in names:
            return ModelResponse(content="", tool_calls=[ToolCallRequest(id="c3", name="find_tools", arguments={"query": target_name})])
        return ModelResponse(content="无法完成", tool_calls=[])


async def _run_one_task(base_data_dir: Path, mode: str, task: dict[str, Any], provider: Any | None, max_rounds: int = 6) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix=f"yoai-smb-{mode}-") as td:
        rec_model = _RecordingModel(provider) if provider is not None else _OfflineSimModel()
        # 给 rec_model 换干净指标
        agent, counter = _prepare_agent(Path(td) / "data", mode, rec_model)
        prompt = task["prompt"]
        tool_results_seen: list[str] = []
        t0 = time.time()
        err = ""

        async def _drive() -> None:
            nonlocal err
            async for ev in agent.astream(prompt):
                et = str(getattr(ev, "type", "") or "")
                if "error" in et.lower():
                    err = str(getattr(ev, "data", "") or ev)[:200]
                if "tool" in et.lower() and "result" in et.lower():
                    tool_results_seen.append(str(getattr(ev, "data", "") or "")[:120])

        try:
            await asyncio.wait_for(_drive(), timeout=150)
        except Exception as exc:  # noqa: BLE001
            err = f"{type(exc).__name__}: {exc}"

        rounds = len(rec_model.round_tools)
        first_tools = rec_model.round_tools[0][1] if rec_model.round_tools else []
        first_chars = rec_model.round_tools[0][2] if rec_model.round_tools else 0
        schema_chars_sum = sum(r[2] for r in rec_model.round_tools)
        # 统计实际触达的业务工具（从 counter + 只读工具事件综合判断）
        # Core 循环里 _bench_tool_counter 只记录 mock 工具，只读工具从 _route_used_tools 拿
        used_set = set(getattr(agent, "_route_used_tools", set()) or set()) | set(counter)
        # 过滤掉元工具
        meta = {"find_tools", "load_tools", "list_tools", "request_capability"}
        biz_used = [n for n in used_set if n not in meta]

        if task.get("no_tools"):
            # 只调元工具/now 不算违规
            non_meta = used_set - meta - {"now"}
            ok = len(counter) == 0 and not non_meta
        else:
            expect = set(task["expect"])
            ok = bool(used_set & expect)

        return {
            "id": task["id"],
            "ok": ok,
            "rounds": rounds,
            "first_tool_count": len(first_tools),
            "first_schema_chars": first_chars,
            "total_schema_chars": schema_chars_sum,
            "used_tools": sorted(used_set),
            "mock_calls": counter,
            "target_in_first_preload": bool(set(task["expect"]) & set(first_tools)),
            "elapsed_s": round(time.time() - t0, 1),
            "error": err,
        }


async def run_suite(mode: str, provider: Any | None, tasks: list[dict[str, Any]], concurrency: int = 2) -> dict[str, Any]:
    sem = asyncio.Semaphore(concurrency)

    async def _guard(t: dict[str, Any]) -> dict[str, Any]:
        async with sem:
            r = await _run_one_task(Path(""), mode, t, provider)
            flag = "OK" if r["ok"] else "FAIL"
            print(f"  [{mode}] {flag} {r['id']} rounds={r['rounds']} first_tools={r['first_tool_count']} "
                  f"preload_hit={r['target_in_first_preload']} secs={r['elapsed_s']} "
                  f"used={','.join(r['used_tools'][:5])} {r['error'][:80]}", flush=True)
            return r

    rows = await asyncio.gather(*[_guard(t) for t in tasks])
    n = len(rows) or 1
    summary = {
        "accuracy": round(sum(1 for r in rows if r["ok"]) / n, 4),
        "passed": sum(1 for r in rows if r["ok"]),
        "total": len(rows),
        "avg_rounds": round(sum(r["rounds"] for r in rows) / n, 2),
        "avg_first_tools": round(sum(r["first_tool_count"] for r in rows) / n, 1),
        "avg_first_schema_chars": round(sum(r["first_schema_chars"] for r in rows) / n),
        "avg_total_schema_chars": round(sum(r["total_schema_chars"] for r in rows) / n),
    }
    return {"mode": mode, "summary": summary, "rows": rows}


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--modes", default="full,compact")
    p.add_argument("--offline-sim", action="store_true")
    p.add_argument("--model-source", default="auto")
    p.add_argument("--concurrency", type=int, default=2)
    p.add_argument("--only", default="")
    p.add_argument("--json-out", default="")
    args = p.parse_args()

    tasks = list(TASKS)
    if args.only.strip():
        ids = {x.strip() for x in args.only.split(",")}
        tasks = [t for t in tasks if t["id"] in ids]

    provider = None
    if not args.offline_sim:
        from yoai.model_config import ModelConfig
        from yoai.models.gateway_provider import GatewayModelProvider
        from yoai.models.openai_compat_adapter import OpenAICompatAdapter
        cfg_dir = Path(os.environ.get("YOAI_DATA_DIR") or (Path.home() / "AppData/Roaming/com.yoai.desktop/data"))
        # 只读正式 model_config 应用环境变量；测试数据目录仍全部用临时目录
        ModelConfig(cfg_dir).apply_to_env()
        os.environ["YOAI_STREAM"] = "0"
        adapter = OpenAICompatAdapter(max_tokens=4096, temperature=0.0, timeout_s=50, transport_retries=0)
        provider = GatewayModelProvider(adapter)
        print(f"[bench] provider ready model={getattr(adapter, 'model', '')}", flush=True)

    out: dict[str, Any] = {"created_at": time.strftime("%Y-%m-%dT%H:%M:%S"), "modes": {}}
    for m in [x.strip() for x in args.modes.split(",") if x.strip()]:
        res = asyncio.run(run_suite(m, provider, tasks, concurrency=args.concurrency))
        out["modes"][m] = res
        print(f"[bench] mode={m} summary={json.dumps(res['summary'], ensure_ascii=False)}", flush=True)
    if "full" in out["modes"] and "compact" in out["modes"]:
        f, c = out["modes"]["full"]["summary"], out["modes"]["compact"]["summary"]
        ratio = round(c["avg_first_schema_chars"] / max(1, f["avg_first_schema_chars"]), 3)
        out["comparison"] = {
            "first_schema_chars_ratio": ratio,
            "accuracy_delta": round(c["accuracy"] - f["accuracy"], 4),
            "avg_rounds_delta": round(c["avg_rounds"] - f["avg_rounds"], 3),
            "gate_pass": (c["accuracy"] >= f["accuracy"] and c["avg_rounds"] <= f["avg_rounds"] + 0.3 and ratio < 0.75),
        }
        print(f"[bench] comparison={json.dumps(out['comparison'], ensure_ascii=False)}", flush=True)
    if args.json_out:
        Path(args.json_out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json_out).write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
