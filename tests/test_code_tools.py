"""代码工具测试（2026-12-13）：grep/glob/patch_text/git/run_tests。

对齐第一梯队编码体验的四件套：找代码不用逐个文件读、改代码用精确 patch
看 diff、看改动用固定子命令 git、跑测试回退出码。仍受生效根边界约束。
"""
from __future__ import annotations

import asyncio
import inspect
import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from yoai.code_tools import (  # noqa: E402
    CODE_READONLY_TOOL_NAMES,
    CODE_TOOL_NAMES,
    code_tool_specs,
)


def _specs_by_name(root: Path, **kw):
    return {s.name: s for s in code_tool_specs(root, **kw)}


def _call(spec, **kw):
    result = spec.handler(**kw)
    if inspect.isawaitable(result):
        return asyncio.run(result)
    return result


def _seed(root: Path) -> None:
    (root / "src").mkdir(parents=True)
    (root / "src" / "a.py").write_text(
        "def alpha():\n    return 1\n\n\ndef beta():\n    return alpha()\n",
        encoding="utf-8")
    (root / "src" / "b.py").write_text("# alpha 说明\nprint('hi')\n", encoding="utf-8")
    (root / "notes.txt").write_text("alpha notes\n", encoding="utf-8")
    (root / "secret.py").write_text("alpha secret\n", encoding="utf-8")
    (root / ".gitignore").write_text("secret.py\n", encoding="utf-8")
    (root / "node_modules").mkdir()
    (root / "node_modules" / "x.js").write_text("alpha();\n", encoding="utf-8")
    (root / "bin.dat").write_bytes(b"\x00\x01alpha\x00")


def test_grep_search_finds_and_skips_ignored(tmp_path):
    _seed(tmp_path)
    spec = _specs_by_name(tmp_path)["grep_search"]
    out = json.loads(_call(spec, pattern="alpha"))
    paths = {(m["path"], m["line"]) for m in out["matches"]}
    assert "error" not in out
    assert ("src/a.py", 1) in paths and ("src/a.py", 6) in paths
    assert ("src/b.py", 1) in paths and ("notes.txt", 1) in paths
    # 忽略：node_modules、二进制、.gitignore 命中的 secret.py
    assert all("node_modules" not in p and "secret" not in p and "bin.dat" not in p
               for p, _ in paths)
    assert out["truncated"] is False


def test_grep_search_glob_limit_and_errors(tmp_path):
    _seed(tmp_path)
    spec = _specs_by_name(tmp_path)["grep_search"]
    out = json.loads(_call(spec, pattern="alpha", glob="*.py"))
    assert {m["path"] for m in out["matches"]} == {"src/a.py", "src/b.py"}
    out = json.loads(_call(spec, pattern="alpha", max_results=1))
    assert len(out["matches"]) == 1 and out["truncated"] is True
    out = json.loads(_call(spec, pattern="(["))          # 非法正则，不抛异常
    assert "error" in out
    out = json.loads(_call(spec, pattern="alpha", path="../outside"))
    assert "error" in out                                # 越界路径拒绝


def test_glob_files(tmp_path):
    _seed(tmp_path)
    spec = _specs_by_name(tmp_path)["glob_files"]
    out = json.loads(_call(spec, pattern="**/*.py"))
    assert out["files"] == ["src/a.py", "src/b.py"]      # secret.py 被忽略
    out = json.loads(_call(spec, pattern="src/*.py", path="src"))
    assert out["files"] == ["src/a.py", "src/b.py"]


def test_patch_text_unique_diff_and_guards(tmp_path):
    _seed(tmp_path)
    changes = []
    specs = _specs_by_name(
        tmp_path, on_change=lambda a, p, b, af: changes.append((a, p, b, af)))
    spec = specs["patch_text"]
    target = tmp_path / "src" / "a.py"
    out = json.loads(_call(spec, path="src/a.py",
                           old_text="return 1", new_text="return 2"))
    assert out["patched"] is True and out["sha256"]
    assert "-    return 1" in out["diff"] and "+    return 2" in out["diff"]
    assert "return 2" in target.read_text(encoding="utf-8")
    assert changes and changes[0][0] == "patch_text" and "return 2" in changes[0][3]

    # sha 不符 → 拒绝（乐观并发）
    out = json.loads(_call(spec, path="src/a.py", old_text="return 2",
                           new_text="return 3", expected_sha256="0" * 64))
    assert "error" in out and "return 2" in target.read_text(encoding="utf-8")
    # 非唯一 → 拒绝并说明次数
    out = json.loads(_call(spec, path="src/a.py", old_text="return",
                           new_text="yield"))
    assert "出现 2 次" in out["error"]
    # 越界 → 拒绝
    out = json.loads(_call(spec, path="../evil.py", old_text="a", new_text="b"))
    assert "error" in out


def _git_init(root: Path) -> bool:
    git = shutil.which("git")
    if git is None:
        return False
    root.mkdir(parents=True, exist_ok=True)
    (root / "f.txt").write_text("one\n", encoding="utf-8")

    def run(*args):
        subprocess.run([git, "-C", str(root), *args], check=True,
                       capture_output=True, text=True)
    run("init", "-q")
    run("-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
    run("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init")
    return True


def test_git_status_and_diff(tmp_path):
    root = tmp_path / "repo"
    if not _git_init(root):
        return
    (root / "f.txt").write_text("one\ntwo\n", encoding="utf-8")
    (root / "new.txt").write_text("new\n", encoding="utf-8")
    specs = _specs_by_name(root)
    status = json.loads(_call(specs["git_inspect"]))
    changed = " ".join(status["changed"])
    assert "f.txt" in changed and "new.txt" in changed
    diff = json.loads(_call(specs["git_inspect"], action="diff", path="f.txt"))
    assert "+two" in diff["diff"]


def test_git_tools_not_a_repo(tmp_path):
    specs = _specs_by_name(tmp_path)
    out = json.loads(_call(specs["git_inspect"]))
    assert "error" in out


def test_run_tests_pytest_loop(tmp_path):
    root = tmp_path / "proj"
    (root / "tests").mkdir(parents=True)
    (root / "tests" / "test_ok.py").write_text(
        "def test_ok():\n    assert 1 + 1 == 2\n", encoding="utf-8")
    (root / "tests" / "test_bad.py").write_text(
        "def test_bad():\n    assert 1 + 1 == 3\n", encoding="utf-8")
    spec = _specs_by_name(root)["run_tests"]
    out = json.loads(_call(spec, target="tests/test_ok.py"))
    assert out["kind"] == "pytest" and out["ok"] is True and out["exit_code"] == 0
    out = json.loads(_call(spec, target="tests/test_bad.py"))
    assert out["ok"] is False and out["exit_code"] != 0 and "assert" in out["output_tail"]
    out = json.loads(_call(spec, target="../evil"))
    assert "error" in out


def test_readonly_whitelists_cover_code_readonly_tools():
    """守护：只读档/智能档白名单必须含 CODE_READONLY_TOOL_NAMES，
    且 patch_text/run_tests 绝不进只读档（一个写、一个执行代码）。"""
    from yoai.bootstrap import _READONLY_ALLOWED, _SMART_ALLOWED
    assert CODE_READONLY_TOOL_NAMES <= _READONLY_ALLOWED
    assert CODE_READONLY_TOOL_NAMES <= _SMART_ALLOWED
    assert "patch_text" not in _READONLY_ALLOWED
    assert "run_tests" not in _READONLY_ALLOWED
    assert CODE_TOOL_NAMES == CODE_READONLY_TOOL_NAMES | {"patch_text", "run_tests"}


def test_agent_wiring_builtin_on_off(tmp_path):
    from yoai.agent import YoAiAgent
    from yoai.demo_model import DemoModel
    on = YoAiAgent(model=DemoModel(), data_dir=tmp_path / "on",
                   temporal_memory=False, builtin_tools=True,
                   workspace_root=tmp_path / "ws")
    assert CODE_TOOL_NAMES <= set(on.list_tools())
    off = YoAiAgent(model=DemoModel(), data_dir=tmp_path / "off",
                    temporal_memory=False, builtin_tools=False)
    assert not (CODE_TOOL_NAMES & set(off.list_tools()))


def test_revert_file_change_restores_and_guards(tmp_path):
    """撤销：按改动记录恢复文件；文件之后被改过则拒绝（防覆盖）；新建撤销即删除。"""
    from yoai.agent import YoAiAgent
    from yoai.demo_model import DemoModel
    from yoai.file_changes import FileChangeStore
    proj = tmp_path / "proj"
    _seed(proj)
    store = FileChangeStore(tmp_path / "data")
    agent = YoAiAgent(model=DemoModel(), data_dir=tmp_path / "data",
                      temporal_memory=False, builtin_tools=True,
                      workspace_root=proj, file_change_store=store)
    specs = {s.name: s for s in agent._all_tool_specs}
    assert "revert_file_change" in specs
    # patch_text 写入并落记录（agent 侧 on_change）
    out = json.loads(_call(specs["patch_text"], path="src/a.py",
                           old_text="return 1", new_text="return 2"))
    assert out["patched"] is True
    out = json.loads(_call(specs["revert_file_change"], path="src/a.py"))
    assert out["reverted"] is True and out["from_action"] == "patch_text"
    assert "return 1" in (proj / "src" / "a.py").read_text(encoding="utf-8")
    # 冲突：记录之后文件被改 → 拒绝撤销
    json.loads(_call(specs["patch_text"], path="src/a.py",
                     old_text="return 1", new_text="return 9"))
    (proj / "src" / "a.py").write_text("外部改动\n", encoding="utf-8")
    out = json.loads(_call(specs["revert_file_change"], path="src/a.py"))
    assert "error" in out and "拒绝撤销" in out["error"]
    assert (proj / "src" / "a.py").read_text(encoding="utf-8") == "外部改动\n"
    # create 记录撤销 = 删除文件
    (proj / "made.txt").write_text("新建内容\n", encoding="utf-8")
    store.append(session_id="", project_id="", path="made.txt",
                 action="create", before="", after="新建内容\n")
    out = json.loads(_call(specs["revert_file_change"], path="made.txt"))
    assert out["reverted"] is True and not (proj / "made.txt").exists()


def test_store_apply_revert_and_summary_reverted_exclusion(tmp_path):
    """store.apply_revert（UI 撤销按钮的后端）：恢复 + 内容核对守卫 +
    summary 含 patch_text 且排除已被撤销的记录（snapshot 不再展示已撤销改动）。"""
    from yoai.file_changes import FileChangeStore
    proj = tmp_path / "proj"
    proj.mkdir(parents=True)
    target = proj / "a.py"
    target.write_text("v2\n", encoding="utf-8")
    store = FileChangeStore(tmp_path / "data")
    rec = store.append(session_id="s1", project_id="", path="a.py",
                       action="patch_text", before="v1\n", after="v2\n", run_id="r1")
    created = store.append(session_id="s1", project_id="", path="b.txt",
                           action="create", before="", after="hi\n")
    # summary 初始：patch_text 进 changes、create 进 artifacts
    summ = store.summary(session_id="s1")
    assert [c["id"] for c in summ["changes"]] == [rec["id"]]
    assert [a["id"] for a in summ["artifacts"]] == [created["id"]]
    # 内容被外部改过 → 拒绝且不写记录
    target.write_text("v3\n", encoding="utf-8")
    bad = store.apply_revert(rec, proj)
    assert bad["ok"] is False and "拒绝撤销" in bad["error"]
    # 恢复到记录时刻后撤销成功：文件还原、revert 记录带 reverts 指针
    target.write_text("v2\n", encoding="utf-8")
    ok = store.apply_revert(rec, proj)
    assert ok["ok"] is True and ok["record"]["reverts"] == rec["id"]
    assert target.read_text(encoding="utf-8") == "v1\n"
    # summary 排除已撤销的 patch_text（create 未撤销仍展示）
    summ2 = store.summary(session_id="s1")
    assert summ2["changes"] == []
    assert [a["id"] for a in summ2["artifacts"]] == [created["id"]]
    # _public 带 reverts（前端 file.changed 摘卡用）
    assert store._public(ok["record"])["reverts"] == rec["id"]


def test_agent_wiring_project_mode_root(tmp_path):
    """项目模式：代码工具生效根应是项目根（grep 在项目文件里命中）。"""
    from yoai.agent import YoAiAgent
    from yoai.demo_model import DemoModel
    proj = tmp_path / "proj"
    _seed(proj)
    agent = YoAiAgent(model=DemoModel(), data_dir=tmp_path / "data",
                      temporal_memory=False, builtin_tools=True,
                      workspace_root=tmp_path / "ws", project_root=proj)
    assert agent._code_root == proj.resolve()
    spec = next(s for s in agent._all_tool_specs if s.name == "grep_search")
    out = json.loads(_call(spec, pattern="alpha"))
    assert any(m["path"] == "src/a.py" for m in out["matches"])


def test_file_outline_python_ast_and_other_languages(tmp_path):
    """file_outline：Python 走 ast 给函数/类+行号+签名；JS 走行级正则；越界拒绝。"""
    from yoai.code_tools import code_tool_specs
    proj = tmp_path / "proj"
    _seed(proj)
    (proj / "src" / "b.js").write_text(
        "export function greet(name) {\n  return name;\n}\n"
        "class Widget {\n}\nconst helper = (x) => x + 1;\n", encoding="utf-8")
    specs = {s.name: s for s in code_tool_specs(proj)}
    assert "file_outline" in specs
    out = json.loads(_call(specs["file_outline"], path="src/a.py"))
    by_name = {s["name"]: s for s in out["symbols"]}
    assert by_name["alpha"]["kind"] == "function" and by_name["alpha"]["line"] == 1
    assert by_name["alpha"]["signature"] == "alpha()"
    assert by_name["beta"]["line"] == 5
    out = json.loads(_call(specs["file_outline"], path="src/b.js"))
    js = {s["name"]: s for s in out["symbols"]}
    assert js["greet"]["kind"] == "function" and js["greet"]["line"] == 1
    assert js["Widget"]["kind"] == "class" and js["helper"]["line"] == 6
    out = json.loads(_call(specs["file_outline"], path="../outside.py"))
    assert "error" in out


def test_symbol_index_search_and_references(tmp_path):
    """符号索引：search_symbols 精确优先+kind 过滤+忽略目录排除+缓存失效；
    find_references 整词匹配并标定义行，越界范围拒绝。"""
    from yoai.code_tools import code_tool_specs
    proj = tmp_path / "proj"
    (proj / "src").mkdir(parents=True)
    (proj / "src" / "pricing.py").write_text(
        "def compute_total(items):\n    return sum(items)\n\n\nclass PriceTag:\n    pass\n",
        encoding="utf-8")
    (proj / "src" / "main.py").write_text(
        "from pricing import compute_total\n\ntotal = compute_total([1, 2])\nprint(compute_total([3]))\n",
        encoding="utf-8")
    (proj / "src" / "app.js").write_text(
        "function computeTotal(x) { return x; }\ncomputeTotal(1);\n", encoding="utf-8")
    (proj / "node_modules").mkdir()
    (proj / "node_modules" / "x.js").write_text("function compute_total() {}\n", encoding="utf-8")
    specs = {s.name: s for s in code_tool_specs(proj)}
    assert "search_symbols" in specs and "find_references" in specs
    out = json.loads(_call(specs["search_symbols"], query="compute_total"))
    assert out["symbols"][0]["name"] == "compute_total"
    assert out["symbols"][0]["path"] == "src/pricing.py" and out["symbols"][0]["line"] == 1
    assert all(not s["path"].startswith("node_modules") for s in out["symbols"])
    out2 = json.loads(_call(specs["search_symbols"], query="price", kind="class"))
    assert [s["name"] for s in out2["symbols"]] == ["PriceTag"]
    refs = json.loads(_call(specs["find_references"], name="compute_total"))
    files = {f["path"]: f for f in refs["files"]}
    assert files["src/pricing.py"]["hits"][0]["is_definition"] is True
    assert len(files["src/main.py"]["hits"]) == 3
    assert all(not h["is_definition"] for h in files["src/main.py"]["hits"])
    # 缓存按 mtime/size 失效：新增定义后索引立即反映
    (proj / "src" / "pricing.py").write_text(
        (proj / "src" / "pricing.py").read_text(encoding="utf-8")
        + "\n\ndef compute_tax(items):\n    return 0\n", encoding="utf-8")
    out3 = json.loads(_call(specs["search_symbols"], query="compute_tax"))
    assert [s["name"] for s in out3["symbols"]] == ["compute_tax"]
    bad = json.loads(_call(specs["find_references"], name="compute_total", path="../x"))
    assert "error" in bad


def test_lsp_diagnostics_fake_pyright_and_unavailable(tmp_path, monkeypatch):
    """lsp_diagnostics：环境覆盖的假 pyright 输出被正确解析映射；
    覆盖指向不存在的脚本时如实 available=false；越界 path 拒绝。"""
    import sys as _sys
    from yoai.code_tools import code_tool_specs
    proj = tmp_path / "proj"
    (proj / "src").mkdir(parents=True)
    (proj / "src" / "bad.py").write_text("def f():\n    return missing\n", encoding="utf-8")
    fake = tmp_path / "fake_pyright.py"
    fake.write_text(
        "import json, sys\n"
        "target = sys.argv[-1]\n"
        "print(json.dumps({'generalDiagnostics': [{\n"
        "  'file': target, 'severity': 'error',\n"
        "  'message': '\"missing\" is not defined', 'rule': 'reportUndefinedVariable',\n"
        "  'range': {'start': {'line': 1, 'character': 11}}}] }))\n",
        encoding="utf-8")
    monkeypatch.setenv("YOAI_PYRIGHT_BIN", str(fake))
    specs = {s.name: s for s in code_tool_specs(proj)}
    out = json.loads(_call(specs["lsp"], action="diagnostics", path="src/bad.py"))
    assert out["available"] is True and out["servers_checked"] == ["pyright"]
    d = out["diagnostics"][0]
    assert d["path"] == "src/bad.py" and d["line"] == 2 and d["column"] == 12
    assert d["severity"] == "error" and "not defined" in d["message"]
    assert d["rule"] == "reportUndefinedVariable"
    # 覆盖指向不存在脚本 → 不回退到真 pyright，available=false 且有说明
    monkeypatch.setenv("YOAI_PYRIGHT_BIN", str(tmp_path / "nope.py"))
    out2 = json.loads(_call(specs["lsp"], action="diagnostics", path="src/bad.py"))
    assert out2["available"] is False and out2["servers_checked"] == []
    assert any("pyright" in n for n in out2["notes"])
    bad = json.loads(_call(specs["lsp"], action="diagnostics", path="../outside.py"))
    assert "error" in bad
    assert _sys.version_info  # 测试替身脚本走 sys.executable（见 _lsp_argv）


_FAKE_LSP_SERVER = '''
import json, sys
def send(obj):
    body = json.dumps(obj).encode()
    sys.stdout.buffer.write(b"Content-Length: %d\\r\\n\\r\\n" % len(body) + body)
    sys.stdout.buffer.flush()
def read_msg():
    length = 0
    line = sys.stdin.buffer.readline()
    if not line:
        return None
    while line not in (b"\\r\\n", b"\\n", b""):
        if line.lower().startswith(b"content-length:"):
            length = int(line.split(b":", 1)[1])
        line = sys.stdin.buffer.readline()
    return json.loads(sys.stdin.buffer.read(length).decode())
anchor_uri = ""
while True:
    msg = read_msg()
    if msg is None:
        break
    method, mid = msg.get("method"), msg.get("id")
    if method == "textDocument/didOpen":
        anchor_uri = msg["params"]["textDocument"]["uri"]
    elif method == "workspace/symbol":
        folder = anchor_uri.rsplit("/", 1)[0]
        send({"jsonrpc": "2.0", "id": mid, "result": [
            {"name": "compute_total", "kind": 12, "location": {"uri": folder + "/pricing.py", "range": {"start": {"line": 0, "character": 4}, "end": {"line": 0, "character": 17}}}},
            {"name": "build_report", "kind": 12, "location": {"uri": folder + "/report.py", "range": {"start": {"line": 3, "character": 4}, "end": {"line": 3, "character": 16}}}}]})
    elif method == "initialize":
        send({"jsonrpc": "2.0", "id": mid, "result": {"capabilities": {"hoverProvider": True, "definitionProvider": True}}})
    elif method == "textDocument/hover":
        send({"jsonrpc": "2.0", "id": mid, "result": {"contents": {"kind": "markdown", "value": "def compute_total(items: list[dict]) -> int"}}})
    elif method == "textDocument/references":
        uri = msg["params"]["textDocument"]["uri"]
        report_uri = uri.replace("pricing.py", "report.py")
        send({"jsonrpc": "2.0", "id": mid, "result": [
            {"uri": uri, "range": {"start": {"line": 3, "character": 8}, "end": {"line": 3, "character": 21}}},
            {"uri": report_uri, "range": {"start": {"line": 0, "character": 20}, "end": {"line": 0, "character": 33}}},
        ]})
    elif method == "textDocument/prepareRename":
        send({"jsonrpc": "2.0", "id": mid, "result": {"range": {"start": {"line": 0, "character": 4}, "end": {"line": 0, "character": 17}}, "placeholder": "compute_total"}})
    elif method == "textDocument/rename":
        uri = msg["params"]["textDocument"]["uri"]
        report_uri = uri.replace("pricing.py", "report.py")
        new = msg["params"].get("newName", "")
        send({"jsonrpc": "2.0", "id": mid, "result": {"changes": {
            uri: [{"range": {"start": {"line": 0, "character": 4}, "end": {"line": 0, "character": 17}}, "newText": new}],
            report_uri: [{"range": {"start": {"line": 0, "character": 20}, "end": {"line": 0, "character": 33}}, "newText": new}],
        }}})
    elif method == "textDocument/documentSymbol":
        uri = msg["params"]["textDocument"]["uri"]
        send({"jsonrpc": "2.0", "id": mid, "result": [
            {"name": "compute_total", "kind": 12,
             "range": {"start": {"line": 0, "character": 0}, "end": {"line": 1, "character": 44}},
             "selectionRange": {"start": {"line": 0, "character": 4}, "end": {"line": 0, "character": 17}},
             "children": [{"name": "_inner", "kind": 12,
                            "range": {"start": {"line": 5, "character": 4}, "end": {"line": 6, "character": 12}},
                            "selectionRange": {"start": {"line": 5, "character": 8}, "end": {"line": 5, "character": 14}},
                            "children": []}]},
            {"name": "pricing", "kind": 2,
             "location": {"uri": uri, "range": {"start": {"line": 8, "character": 0}, "end": {"line": 8, "character": 7}}}}]})
    elif method == "textDocument/prepareCallHierarchy":
        uri = msg["params"]["textDocument"]["uri"]
        send({"jsonrpc": "2.0", "id": mid, "result": [
            {"name": "compute_total", "kind": 12, "uri": uri,
             "range": {"start": {"line": 0, "character": 4}, "end": {"line": 0, "character": 17}},
             "selectionRange": {"start": {"line": 0, "character": 4}, "end": {"line": 0, "character": 17}}}]})
    elif method == "callHierarchy/incomingCalls":
        uri = msg["params"]["textDocument"]["uri"]
        report_uri = uri.replace("pricing.py", "report.py")
        send({"jsonrpc": "2.0", "id": mid, "result": [
            {"from": {"name": "build_report", "kind": 12, "uri": report_uri,
                      "range": {"start": {"line": 3, "character": 4}, "end": {"line": 3, "character": 16}},
                      "selectionRange": {"start": {"line": 3, "character": 4}, "end": {"line": 3, "character": 16}}},
             "fromRanges": [{"start": {"line": 4, "character": 21}, "end": {"line": 4, "character": 34}}]}]})
    elif method == "callHierarchy/outgoingCalls":
        send({"jsonrpc": "2.0", "id": mid, "result": [
            {"to": {"name": "sum", "kind": 12, "uri": "file:///C:/stdlib/builtins.pyi",
                    "range": {"start": {"line": 2213, "character": 4}, "end": {"line": 2213, "character": 7}},
                    "selectionRange": {"start": {"line": 2213, "character": 4}, "end": {"line": 2213, "character": 7}}},
             "fromRanges": [{"start": {"line": 1, "character": 11}, "end": {"line": 1, "character": 14}}]}]})
    elif method == "textDocument/definition":
        uri = msg["params"]["textDocument"]["uri"]
        send({"jsonrpc": "2.0", "id": mid, "result": [{"uri": uri, "range": {"start": {"line": 0, "character": 4}, "end": {"line": 0, "character": 17}}}]})
    elif method == "shutdown":
        send({"jsonrpc": "2.0", "id": mid, "result": None})
    elif method == "exit":
        break
'''


def test_lsp_hover_and_definition_fake_server(tmp_path, monkeypatch):
    """lsp(action=hover/definition) 走假 pyright-langserver：帧协议、坐标换算(1起→0起)、
    结果归一化；服务器缺失/非 Python 文件如实 available=false。"""
    from yoai.code_tools import code_tool_specs
    proj = tmp_path / "proj"
    (proj / "src").mkdir(parents=True)
    (proj / "src" / "pricing.py").write_text(
        "def compute_total(items: list[dict]) -> int:\n    return sum(i['price'] for i in items)\n\n"
        "total = compute_total([])\n", encoding="utf-8")
    fake = tmp_path / "fake_lsp.py"
    fake.write_text(_FAKE_LSP_SERVER, encoding="utf-8")
    monkeypatch.setenv("YOAI_PYRIGHT_LS_BIN", str(fake))
    specs = {s.name: s for s in code_tool_specs(proj)}
    hov = json.loads(_call(specs["lsp"], action="hover", path="src/pricing.py", line=1, character=10))
    assert hov["available"] is True and "list[dict]" in hov["hover"] and "-> int" in hov["hover"]
    locs = json.loads(_call(specs["lsp"], action="definition", path="src/pricing.py", line=4, character=10))
    assert locs["locations"] == [{"path": "src/pricing.py", "line": 1, "column": 5, "in_root": True}]
    # references：跨文件归一化（含 report.py 的引用行）
    (proj / "src" / "report.py").write_text(
        "from pricing import compute_total\n", encoding="utf-8")
    refs = json.loads(_call(specs["lsp"], action="references", path="src/pricing.py", line=1, character=10))
    assert refs["available"] is True and refs["include_declaration"] is True
    ref_paths = {(r["path"], r["line"]) for r in refs["locations"]}
    assert ("src/pricing.py", 4) in ref_paths and ("src/report.py", 1) in ref_paths
    # rename 预览：逐处计划带 old_text/new_text，且不落盘
    plan = json.loads(_call(specs["lsp"], action="rename", path="src/pricing.py", line=1, character=10, new_name="grand_total"))
    assert plan["available"] is True and plan["renamable"] is True and plan["new_name"] == "grand_total"
    assert {e["path"] for e in plan["edits"]} == {"src/pricing.py", "src/report.py"}
    assert all(e["old_text"] == "compute_total" and e["new_text"] == "grand_total" for e in plan["edits"])
    assert "compute_total" in (proj / "src" / "pricing.py").read_text(encoding="utf-8")
    assert "grand_total" not in (proj / "src" / "pricing.py").read_text(encoding="utf-8")
    # outline：层级树 + kind 映射 + selectionRange 定位，扁平 SymbolInformation 兼容
    ol = json.loads(_call(specs["lsp"], action="outline", path="src/pricing.py"))
    assert ol["available"] is True and ol["path"] == "src/pricing.py"
    syms = ol["symbols"]
    assert syms[0]["name"] == "compute_total" and syms[0]["kind"] == "Function"
    assert syms[0]["line"] == 1 and syms[0]["column"] == 5 and syms[0]["end_line"] == 2
    assert syms[0]["children"][0]["name"] == "_inner" and syms[0]["children"][0]["line"] == 6
    assert syms[1]["kind"] == "Module" and syms[1]["line"] == 9
    # call hierarchy：prepare→incoming/outgoing 两步动态会话，根外 calle 标 in_root=false
    ch = json.loads(_call(specs["lsp"], action="call_hierarchy", path="src/pricing.py", line=1, character=10))
    assert ch["available"] is True and ch["items"][0]["name"] == "compute_total" and ch["items"][0]["kind"] == "Function"
    assert ch["incoming"][0]["caller"]["name"] == "build_report"
    assert ch["incoming"][0]["caller"]["path"] == "src/report.py" and ch["incoming"][0]["caller"]["in_root"] is True
    assert ch["incoming"][0]["ranges"] == [{"line": 5, "column": 22}]
    assert ch["outgoing"][0]["callee"]["name"] == "sum" and ch["outgoing"][0]["callee"]["in_root"] is False
    ch_inc = json.loads(_call(specs["lsp"], action="call_hierarchy", path="src/pricing.py", line=1, character=10, direction="incoming"))
    assert "incoming" in ch_inc and "outgoing" not in ch_inc
    # workspace symbols：锚点 didOpen 后工作区查询，双路合并中本例仅 Python 路有锚点
    ws = json.loads(_call(specs["lsp"], action="workspace_symbols", query="compute"))
    assert ws["available"] is True and ws["servers_checked"] == ["pyright-langserver"]
    ws_by_name = {s["name"]: s for s in ws["symbols"]}
    assert ws_by_name["compute_total"]["path"] == "src/pricing.py"
    assert ws_by_name["build_report"]["path"] == "src/report.py"
    assert ws_by_name["compute_total"]["server"] == "pyright-langserver"
    bad_dir = json.loads(_call(specs["lsp"], action="call_hierarchy", path="src/pricing.py", line=1, character=10, direction="sideways"))
    assert "error" in bad_dir
    bad_name = json.loads(_call(specs["lsp"], action="rename", path="src/pricing.py", line=1, character=10, new_name="2bad"))
    assert "error" in bad_name and "标识符" in bad_name["error"]
    # 服务器缺失：不回退假装可用
    monkeypatch.setenv("YOAI_PYRIGHT_LS_BIN", str(tmp_path / "nope.py"))
    hov2 = json.loads(_call(specs["lsp"], action="hover", path="src/pricing.py", line=1, character=10))
    assert hov2["available"] is False and "pyright-langserver" in hov2["notes"][0]
    # 不支持的后缀（.md）：仅支持 Python/TS 的说明（.js 已放行走 TS 服务器）
    (proj / "src" / "note.md").write_text("# hi\n", encoding="utf-8")
    hov3 = json.loads(_call(specs["lsp"], action="hover", path="src/note.md", line=1, character=10))
    assert hov3["available"] is False and "Python 与 TypeScript" in hov3["notes"][0]
    # 两路服务器都缺失：workspace symbols 如实 unavailable 且 notes 点名两边
    monkeypatch.setenv("YOAI_TSLS_BIN", str(tmp_path / "nope3.py"))
    ws2 = json.loads(_call(specs["lsp"], action="workspace_symbols", query="compute"))
    assert ws2["available"] is False and ws2["symbols"] == []
    joined = " ".join(ws2["notes"])
    assert "pyright-langserver" in joined and "typescript-language-server" in joined
    # 坐标 0 起拒绝（工具面是 1 起）
    bad = json.loads(_call(specs["lsp"], action="hover", path="src/pricing.py", line=0, character=10))
    assert "error" in bad


def test_lsp_ts_files_via_env_override(tmp_path, monkeypatch):
    """TS 文件走 typescript-language-server（YOAI_TSLS_BIN 指假服务器）：
    hover/outline 可用且回执标注正确服务器；服务器缺失如实 available=false；
    不支持的后缀仍拒绝。证明语言分流生效（真服务器本机手验另行覆盖）。"""
    from yoai.code_tools import code_tool_specs
    proj = tmp_path / "proj"
    (proj / "src").mkdir(parents=True)
    (proj / "src" / "labels.ts").write_text(
        "export function formatLabel(name: string): string {\n  return name.trim();\n}\n",
        encoding="utf-8")
    fake = tmp_path / "fake_lsp.py"
    fake.write_text(_FAKE_LSP_SERVER, encoding="utf-8")
    monkeypatch.setenv("YOAI_TSLS_BIN", str(fake))
    monkeypatch.setenv("YOAI_PYRIGHT_LS_BIN", str(tmp_path / "nope.py"))
    specs = {s.name: s for s in code_tool_specs(proj)}
    hov = json.loads(_call(specs["lsp"], action="hover", path="src/labels.ts", line=1, character=20))
    assert hov["available"] is True and hov["servers_checked"] == ["typescript-language-server"]
    assert "list[dict]" in hov["hover"]  # 假服务器固定回执（与语言无关的帧协议证明）
    ol = json.loads(_call(specs["lsp"], action="outline", path="src/labels.ts"))
    assert ol["available"] is True and ol["servers_checked"] == ["typescript-language-server"]
    # 服务器缺失：如实回报且点名 typescript-language-server
    monkeypatch.setenv("YOAI_TSLS_BIN", str(tmp_path / "nope2.py"))
    hov2 = json.loads(_call(specs["lsp"], action="hover", path="src/labels.ts", line=1, character=20))
    assert hov2["available"] is False and "typescript-language-server" in hov2["notes"][0]
    # 不支持的后缀（.md）拒绝
    (proj / "src" / "note.md").write_text("# hi\n", encoding="utf-8")
    ol2 = json.loads(_call(specs["lsp"], action="outline", path="src/note.md"))
    assert ol2["available"] is False and "Python 与 TypeScript" in ol2["notes"][0]


_CRASHY_LSP_SERVER = '''
import json, os, sys
def send(obj):
    body = json.dumps(obj).encode()
    sys.stdout.buffer.write(b"Content-Length: %d\\r\\n\\r\\n" % len(body) + body)
    sys.stdout.buffer.flush()
def read_msg():
    length = 0
    line = sys.stdin.buffer.readline()
    if not line:
        return None
    while line not in (b"\\r\\n", b"\\n", b""):
        if line.lower().startswith(b"content-length:"):
            length = int(line.split(b":", 1)[1])
        line = sys.stdin.buffer.readline()
    return json.loads(sys.stdin.buffer.read(length).decode())
while True:
    msg = read_msg()
    if msg is None:
        break
    method, mid = msg.get("method"), msg.get("id")
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": mid, "result": {"capabilities": {}}})
    elif method == "textDocument/hover":
        send({"jsonrpc": "2.0", "id": mid, "result": {"contents": {"kind": "markdown", "value": "alive"}}})
        os._exit(3)  # 回答一次后立刻暴毙，考验池化会话的死亡恢复
    elif method == "shutdown":
        send({"jsonrpc": "2.0", "id": mid, "result": None})
    elif method == "exit":
        break
'''


def test_lsp_pool_reuse_and_crash_recovery(tmp_path, monkeypatch):
    """会话池：连续两次 hover 只起一个服务器进程（复用）；服务器回答后暴毙，
    下一次调用自动换新会话成功；YOAI_LSP_REUSE=0 时每次新建。"""
    import yoai.code_tools.lsp as ct_lsp
    from yoai.code_tools import code_tool_specs
    proj = tmp_path / "proj"
    (proj / "src").mkdir(parents=True)
    (proj / "src" / "pricing.py").write_text(
        "def compute_total(items):\n    return 0\n", encoding="utf-8")
    fake = tmp_path / "fake_lsp.py"
    fake.write_text(_FAKE_LSP_SERVER, encoding="utf-8")
    monkeypatch.setenv("YOAI_PYRIGHT_LS_BIN", str(fake))
    ct_lsp._lsp_pool_close_all()
    made = {"n": 0}
    real_client = ct_lsp._LspClient

    class CountingClient(real_client):
        def __init__(self, *a, **kw):
            made["n"] += 1
            super().__init__(*a, **kw)

    monkeypatch.setattr(ct_lsp, "_LspClient", CountingClient)
    specs = {s.name: s for s in code_tool_specs(proj)}
    for _ in range(2):
        hov = json.loads(_call(specs["lsp"], action="hover", path="src/pricing.py", line=1, character=10))
        assert hov["available"] is True
    assert made["n"] == 1, f"两次 hover 应复用同一会话，实际新建 {made['n']} 次"
    # 文件改动后复用会话经 didChange 刷新（假服务器不敏感内容，只验不报错且仍复用）
    (proj / "src" / "pricing.py").write_text(
        "def compute_total(items: list) -> int:\n    return 0\n", encoding="utf-8")
    hov3 = json.loads(_call(specs["lsp"], action="hover", path="src/pricing.py", line=1, character=10))
    assert hov3["available"] is True and made["n"] == 1
    # 关池复用：REUSE=0 时每次新建
    monkeypatch.setenv("YOAI_LSP_REUSE", "0")
    for _ in range(2):
        hov4 = json.loads(_call(specs["lsp"], action="hover", path="src/pricing.py", line=1, character=10))
        assert hov4["available"] is True
    assert made["n"] == 3, f"REUSE=0 应每次新建，实际累计 {made['n']}"
    monkeypatch.delenv("YOAI_LSP_REUSE")
    ct_lsp._lsp_pool_close_all()
    # 暴毙恢复：换崩溃替身，两次 hover 都应成功（第二次靠换新会话）
    crashy = tmp_path / "crashy_lsp.py"
    crashy.write_text(_CRASHY_LSP_SERVER, encoding="utf-8")
    monkeypatch.setenv("YOAI_PYRIGHT_LS_BIN", str(crashy))
    monkeypatch.setattr(ct_lsp, "_LspClient", real_client)
    for _ in range(2):
        hov5 = json.loads(_call(specs["lsp"], action="hover", path="src/pricing.py", line=1, character=10))
        assert hov5["available"] is True and hov5["hover"] == "alive", hov5
    ct_lsp._lsp_pool_close_all()


def test_whole_file_patch_descriptions_steer_to_patch_text(tmp_path):
    """整文件重写工具的描述须引导小改动用 patch_text（真模型 bench 曾整文件重写小桩）。"""
    from yoai.agent import YoAiAgent
    from yoai.demo_model import DemoModel
    proj = tmp_path / "proj"
    _seed(proj)
    agent = YoAiAgent(model=DemoModel(), data_dir=tmp_path / "data",
                      temporal_memory=False, builtin_tools=True,
                      workspace_root=tmp_path / "ws", project_root=proj)
    specs = {s.name: s for s in agent._all_tool_specs}
    for name in ("file_patch", "proj_patch"):
        assert "patch_text" in (specs[name].description or ""), name
