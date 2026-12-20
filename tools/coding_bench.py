#!/usr/bin/env python3
"""代码工具能力小基准（真模型，确定性打分，不用 judge）。

三个任务在一次性 git 种子仓库里跑真实 agent（workspace_root=种子仓）：
  locate   定位符号：终答须含正确文件与行号
  fix_bug  修 bug：add 实现错误，结束后种子仓库测试须全绿
  implement 实现桩函数：结束后种子仓库测试须全绿
打分只看可核对的落盘状态/终答文本，不看模型自评。成本：每任务数次模型调用
（deepseek-flash 线为零头量级）。用法：
  python tools/coding_bench.py [--data-dir dist/output] [--model-id anthropic] [--only locate]
"""
from __future__ import annotations

import argparse
import asyncio
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))


def _find_core_src() -> str:
    """定位 YAI Agent Core 源码（与 tests/conftest.py 同口径：环境变量或向上搜索）。"""
    import os
    env = os.environ.get("YAI_CORE_SRC", "").strip()
    candidates: list[Path] = []
    if env:
        candidates += [Path(env) / "src", Path(env)]
    candidates += [ROOT.parent / "YAI Agent Core" / "src",
                   ROOT.parent.parent / "Competition" / "YAI Agent Core" / "src"]
    for anc in ROOT.parents:
        candidates += [anc / "YAI Agent Core" / "src"]
        try:
            for child in anc.iterdir():
                if child.is_dir() and "yai" in child.name.lower() and "core" in child.name.lower():
                    candidates.append(child / "src")
        except OSError:
            pass
    for cand in candidates:
        if (cand / "yai_core").is_dir():
            return str(cand)
    raise RuntimeError("找不到 YAI Agent Core 源码，请设置 YAI_CORE_SRC")


sys.path.insert(0, _find_core_src())


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _seed_repo(base: Path) -> Path:
    repo = base / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "tests").mkdir()
    alpha_lines = [
        '"""alpha 模块。"""',
        "",
        "def helper():",
        "    return 1",
        "",
        "",
        "def target_score(values):",
        "    return sum(values)",
    ]
    (repo / "src" / "alpha.py").write_text("\n".join(alpha_lines) + "\n", encoding="utf-8")
    (repo / "src" / "beta.py").write_text(
        "# 这里只是提到 target_score 这个名字，定义不在本文件\nvalue = 0\n", encoding="utf-8")
    (repo / "src" / "calc.py").write_text(
        "def add(a, b):\n    return a - b  # BUG: 应为 a + b\n", encoding="utf-8")
    (repo / "src" / "util.py").write_text(
        "def slugify(text):\n    raise NotImplementedError\n", encoding="utf-8")
    (repo / "tests" / "test_calc.py").write_text(
        "import sys\nfrom pathlib import Path\n"
        "sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))\n"
        "from calc import add\n\n"
        "def test_add():\n    assert add(2, 3) == 5\n    assert add(-1, 1) == 0\n",
        encoding="utf-8")
    (repo / "tests" / "test_util.py").write_text(
        "import sys\nfrom pathlib import Path\n"
        "sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))\n"
        "from util import slugify\n\n"
        "def test_slugify():\n"
        "    assert slugify('Hello World') == 'hello-world'\n"
        "    assert slugify('  Foo--Bar_Baz! ') == 'foo-bar-baz'\n",
        encoding="utf-8")
    (repo / "src" / "pricing.py").write_text(
        "def compute_total(items: list[dict]) -> int:\n    return sum(i['price'] for i in items)\n", encoding="utf-8")
    (repo / "src" / "report.py").write_text(
        "from src.pricing import compute_total\n\n\ndef build_report(items):\n"
        "    return {'total': compute_total(items)}\n", encoding="utf-8")
    (repo / "src" / "labels.ts").write_text(
        "export function formatLabel(name: string): string {\n  return name.trim().toUpperCase();\n}\n", encoding="utf-8")
    (repo / "src" / "broken.py").write_text(
        "def total_price(items):\n    return sum(item['price'] for item in itmes)\n",
        encoding="utf-8")
    (repo / "src" / "__init__.py").write_text("", encoding="utf-8")
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "bench@example.com")
    _git(repo, "config", "user.name", "bench")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "seed")
    return repo


TASKS = {
    "locate": "仓库里函数 target_score 定义在哪个文件的第几行？请实际查找后只回答文件路径和行号。",
    "fix_bug": "src/calc.py 里的 add 函数有 bug，运行测试能看到失败。请定位并修好它，让测试通过。",
    "implement": "src/util.py 里的 slugify 还没实现（抛 NotImplementedError）。请按 tests/test_util.py 的期望实现它，让测试通过。",
    "symbol_locate": "仓库里 compute_total 函数定义在哪个文件？它被哪些文件调用？请实际查找（优先用符号搜索与引用查找工具）后回答定义位置与调用文件列表。",
    "diagnose_fix": "src/broken.py 里藏着一个运行时才会爆的错误。请用诊断工具定位问题行并修好，修完再用诊断确认已干净。",
    "workspace_symbols_query": "仓库里有哪些符号的名字含有 label？请优先用 LSP 工作区符号搜索工具（lsp_workspace_symbols）以 query=label 查找，回答命中的符号名、定义文件与所在行。",
    "call_hierarchy_query": "谁调用了 compute_total 函数？请先定位它的定义，再优先用调用层级工具（lsp_call_hierarchy，direction=incoming）查调用方，回答调用方函数名、所在文件与调用行号。",
    "ts_hover": "src/labels.ts 第 1 行第 20 列（formatLabel 函数名上）是什么符号？请用 hover 工具查询它的签名，然后把签名原文（函数名、参数与返回类型）完整回答出来。",
    "hover_query": "src/pricing.py 第 1 行第 10 列（compute_total 函数名上）是什么符号？请用 hover 工具查询它的签名，然后把当前签名原文（函数名、参数类型与返回类型）完整回答出来。",
    "outline_query": "用 LSP 大纲工具（lsp_outline）列出 src/alpha.py 里的全部定义（函数/类）名称与所在行号，并回答其中目标函数 target_score 定义在哪一行。",
    "references_query": "compute_total 函数在整个仓库里被哪些文件引用？请先定位它的定义，再优先用 LSP 引用查询工具（lsp_references）列出全部引用所在的文件与行号（它报不全时再用文本引用查找复核），定义处也一并说明。",
}


def _pytest_ok(repo: Path, test_file: str) -> bool:
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", test_file],
        cwd=repo, capture_output=True, text=True, timeout=120)
    return proc.returncode == 0


async def _run_agent(agent, prompt: str, timeout_s: float = 300.0) -> tuple[str, list[str]]:
    final_text, tools_seen = "", []

    async def _collect() -> None:
        nonlocal final_text
        async for ev in agent.astream(prompt):
            data = getattr(ev, "data", None) or {}
            if isinstance(data, dict):
                if data.get("final_text"):
                    final_text = str(data["final_text"])
                tool = data.get("tool") or data.get("name")
                if tool and ("tool" in str(getattr(ev, "type", getattr(ev, "name", ""))).lower()
                             or tool in ("grep_search", "glob_files", "patch_text", "run_tests",
                                         "git_status", "git_diff", "file_read", "file_list",
                                         "file_outline", "search_symbols", "find_references",
                                         "lsp_diagnostics",
                                         "file_patch", "file_create")):
                    tools_seen.append(str(tool))

    await asyncio.wait_for(_collect(), timeout=timeout_s)
    return final_text, tools_seen


def run_one(name: str, prompt: str, data_dir: Path, model_id: str, keep: bool) -> dict:
    from yai_core.policy import AllowlistPolicy
    from yoai.agent import YoAiAgent
    from yoai.bootstrap import build_main_model
    from yoai.file_changes import FileChangeStore

    base = Path(tempfile.mkdtemp(prefix=f"yoai-bench-{name}-"))
    try:
        repo = _seed_repo(base)
        lines = (repo / "src" / "alpha.py").read_text(encoding="utf-8").splitlines()
        want_line = next(i + 1 for i, ln in enumerate(lines) if ln.startswith("def target_score"))
        model, _archive = build_main_model(base / "data", model_id=model_id)
        usage_before = dict(getattr(model, "total_usage", {}) or {})
        store = FileChangeStore(base / "data")
        agent = YoAiAgent(
            model=model, data_dir=base / "data", temporal_memory=False,
            builtin_tools=True, workspace_root=repo, file_change_store=store,
            change_context={"session_id": "bench", "project_id": "bench"},
            policy=AllowlistPolicy(mode="allow_all"))
        t0 = time.time()
        final_text, tools_seen = asyncio.run(_run_agent(agent, prompt))
        secs = time.time() - t0
        if name == "locate":
            ok = "alpha.py" in final_text and str(want_line) in final_text
            detail = f"want alpha.py:{want_line}"
        elif name == "diagnose_fix":
            probe = subprocess.run(
                [sys.executable, "-c",
                 "import sys; sys.path.insert(0, 'src'); from broken import total_price;"
                 " assert total_price([{'price': 1}, {'price': 2}]) == 3; print('ok')"],
                cwd=repo, capture_output=True, text=True, timeout=60)
            ok = probe.returncode == 0
            detail = "total_price([1,2 价] 条目) == 3" if ok else f"运行校验失败: {(probe.stderr or probe.stdout)[-160:]}"
        elif name == "outline_query":
            ok = "helper" in final_text and "target_score" in final_text and str(want_line) in final_text
            detail = f"want helper/target_score 与 alpha.py:{want_line}"
        elif name == "references_query":
            ok = "report.py" in final_text and "pricing.py" in final_text
            detail = "want 回答同时含 report.py 与 pricing.py"
        elif name == "workspace_symbols_query":
            ok = "formatLabel" in final_text and "labels.ts" in final_text
            detail = "want 命中 formatLabel 且指明 labels.ts"
        elif name == "call_hierarchy_query":
            ok = "build_report" in final_text and "report.py" in final_text
            detail = "want 调用方 build_report 位于 report.py"
        elif name == "ts_hover":
            ok = "formatLabel" in final_text and "name: string" in final_text and ": string" in final_text
            detail = "want 签名含 formatLabel、name: string 参数与 : string 返回"
        elif name == "hover_query":
            ok = "compute_total" in final_text and "list[dict" in final_text and "-> int" in final_text
            detail = "want 签名含 compute_total、list[dict…] 参数类型与 -> int 返回"
        elif name == "symbol_locate":
            ok = "pricing.py" in final_text and "report.py" in final_text
            detail = "want 定义在 pricing.py、调用在 report.py"
        elif name == "fix_bug":
            ok = _pytest_ok(repo, "tests/test_calc.py")
            detail = "tests/test_calc.py 全绿" if ok else "测试仍失败"
        else:
            ok = _pytest_ok(repo, "tests/test_util.py")
            detail = "tests/test_util.py 全绿" if ok else "测试仍失败"
        print(f"[{'PASS' if ok else 'FAIL'}] {name}  ({secs:.0f}s, tools={sorted(set(tools_seen))}) {detail}")
        print(f"    final: {final_text[:160].replace(chr(10), ' ')}")
        usage_after = dict(getattr(model, "total_usage", {}) or {})
        tokens = max(0, int(usage_after.get("total_tokens", 0) or 0)
                     - int(usage_before.get("total_tokens", 0) or 0))
        return {"task": name, "ok": ok, "secs": round(secs, 1),
                "detail": detail,
                "final_preview": final_text[:500].replace("\n", " "),
                "tools": sorted(set(tools_seen)), "tokens": tokens,
                "dir": str(base) if keep else ""}
    finally:
        if not keep:
            shutil.rmtree(base, ignore_errors=True)


def main() -> int:
    ap = argparse.ArgumentParser(description="代码工具真模型小基准")
    ap.add_argument("--data-dir", default=str(ROOT / "dist" / "output"),
                    help="模型配置所在 data_dir（默认 dist/output）")
    ap.add_argument("--model-id", default="openai", help="openai=讯飞线（默认，用户指定不用 anthropic 线），anthropic=DeepSeek 线")
    ap.add_argument("--only", default="", help="只跑某个任务：locate/fix_bug/implement")
    ap.add_argument("--keep", action="store_true", help="保留种子仓库便于排查")
    ap.add_argument("--json-out", default="", help="把结构化结果写到指定 JSON 文件")
    args = ap.parse_args()

    cfg_dir = Path(args.data_dir)
    if (cfg_dir / "model_config.json").exists():
        from yoai.model_config import ModelConfig
        ModelConfig(cfg_dir).apply_to_env()

    names = [args.only] if args.only else list(TASKS)
    results: list[dict] = []
    for n in names:
        try:
            results.append(run_one(n, TASKS[n], cfg_dir, args.model_id, args.keep))
        except Exception as exc:  # noqa: BLE001 - 单个任务异常要落成失败轨迹，不能丢整份报告
            results.append({"task": n, "ok": False, "secs": 0.0,
                            "detail": f"异常：{type(exc).__name__}: {exc}",
                            "error": f"{type(exc).__name__}: {exc}",
                            "final_preview": "", "tools": [], "tokens": 0, "dir": ""})
    passed = sum(1 for r in results if r["ok"])
    print(f"\n== {passed}/{len(results)} passed (model_id={args.model_id}) ==")
    for r in results:
        if r.get("dir"):
            print(f"  {r['task']}: {r['dir']}")
    if args.json_out:
        import json
        out = Path(args.json_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps({"suite": "coding", "model_id": args.model_id,
                                   "tasks": results}, ensure_ascii=False, indent=2),
                       encoding="utf-8")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
