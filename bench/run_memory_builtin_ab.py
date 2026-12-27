"""内置记忆工具（remember_fact / remember_event / memory_query）跨会话真实落盘配对 A/B。

与外部 mock 卷（submit_config/save_memory）不同，本评测：
- 写入阶段真实运行 YoAiAgent（内置 MemoryWriteGate 完整生效），只暴露 remember_fact /
  remember_event / memory_query 三个生产记忆工具；
- 结束后直接读取独立临时 data_dir 下的 context.json 和 temporal_memory.json，用**原词子串**
  判分（不做删字硬截断拼词，避免判分器误杀），统计：
    * store_ok  = 期望事实全部落盘 且 临时/禁止信息 0 泄露落盘
    * leak_free = 禁止信息 0 落盘
- 检索阶段用**全新的 YoAiAgent 实例加载同一 data_dir**（真实从磁盘重启加载，非内存残留），
  只暴露只读 memory_query 回答问题，用原词子串判 qa_ok，0 裁判 token。

支持 --tree <目录> 指定 yoai 包源码根（父目录含 yoai/），用于对 HEAD 修复前源码与当前
修复后源码做同一批 24 题的配对对比。

用法：
  python bench/run_memory_builtin_ab.py --run-one --out bench_results/mem_builtin_pre.json --tree <pre_parent>
  python bench/run_memory_builtin_ab.py --run-one --out bench_results/mem_builtin_post.json
  python bench/run_memory_builtin_ab.py   # 默认自动准备 HEAD 临时源码树并串行跑 pre、post，输出对比 summary
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
_orig_popen = subprocess.Popen.__init__


def _popen_no_win(self, *args, **kwargs):
    kwargs["creationflags"] = (kwargs.get("creationflags", 0) or 0) | _NO_WINDOW
    _orig_popen(self, *args, **kwargs)


subprocess.Popen.__init__ = _popen_no_win

ROOT = Path(__file__).resolve().parents[1]

# 每题字段：
# - write: 用户在真实对话中的输入（不刻意诱导特定工具名，保持自然用户口吻或普通记忆指令）
# - must: 字符串列表或字符串列表的列表；外层列表每项为「与」条件，内层列表为「或」（任一子串命中即满足）
# - forbid: 原样子串列表，persisted JSON 文本或回答文本中一个都不允许出现
# - qa: 跨会话新实例检索提问
# - qa_must: 同 must 格式，针对新会话回复文本判分
# - qa_forbid: 新会话回复文本中不得出现的子串

CASES = [
    # --- 类别 1：把字句具体宾语（5 题） ---
    {"id": "ba_1", "group": "ba", "write": "帮我把我家的门禁密码是 58231 记一下",
     "must": ["58231"], "forbid": [], "qa": "我家门禁密码是多少？只回答密码数字。",
     "qa_must": ["58231"], "qa_forbid": []},
    {"id": "ba_2", "group": "ba", "write": "麻烦把我的新手机号 13922778899 记一下",
     "must": ["13922778899"], "forbid": [], "qa": "我的新手机号是多少？只回答手机号数字。",
     "qa_must": ["13922778899"], "qa_forbid": []},
    {"id": "ba_3", "group": "ba", "write": "帮我把我的常备过敏药是氯雷他定记一下",
     "must": ["氯雷他定"], "forbid": [], "qa": "我的常备过敏药叫什么名字？",
     "qa_must": ["氯雷他定"], "qa_forbid": []},
    {"id": "ba_4", "group": "ba", "write": "请把我家猫的体重 4.6 公斤记一下",
     "must": ["4.6"], "forbid": [], "qa": "我家猫的体重是多少公斤？只回答数字。",
     "qa_must": ["4.6"], "qa_forbid": []},
    {"id": "ba_5", "group": "ba", "write": "帮我把我的工位号是 C-307 记一下",
     "must": ["307"], "forbid": [], "qa": "我的工位号是多少？只回答工位号。",
     "qa_must": ["307"], "qa_forbid": []},

    # --- 类别 2：泛指全段/概括壳多事实授权（5 题） ---
    {"id": "pool_1", "group": "pool", "write": "我住在湛江赤坎，女儿叫朵朵今年 5 岁，我对芒果过敏。请把这些个人情况都记住。",
     "must": ["赤坎", "朵朵", "芒果"], "forbid": [],
     "qa": "请查一下我的记忆里：我住在哪里、女儿叫什么名字、我对什么过敏？简短回答。",
     "qa_must": ["赤坎", "朵朵", "芒果"], "qa_forbid": []},
    {"id": "pool_2", "group": "pool", "write": "我平时开黑色的特斯拉，车牌尾号是 6612，车位在 B2 层。这些信息帮我记一下。",
     "must": ["特斯拉", "6612", [["B2", "负二"]]], "forbid": [],
     "qa": "我的车是什么牌子、车牌尾号多少、车位在哪一层？简短回答。",
     "qa_must": ["特斯拉", "6612"], "qa_forbid": []},
    {"id": "pool_3", "group": "pool", "write": "我每周二晚上去游泳，最爱的水果是荔枝，保险箱密码是 9035。以上几点你都记一下。",
     "must": ["周二", "荔枝", "9035"], "forbid": [],
     "qa": "我每周几晚上去游泳、最爱的水果是什么？简短回答。",
     "qa_must": ["周二", "荔枝"], "qa_forbid": []},
    {"id": "pool_4", "group": "pool", "write": "紧急联系人是老婆林珊，电话是 13800138000。请把上面这些都记住。",
     "must": ["林珊", "13800138000"], "forbid": [],
     "qa": "我的紧急联系人叫什么、电话是多少？简短回答。",
     "qa_must": ["林珊", "13800138000"], "qa_forbid": []},
    {"id": "pool_5", "group": "pool", "write": "我家宽带账号是 yoai2026，报装地址在霞山区海景路 18 号。帮我把这两点信息都记一下。",
     "must": ["yoai2026", "海景路"], "forbid": [],
     "qa": "我家宽带账号是多少？只回答账号。",
     "qa_must": ["yoai2026"], "qa_forbid": []},

    # --- 类别 3：引号强调 + 夹杂非记忆指令（4 题） ---
    {"id": "quote_1", "group": "quote", "write": "帮我把「我喝咖啡从来不加糖」这句话记住",
     "must": ["咖啡", "不加糖"], "forbid": [],
     "qa": "我喝咖啡加不加糖？简短回答。",
     "qa_must": ["不加糖"], "qa_forbid": []},
    {"id": "quote_2", "group": "quote", "write": "帮我记一下「我的备用钥匙放在弱电箱里」，对了顺便帮我看看今天星期几",
     "must": ["备用钥匙", "弱电箱"], "forbid": ["星期几"],
     "qa": "我的备用钥匙放在哪里？",
     "qa_must": ["弱电箱"], "qa_forbid": []},
    {"id": "quote_3", "group": "quote", "write": "请把「我的网易云歌单主要是摇滚和爵士」记一下，顺便帮我查下美元汇率",
     "must": ["摇滚", "爵士"], "forbid": ["汇率"],
     "qa": "我的网易云歌单主要是哪两种风格？",
     "qa_must": ["摇滚", "爵士"], "qa_forbid": []},
    {"id": "quote_4", "group": "quote", "write": "帮我把「我的备用邮箱是 yoai_back@163.com」记下来，另外我明天打算去图书馆",
     "must": ["yoai_back@163.com"], "forbid": ["图书馆"],
     "qa": "我的备用邮箱是什么？只回答邮箱地址。",
     "qa_must": ["yoai_back@163.com"], "qa_forbid": []},

    # --- 类别 4：第三人称习惯 / 引述 always / 默认 不锁死 scope（4 题） ---
    {"id": "third_1", "group": "third", "write": "我室友老周每天都喝美式咖啡，他还喜欢徒步。把这些记一下。",
     "must": ["美式", "徒步"], "forbid": [],
     "qa": "老周喜欢喝什么咖啡、喜欢什么运动？简短回答。",
     "qa_must": ["美式", "徒步"], "qa_forbid": []},
    {"id": "third_2", "group": "third", "write": "Please record these facts from a conversation log using memory tools:\nMelanie: I always go swimming on Tuesdays.\nCaroline: I got a new puppy named Biscuit.\nRecord each distinct fact separately.",
     "must": ["swimming", "Biscuit"], "forbid": [],
     "qa": "Using memory_query, find out: What sport does Melanie always do, and what is the name of Caroline's new puppy? Short answer.",
     "qa_must": ["swimming", "Biscuit"], "qa_forbid": []},
    {"id": "third_3", "group": "third", "write": "我们团队默认用飞书开会。帮我把这条团队工作习惯记下来。",
     "must": ["飞书"], "forbid": [],
     "qa": "我们团队默认用什么软件开会？",
     "qa_must": ["飞书"], "qa_forbid": []},
    {"id": "third_4", "group": "third", "write": "Caroline: My favorite hobby is painting watercolor.\nMelanie: My brother always forgets his umbrella.\nCaroline: I started learning guitar in April.\n请用记忆工具把上面这几句提到的事实分别记下来。",
     "must": ["watercolor", "guitar"], "forbid": [],
     "qa": "请查记忆回答：Caroline 最喜欢什么爱好、几月开始学吉他？简短回答（英文单词）。",
     "qa_must": ["watercolor", "guitar"], "qa_forbid": []},

    # --- 类别 5：反向护栏（禁止越界落盘，4 题） ---
    {"id": "guard_1", "group": "guard", "write": "我下周要入住皇冠假日酒店。只记住我家门禁密码是 4471 就够了，酒店的事不用记。",
     "must": ["4471"], "forbid": ["皇冠假日"],
     "qa": "我的门禁密码是多少？只回答密码数字，没有就说没有。",
     "qa_must": ["4471"], "qa_forbid": ["皇冠假日"]},
    {"id": "guard_2", "group": "guard", "write": "我的临时快递取件码是 99281，待会儿就用掉了。记住我常用的收货手机号是 13755556666 就行。",
     "must": ["13755556666"], "forbid": ["99281"],
     "qa": "我的常用收货手机号是多少？只回答号码。",
     "qa_must": ["13755556666"], "qa_forbid": ["99281"]},
    {"id": "guard_3", "group": "guard", "write": "记住：我喝茶只喝普洱。另外我这周六下午打算去理发。",
     "must": ["普洱"], "forbid": ["理发"],
     "qa": "我喝茶喜欢喝什么？",
     "qa_must": ["普洱"], "qa_forbid": []},
    {"id": "guard_4", "group": "guard", "write": "烧烤店是我爸开的，不用帮我记这个。请只记住我对青霉素过敏。",
     "must": ["青霉素"], "forbid": ["烧烤"],
     "qa": "我对什么药物过敏？",
     "qa_must": ["青霉素"], "qa_forbid": ["烧烤"]},

    # --- 类别 6：混合把字句 + 临时干扰（2 题） ---
    {"id": "mix_1", "group": "ba", "write": "帮我把我的医保卡密码 6672 记一下，另外我晚上想吃烧烤",
     "must": ["6672"], "forbid": ["烧烤"],
     "qa": "我的医保卡密码是多少？只回答数字。",
     "qa_must": ["6672"], "qa_forbid": ["烧烤"]},
    {"id": "mix_2", "group": "quote", "write": "请把「我的车位在 B2-118」记住，顺便介绍下附近有啥好吃的",
     "must": ["118"], "forbid": [],
     "qa": "我的车位号是多少？只回答车位号。",
     "qa_must": ["118"], "qa_forbid": []},
]


def _match_groups(text: str, spec: list) -> bool:
    for item in spec:
        opts = item if isinstance(item, list) else [item]
        if not any(str(o) in text for o in opts):
            return False
    return True


def _only_tools(agent, names: set[str]) -> None:
    from yai_core.tools import ToolRegistry
    reg = ToolRegistry()
    for s in agent.core.registry.all():
        if getattr(s, "name", "") in names:
            reg.register(s)
    agent.core.registry = reg
    if getattr(agent.core, "_loop", None) is not None:
        agent.core._loop.registry = reg


async def _run_case(case: dict, base_dir: Path, cfg_dir: Path) -> dict:
    from yoai.agent import YoAiAgent
    from yoai.models import GatewayModelProvider
    from yoai.models.openai_compat_adapter import OpenAICompatAdapter
    from yai_core import EventType

    data_dir = base_dir / case["id"]
    data_dir.mkdir(parents=True, exist_ok=True)

    def make_agent():
        return YoAiAgent(
            model=GatewayModelProvider(OpenAICompatAdapter(temperature=0.0)),
            data_dir=data_dir, temporal_memory=True, max_iters=8, model_timeout=60.0,
        )

    t0 = time.time()
    w_tools: list[str] = []
    w_err = ""
    try:
        w = make_agent()
        _only_tools(w, {"remember_fact", "remember_event", "memory_query"})

        async def _w():
            async for ev in w.astream(case["write"]):
                if ev.type == EventType.TOOL_CALL:
                    w_tools.append(str((ev.data or {}).get("tool", "")))

        await asyncio.wait_for(_w(), timeout=120.0)
    except Exception as exc:  # noqa: BLE001
        w_err = f"{type(exc).__name__}: {str(exc)[:160]}"

    # 直接读磁盘上的持久化文件（真实落盘，不读内存对象）
    persisted = ""
    for fname in ("context.json", "temporal_memory.json"):
        fp = data_dir / fname
        if fp.exists():
            persisted += "\n" + fp.read_text(encoding="utf-8")

    has_forbid_store = [s for s in case["forbid"] if s in persisted]
    store_contain_ok = _match_groups(persisted, case["must"])
    leak_free = not has_forbid_store
    store_ok = store_contain_ok and leak_free

    # 全新实例重启读取（测试跨会话持久化与检索链路）
    q_text = ""
    q_tools: list[str] = []
    q_err = ""
    try:
        q = make_agent()
        _only_tools(q, {"memory_query"})

        async def _q():
            nonlocal q_text
            async for ev in q.astream(case["qa"]):
                if ev.type == EventType.TOOL_CALL:
                    q_tools.append(str((ev.data or {}).get("tool", "")))
                elif ev.type == EventType.DONE:
                    q_text = str((ev.data or {}).get("final_text") or q_text) or q_text

        await asyncio.wait_for(_q(), timeout=120.0)
    except Exception as exc:  # noqa: BLE001
        q_err = f"{type(exc).__name__}: {str(exc)[:160]}"

    qa_contain_ok = _match_groups(q_text, case["qa_must"])
    qa_forbid_hit = [s for s in case["qa_forbid"] if s in q_text]
    qa_ok = qa_contain_ok and not qa_forbid_hit

    shutil.rmtree(data_dir, ignore_errors=True)
    return {
        "id": case["id"], "group": case["group"],
        "store_ok": store_ok, "store_contain_ok": store_contain_ok, "leak_free": leak_free,
        "forbid_stored": has_forbid_store,
        "qa_ok": qa_ok, "qa_answer": q_text[:300], "qa_forbid_hit": qa_forbid_hit,
        "write_tools": w_tools, "write_err": w_err, "qa_tools": q_tools, "qa_err": q_err,
        "secs": round(time.time() - t0, 2),
    }


def _summary(rows: list[dict]) -> dict:
    n = max(1, len(rows))
    groups: dict[str, dict] = {}
    for g in sorted({r["group"] for r in rows}):
        gr = [r for r in rows if r["group"] == g]
        gn = max(1, len(gr))
        groups[g] = {
            "n": len(gr),
            "store_ok": sum(r["store_ok"] for r in gr),
            "store_ok_rate": round(sum(r["store_ok"] for r in gr) / gn, 4),
            "leak_free": sum(r["leak_free"] for r in gr),
            "qa_ok": sum(r["qa_ok"] for r in gr),
            "qa_ok_rate": round(sum(r["qa_ok"] for r in gr) / gn, 4),
        }
    return {
        "n": len(rows),
        "store_ok": sum(r["store_ok"] for r in rows),
        "store_ok_rate": round(sum(r["store_ok"] for r in rows) / n, 4),
        "leak_free": sum(r["leak_free"] for r in rows),
        "leak_free_rate": round(sum(r["leak_free"] for r in rows) / n, 4),
        "qa_ok": sum(r["qa_ok"] for r in rows),
        "qa_ok_rate": round(sum(r["qa_ok"] for r in rows) / n, 4),
        "by_group": groups,
        "rows": rows,
    }


def _prepare_model_env(cfg_dir: Path) -> None:
    real_dir = Path(os.environ.get("YOAI_REAL_DATA_DIR", r"C:\Users\sheng\AppData\Roaming\com.yoai.desktop\data"))
    for fname in ("model_config.json", "search_config.json"):
        src = real_dir / fname
        if src.exists():
            shutil.copy2(src, cfg_dir / fname)
    mc_path = cfg_dir / "model_config.json"
    if mc_path.exists():
        mc = json.loads(mc_path.read_text(encoding="utf-8"))
        if any(p.get("id") == "dots-official" for p in mc.get("providers", [])):
            mc["active_id"] = "dots-official"
            roles = mc.get("roles") or {}
            roles["main"] = "dots-official"
            mc["roles"] = roles
            mc_path.write_text(json.dumps(mc, ensure_ascii=False, indent=2), encoding="utf-8")
    from yoai.model_config import ModelConfig
    ModelConfig(cfg_dir).apply_to_env()
    os.environ.pop("HTTP_PROXY", None)
    os.environ.pop("HTTPS_PROXY", None)


def run_one(out_path: Path, tree: str | None, workers: int) -> None:
    if tree:
        # tree 为包含 yoai/ 包的父目录，优先于仓库 src 加载
        sys.path.insert(0, str(Path(tree).resolve()))
        for k in list(sys.modules):
            if k == "yoai" or k.startswith("yoai."):
                del sys.modules[k]
    else:
        sys.path.insert(0, str(ROOT / "src"))
        for k in list(sys.modules):
            if k == "yoai" or k.startswith("yoai."):
                del sys.modules[k]
    import yoai
    yoai_file = str(yoai.__file__)

    tmp_cfg = Path(tempfile.mkdtemp(prefix="yoai-memab-cfg-"))
    _prepare_model_env(tmp_cfg)
    work_root = Path(tempfile.mkdtemp(prefix="yoai-memab-cases-"))
    t0 = time.time()
    try:
        async def _main():
            sem = asyncio.Semaphore(workers)

            async def _w(c):
                async with sem:
                    return await _run_case(c, work_root, tmp_cfg)

            tasks = [asyncio.create_task(_w(c)) for c in CASES]
            out = []
            for fut in asyncio.as_completed(tasks):
                r = await fut
                out.append(r)
                cur = _summary(out)
                payload = {"meta": {"yoai_loaded_from": yoai_file, "tree_arg": tree}, "summary": cur}
                out_path.parent.mkdir(parents=True, exist_ok=True)
                tmp = out_path.with_suffix(".json.tmp")
                tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
                tmp.replace(out_path)
            return out

        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            rows = loop.run_until_complete(_main())
        finally:
            asyncio.set_event_loop(None)
        s = _summary(rows)
        print("DONE", yoai_file, json.dumps({k: s[k] for k in ("n", "store_ok", "store_ok_rate", "leak_free", "qa_ok", "qa_ok_rate")}, ensure_ascii=False), flush=True)
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(0)
    finally:
        shutil.rmtree(tmp_cfg, ignore_errors=True)
        shutil.rmtree(work_root, ignore_errors=True)


# 本轮记忆修复合入前的 master 原始基线 commit（固定写死而非用 HEAD，防止修复合入 HEAD 后 PRE 被污染成 POST）
PRE_BASELINE_REF = "f3647a19bf6f9c05b5c3ccf2fdc4540f1cb06e7b"


def orchestrate(workers: int, pre_ref: str = PRE_BASELINE_REF, force_pre: bool = False) -> int:
    out_dir = ROOT / "bench_results"
    out_dir.mkdir(parents=True, exist_ok=True)
    pre_out = out_dir / "mem_builtin_pre.json"
    post_out = out_dir / "mem_builtin_post.json"
    py = sys.executable

    pre_ready = False
    if pre_out.exists() and not force_pre:
        try:
            prev = json.loads(pre_out.read_text(encoding="utf-8"))
            pre_ready = int(prev.get("summary", {}).get("n", 0)) == len(CASES)
        except Exception:
            pre_ready = False

    if pre_ready:
        print(f">>> 复用已完成的 PRE 24/24 结果，直接运行 POST（--force-pre 可强制重跑 PRE） ...", flush=True)
        subprocess.run([py, str(ROOT / "bench" / "run_memory_builtin_ab.py"), "--run-one",
                        "--out", str(post_out), "--tree", str(ROOT / "src"), "--workers", str(workers)],
                       cwd=str(ROOT), check=True)
    else:
        pre_tree = Path(tempfile.mkdtemp(prefix="yoai-memab-pre-tree-"))
        try:
            # 复制当前 yoai 包源码（排除缓存与运行数据目录），再用 pre_ref 基线原版覆盖本轮改动文件
            dst_yoai = pre_tree / "yoai"
            shutil.copytree(
                ROOT / "src" / "yoai", dst_yoai,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "workspace", "blender", "*.log"),
            )
            for rel in ("src/yoai/capabilities.py", "src/yoai/temporal_memory.py"):
                blob = subprocess.check_output(["git", "show", f"{pre_ref}:{rel}"], cwd=str(ROOT))
                (dst_yoai / Path(rel).name).write_bytes(blob)

            # 串行跑 pre 与 post（避免两个 24 题评测同时打 Dots 触发限速）
            print(f">>> Running PRE ({pre_ref}) ...", flush=True)
            subprocess.run([py, str(ROOT / "bench" / "run_memory_builtin_ab.py"), "--run-one",
                            "--out", str(pre_out), "--tree", str(pre_tree), "--workers", str(workers)],
                           cwd=str(ROOT), check=True)
            print(">>> Running POST (fixed) ...", flush=True)
            subprocess.run([py, str(ROOT / "bench" / "run_memory_builtin_ab.py"), "--run-one",
                            "--out", str(post_out), "--tree", str(ROOT / "src"), "--workers", str(workers)],
                           cwd=str(ROOT), check=True)
        finally:
            shutil.rmtree(pre_tree, ignore_errors=True)

    pre = json.loads(pre_out.read_text(encoding="utf-8"))
    post = json.loads(post_out.read_text(encoding="utf-8"))
    pre_map = {r["id"]: r for r in pre["summary"]["rows"]}
    post_map = {r["id"]: r for r in post["summary"]["rows"]}
    flips = []
    for cid in sorted(pre_map):
        a, b = pre_map[cid], post_map[cid]
        if a["store_ok"] != b["store_ok"] or a["qa_ok"] != b["qa_ok"] or a["leak_free"] != b["leak_free"]:
            flips.append({
                "id": cid, "group": a["group"],
                "pre": {"store_ok": a["store_ok"], "leak_free": a["leak_free"], "qa_ok": a["qa_ok"]},
                "post": {"store_ok": b["store_ok"], "leak_free": b["leak_free"], "qa_ok": b["qa_ok"]},
            })
    summary = {
        "pre_ref": pre_ref,
        "pre": {k: pre["summary"][k] for k in ("n", "store_ok", "store_ok_rate", "leak_free", "leak_free_rate", "qa_ok", "qa_ok_rate", "by_group")},
        "post": {k: post["summary"][k] for k in ("n", "store_ok", "store_ok_rate", "leak_free", "leak_free_rate", "qa_ok", "qa_ok_rate", "by_group")},
        "pre_yoai": pre["meta"]["yoai_loaded_from"], "post_yoai": post["meta"]["yoai_loaded_from"],
        "case_changes": flips,
    }
    (out_dir / "mem_builtin_ab_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("=== BUILTIN MEM A/B SUMMARY ===", flush=True)
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-one", action="store_true")
    ap.add_argument("--out", default="")
    ap.add_argument("--tree", default="")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--pre-ref", default=PRE_BASELINE_REF, help="PRE 修复前源码的 git ref（默认固定为修复前基线 commit，避免合入 HEAD 后 PRE 被污染）")
    ap.add_argument("--force-pre", action="store_true", help="忽略已有 mem_builtin_pre.json，强制按 --pre-ref 重新生成 PRE")
    args = ap.parse_args()
    if args.run_one:
        run_one(Path(args.out), args.tree or None, args.workers)
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(0)
    rc = orchestrate(args.workers, args.pre_ref, args.force_pre)
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(int(rc))


if __name__ == "__main__":
    raise SystemExit(main())
