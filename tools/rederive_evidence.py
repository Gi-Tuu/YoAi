"""按 2026-11-27 的新口径重新整理历史证据（默认只预览，加 --apply 才写入）。

新代码只影响以后的证据；历史证据还是旧结果，看板要等很久才恢复。这个脚本把能用**同一套规则**
确定的部分补过来，多条规则各自独立、可重复运行（已处理的不会重复改）：

1. **验收**：旧组合验收器把"工具收据全部成功 + 记忆断言不适用"记成 ``partial``。
   只改同时满足以下条件的：status=partial、reason 是旧组合器原话、至少一条收据且每条都 ok=True。
   推理：默认验收器只有收据和记忆断言两个；收据全成功时，只有"断言不适用"才会合成 partial。
   改动记在 ``verification.rederived``。
2. **网关错误**：最终回复以"[模型网关错误]"开头、却没有错误记录的，补一条 stage=gateway 的错误
   （带 ``rederived: true``）。规则与 ``evidence/tags.py::gateway_error`` 相同。
3. **能力标签**：按新词典重算原话标签（只增不删），再按真实工具调用补标签，接话短句继承同会话
   上一条的标签。规则与 ``evidence/tags.py::enrich_tags`` 相同，来源写进 ``tag_sources``。
   ``task_fingerprint`` 不变。
6. **只读工具 unknown 收据**（2026-12-12）：与 ``verification/verifiers.py`` 的
   ``ReceiptVerifier`` 同口径——只读工具没有副作用，handler 抛错/超时记 unknown 时
   结果可确定地当失败。只认 status=unknown/partial 且收据 detail 里 tool 在只读名单、
   status=unknown、ok 为 None 的；写工具 unknown 保持无法判定。改动记在 ``rederived``。

写入前自动备份 evidence.json。

用法（**先关掉 YoAi**：运行中的 YoAi 内存里还有旧数据，下次写证据会把改动覆盖掉）：
    python tools/rederive_evidence.py                       # 预览 dist/output
    python tools/rederive_evidence.py --data-dir output     # 预览其他数据目录
    python tools/rederive_evidence.py --apply               # 写入（先备份）
"""

from __future__ import annotations

import argparse
import copy
import importlib.util
import json
import os
import re
import shutil
import sys
import tempfile
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OLD_PARTIAL_REASON = "部分验收器确认达成、部分未确认"
RULE_VERIFICATION = "receipts_all_ok_and_assertion_not_applicable"


def _load(rel: str, name: str):
    """直接按文件加载纯函数模块，避开 yoai 包对 Core 的依赖。

    加载前必须注册进 sys.modules：Python 3.13 的 dataclasses 在解析字符串注解时
    会按 ``cls.__module__`` 反查该模块，未注册会拿到 None 并抛 AttributeError
    （fingerprint.py 的 TaskFingerprint 是 frozen dataclass，会命中这条路径）。
    """
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    previous = sys.modules.get(name)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        if previous is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = previous
        raise
    return module


def load_rules():
    return (_load("src/yoai/evidence/outcome.py", "yoai_outcome_standalone"),
            _load("src/yoai/evidence/tags.py", "yoai_tags_standalone"),
            _load("src/yoai/evolution/fingerprint.py", "yoai_fingerprint_standalone"))


# ---- 规则 1：验收 ----
def provably_success(verification: dict) -> bool:
    if not isinstance(verification, dict) or verification.get("status") != "partial":
        return False
    if verification.get("reason") != OLD_PARTIAL_REASON:
        return False
    receipts = [e for e in verification.get("evidence") or []
                if isinstance(e, dict) and e.get("kind") == "receipt"]
    return bool(receipts) and all(r.get("ok") is True for r in receipts)


def rederive_verification(data: dict, now: str) -> list[str]:
    changed = []
    for ev_id, ev in (data.get("evidence") or {}).items():
        v = ev.get("verification")
        if not provably_success(v):
            continue
        v["rederived"] = {"from_status": v["status"], "from_reason": v.get("reason", ""),
                          "rule": RULE_VERIFICATION, "at": now}
        v["status"] = "verified_success"
        v["reason"] = "全部工具收据成功；记忆断言不适用（按 2026-11-27 新口径重新判定）"
        changed.append(ev_id)
    return changed


# ---- 规则 2：网关错误 ----
def rederive_gateway(data: dict, tags_mod) -> list[str]:
    changed = []
    for ev_id, ev in (data.get("evidence") or {}).items():
        errors = list(ev.get("errors") or [])
        if any(isinstance(e, dict) and e.get("stage") == "gateway" for e in errors):
            continue
        gw = tags_mod.gateway_error(ev.get("final_text_preview") or "")
        if gw is None:
            continue
        gw["rederived"] = True
        errors.append(gw)
        ev["errors"] = errors
        changed.append(ev_id)
    return changed


# ---- 规则 4：门控拦下的记忆写入，补回 blocked_tools ----
# 2026-12-09：Core 对被门控拒绝的调用不发 TOOL_CALL，采集器拿不到工具名，
# 那一轮证据就掉进 (untagged)。修复后新证据会单独存 blocked_tools；
# 但**修复前**采到的历史证据没有这个字段，只能从验收原因里回收——
# 原因里记着每条收据的 "工具名: 状态"，被门控拦下的记忆写入是 not_started。
# 只认 remember_fact / remember_event：这两个工具的 handler 前置拒绝路径只有
# 长期记忆门控（权限上它们在自动放行名单里），不会和权限拒绝混在一起。
GATE_TOOLS = ("remember_fact", "remember_event")
_RECEIPT_IN_REASON = re.compile(r"([a-z_]+): (not_started|failed|unknown)")


def rederive_blocked_tools(data: dict) -> list[str]:
    changed = []
    for ev_id, ev in (data.get("evidence") or {}).items():
        if ev.get("blocked_tools"):
            continue
        v = ev.get("verification") or {}
        reason = str(v.get("reason") or "")
        found = [t for t, status in _RECEIPT_IN_REASON.findall(reason)
                 if t in GATE_TOOLS and status == "not_started"]
        if not found:
            continue
        ev["blocked_tools"] = sorted(set(found))
        changed.append(ev_id)
    return changed


# ---- 规则 5：疑问句造成的假失败，改回无法判定 ----
# 2026-12-09 采样复现："再写一段，讲讲为什么聊天记录需要脱敏"——"记录"是普通名词，
# "为什么"的"为"被当成系词 → 抽出整句问句当待核对的值 → 个人事实里没有 →
# verified_failure。问句不是写入要求，应判 not_verifiable（不进分母）。
RULE_QUESTION = "question_is_not_a_memory_write"
_ASSERT_FAIL = re.compile(r"^状态断言失败：目标值\s*\[?")
# 与 src/yoai/verification/context_assertion.py 的 _QUESTION 保持一致
# （那个模块依赖 Core，不能像 tags.py 那样独立加载，所以这里照抄一份）。
_QUESTION_RE = re.compile(
    r"为什么|为何|什么是|怎么|如何|哪些|哪个|哪种|是否|是不是|有没有|多少|多久|多长"
    r"|[？?]"
)


def rederive_question_failures(data: dict, now: str) -> list[str]:
    changed = []
    for ev_id, ev in (data.get("evidence") or {}).items():
        v = ev.get("verification")
        if not isinstance(v, dict) or v.get("status") != "verified_failure":
            continue
        reason = str(v.get("reason") or "")
        if not _ASSERT_FAIL.match(reason):
            continue
        task = str(ev.get("task") or "")
        if not _QUESTION_RE.search(task):
            continue
        v["rederived"] = {"from_status": v["status"], "from_reason": reason,
                          "rule": RULE_QUESTION, "at": now}
        v["status"] = "not_verifiable"
        v["reason"] = "目标是疑问句，不是长期记忆写入要求（按 2026-12-09 新口径改判为无法判定）"
        v["confidence"] = 0.0
        changed.append(ev_id)
    return changed


# ---- 规则 6：只读工具 unknown 收据改判失败 ----
# 与 src/yoai/verification/verifiers.py::ReceiptVerifier 同口径（2026-12-12）。
# 只读名单照抄 src/yoai/bootstrap.py 的 READONLY_ALLOWED（test_rederive_evidence 里有
# 名单一致性守护测试，两边对不齐会红）。
READONLY_TOOLS = frozenset({
    "all_topics", "events_between", "facts_by_tag", "list_facts", "list_goals",
    "recall_fact", "related_events", "summarize_theme",
    "file_list", "file_read", "web_search", "web_fetch", "now", "recent_events",
    "list_tools", "find_tools", "get_task_plan", "file_ro_list", "file_ro_read", "proj_list", "proj_read",
    "grep_search", "glob_files", "git_status", "git_diff", "file_outline",
    "search_symbols", "find_references", "lsp_diagnostics", "lsp_hover", "lsp_definition",
    "lsp_references", "lsp_rename", "lsp_outline", "lsp_call_hierarchy", "lsp_workspace_symbols",
    "schedule_list", "schedule_runs",
    # 电脑操作/Blender 只读感知（与 bootstrap.READONLY_ALLOWED 同步，有守护测试）
    "screen_info", "screen_capture", "window_list", "desktop_tree",
    "blender_info", "blender_inspect",
})
RULE_READONLY_UNKNOWN = "readonly_unknown_is_failure"


def rederive_readonly_unknown(data: dict, now: str) -> list[str]:
    changed = []
    for ev_id, ev in (data.get("evidence") or {}).items():
        v = ev.get("verification")
        if not isinstance(v, dict) or v.get("status") not in ("unknown", "partial"):
            continue
        receipts = [e for e in v.get("evidence") or []
                    if isinstance(e, dict) and e.get("kind") == "receipt"]
        n_read_unknown = sum(
            1 for r in receipts
            if r.get("ok") is None
            and (r.get("detail") or {}).get("tool") in READONLY_TOOLS
            and (r.get("detail") or {}).get("status") == "unknown")
        if not n_read_unknown:
            continue
        summaries = "；".join(str(r.get("summary") or "") for r in receipts[:5])
        v["rederived"] = {"from_status": v["status"], "from_reason": v.get("reason", ""),
                           "rule": RULE_READONLY_UNKNOWN, "at": now}
        v["status"] = "verified_failure"
        v["confidence"] = 0.9
        v["reason"] = (f"存在失败的工具收据：{summaries}"
                        f"（其中只读工具 unknown 按失败计：{n_read_unknown} 次）")
        changed.append(ev_id)
    return changed


# ---- 规则 3：能力标签 ----
def rederive_tags(data: dict, tags_mod, fp_mod) -> list[str]:
    evidence = data.get("evidence") or {}
    by_session: dict[str, list[tuple[str, dict]]] = defaultdict(list)
    for ev_id, ev in evidence.items():
        by_session[ev.get("session_id", "")].append((ev_id, ev))
    changed = []
    for session_id, rows in by_session.items():
        rows.sort(key=lambda kv: str(kv[1].get("created_at", "")))
        previous: tuple[str, ...] = ()
        for ev_id, ev in rows:
            old_tags = tuple(ev.get("fingerprint_tags") or ())
            text_tags = tuple(sorted(set(old_tags) | set(fp_mod.fingerprint(ev.get("task", "")).tags)))
            prev = previous if session_id else ()
            # blocked_tools：被门控拦下的调用没有 TOOL_CALL 事件，只能从
            # 证据里单独存的字段补回来（2026-12-09）。
            tags, sources = tags_mod.enrich_tags(ev.get("task", ""), text_tags,
                                                 ev.get("tool_calls") or (), prev,
                                                 ev.get("blocked_tools") or ())
            # 旧标签原本就来自原话；已有来源记录的保留（例如新代码写的 inherited）
            for tag, src in (ev.get("tag_sources") or {}).items():
                if tag in sources:
                    sources[tag] = src
            if tuple(tags) != old_tags or dict(ev.get("tag_sources") or {}) != sources:
                ev["fingerprint_tags"] = list(tags)
                ev["tag_sources"] = sources
                changed.append(ev_id)
            if ev.get("sample_class", "evolution") == "evolution":
                previous = tuple(tags)
    return changed


def summarize(items, outcome_mod) -> dict[str, tuple[int, int, int]]:
    buckets: dict[str, list[dict]] = defaultdict(list)
    for ev in items:
        if ev.get("sample_class", "evolution") != "evolution":
            continue
        for tag in ev.get("fingerprint_tags") or ["(无标签)"]:
            buckets[tag].append(ev)
        buckets["(全部)"].append(ev)
    return {tag: outcome_mod.tally(rows) for tag, rows in buckets.items()}


def _print_table(title: str, table: dict[str, tuple[int, int, int]]) -> None:
    print(title)
    print(f"  {'标签':12} {'样本':>4} {'可判定':>6} {'无法判定':>8} {'成功':>4} {'成功率':>7}")
    for tag, (ok, dec, und) in sorted(table.items(), key=lambda kv: -(kv[1][1] + kv[1][2])):
        rate = f"{ok / dec:.1%}" if dec else "—"
        print(f"  {tag:12} {dec + und:>4} {dec:>6} {und:>8} {ok:>4} {rate:>7}")


def _write(path: Path, data: dict) -> None:
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".yoai-evidence-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2, sort_keys=True)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="按新口径重新整理历史证据")
    parser.add_argument("--data-dir", type=Path, default=ROOT / "dist" / "output")
    parser.add_argument("--apply", action="store_true", help="写入（会先备份）")
    args = parser.parse_args(argv)

    path = args.data_dir / "evidence" / "evidence.json"
    if not path.exists():
        print(f"没有找到 {path}")
        return 1
    data = json.loads(path.read_text(encoding="utf-8"))
    outcome_mod, tags_mod, fp_mod = load_rules()
    before = copy.deepcopy(list((data.get("evidence") or {}).values()))

    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    c0 = rederive_blocked_tools(data)
    c1 = rederive_verification(data, now)
    c2 = rederive_gateway(data, tags_mod)
    c3 = rederive_tags(data, tags_mod, fp_mod)
    c4 = rederive_question_failures(data, now)
    c5 = rederive_readonly_unknown(data, now)
    after = list((data.get("evidence") or {}).values())

    print(f"证据 {len(before)} 条。将修改：门控补标签 {len(c0)} 条 · 验收 {len(c1)} 条 · "
          f"网关错误 {len(c2)} 条 · 标签 {len(c3)} 条 · 疑问句假失败 {len(c4)} 条 · "
          f"只读unknown失败 {len(c5)} 条\n")
    _print_table("修改前（已按新统计口径算，无法判定不进分母）：", summarize(before, outcome_mod))
    print()
    _print_table("修改后：", summarize(after, outcome_mod))
    sources = Counter(src for ev in after for src in (ev.get("tag_sources") or {}).values())
    print(f"\n标签来源：{dict(sources)}")

    if not args.apply:
        print("\n只是预览，没有写入。确认后先关掉 YoAi，再加 --apply 运行。")
        return 0
    if not (c0 or c1 or c2 or c3 or c4 or c5):
        print("\n没有需要改的记录。")
        return 0
    backup = path.with_name(f"{path.name}.bak-rederive-{datetime.now():%Y%m%d%H%M%S}")
    shutil.copyfile(path, backup)   # 只备份内容
    _write(path, data)
    print(f"\n已写入；备份：{backup}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
