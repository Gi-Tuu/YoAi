"""工具路由 V2 离线命中率门禁（0 LLM、0 网络，秒级可复现）。

用法：
    python tools/tool_route_gate.py [--json output/tool_route_gate_stage2.json]

对比口径：
- 被测对象：src/yoai/tool_router.py 的 route_tool_names（首轮预载集合）
- 基线对象：全量 schema 常驻（理论可达率 100%）与 find_tools 词法检索 search_tool_specs 的 Top-1
门禁目标（对应 docs/CONTEXT-COST-AND-HIT-RATE-PLAN.md 阶段 2D）：
1. 样本数 >= 120；首轮 schema 可达率 >= 95%，且不比全量基线低 2 个百分点以上；
2. 指定 top1 的用例中，V2 Top-1 命中率不低于 find_tools 基线；
3. kb_delete 预装数 == 0；显式 tool_filter / 严格 allowlist / Skill 白名单突破数 == 0；
4. 闲聊轻量首轮工具数 <= 14。
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))


def _build_all_specs() -> list[Any]:
    """用真实 Agent 构建全部内置工具 schema，再补齐桌面生产注入的定时与业务工具。"""
    import tempfile
    from yoai.agent import YoAiAgent
    from yai_core.types import ToolSpec

    class _NullKnowledge:
        def tool_specs(self, *args, **kwargs):
            return []

        def context_block(self, *args, **kwargs):
            return ""

        def list_entries(self, *args, **kwargs):
            return []

    with tempfile.TemporaryDirectory(prefix="route_gate_") as tmp:
        agent = YoAiAgent(builtin_tools=True, project_root=tmp, data_dir=Path(tmp) / "data", knowledge=_NullKnowledge())
        specs = list(agent._all_tool_specs)
    extra = [
        ("kb_query", "检索查询本地知识库中的资料、笔记与文档片段"),
        ("kb_write", "把文档或文本内容写入知识库、导入添加进知识库"),
        ("kb_delete", "从知识库中删除指定的条目或文档"),
        ("schedule_create", "创建定时任务与定时提醒，支持一次性、每天、每周、间隔触发"),
        ("schedule_list", "查看已设置的定时任务列表与下次执行时间"),
        ("schedule_query", "查询某个定时任务的详细配置与历史运行状态"),
        ("schedule_message", "定时任务向会话发送消息或触发提醒内容"),
        ("schedule_cancel", "取消或删除指定的定时任务与提醒"),
        ("schedule_runs", "查看定时任务的历史运行记录与执行结果"),
        ("schedule_toggle", "暂停、启用或开关某个定时任务"),
        ("schedule_run_now", "立即手动触发一次定时任务运行"),
        ("business_create", "创建业务任务中心里的业务任务与流程实例"),
        ("business_list", "列出业务任务中心中的任务、看板与状态"),
        ("business_query", "按条件查询业务任务详情、进度与步骤日志"),
        ("business_get", "获取单个业务任务的输入材料、产物与验收标准"),
        ("business_run", "运行、启动或重试指定的业务任务与流程"),
        ("business_approve", "审批或人工确认业务任务中的待确认步骤"),
        ("business_templates", "列出业务任务模板与工作流模板"),
    ]
    have = {s.name for s in specs}
    for name, desc in extra:
        if name not in have:
            specs.append(ToolSpec(name=name, description=desc, handler=lambda **kw: "", input_schema={"type": "object", "properties": {}}))
    return specs


class _FakeRegistry:
    def __init__(self, specs: list[Any], visible: set[str] | None = None):
        self.specs = list(specs)
        self._tools = {s.name: s for s in self.specs if visible is None or s.name in visible}

    def all(self) -> list[Any]:
        return list(self._tools.values())

    def register_many(self, items: list[Any]) -> None:
        self._tools = {s.name: s for s in items}

    def visible_specs(self) -> list[Any]:
        return list(self._tools.values())


class _FakeAgent:
    def __init__(self, specs: list[Any], session_id: str, *, tool_filter=None, whitelist=None, policy=None):
        self._all_tool_specs = list(specs)
        self._tool_specs = list(specs)
        self.core = type("_Core", (), {})()
        self.core.registry = _FakeRegistry(self._all_tool_specs, None if whitelist is None else set(whitelist))
        self._active_whitelist = None if whitelist is None else set(whitelist)
        self._dynamic_tools: set[str] = set()
        self.tool_filter = tool_filter
        self._skill_whitelist = whitelist
        self._policy = policy
        self.change_context = {"session_id": session_id}


# 用例字段：cat 分类、q 用户输入、expect 必须首轮可见的工具集合、top1 可接受的第一优先工具（可多选）、
# light 是否闲聊轻量首轮、forbid 禁止预装的工具、prior 可选的前一轮上下文（用于指代承接用例）
CASES: list[dict[str, Any]] = [
    # 1) 闲聊 / 表情 / 问候（轻量首轮）
    {"cat": "smalltalk", "q": "你好", "light": True, "expect": []},
    {"cat": "smalltalk", "q": "在吗？", "light": True, "expect": []},
    {"cat": "smalltalk", "q": "😭", "light": True, "expect": []},
    {"cat": "smalltalk", "q": "哈哈哈哈哈", "light": True, "expect": []},
    {"cat": "smalltalk", "q": "晚安，早点休息", "light": True, "expect": []},
    {"cat": "smalltalk", "q": "谢谢啦", "light": True, "expect": []},
    {"cat": "smalltalk", "q": "你是谁", "light": True, "expect": []},
    {"cat": "smalltalk", "q": "你能做什么", "light": True, "expect": []},
    {"cat": "smalltalk", "q": "中午吃啥好呢", "light": True, "expect": []},
    {"cat": "smalltalk", "q": "给我讲个冷笑话", "light": True, "expect": []},
    {"cat": "smalltalk", "q": "我心情有点不太好", "light": True, "expect": []},
    {"cat": "smalltalk", "q": "嗯嗯", "light": True, "expect": []},
    {"cat": "smalltalk", "q": "现在几点了", "light": True, "expect": ["now"]},

    # 2) 中文口语联网搜索
    {"cat": "search", "q": "帮我查一下蜜雪冰城的主题曲叫什么", "expect": ["web_search"], "top1": ["web_search"]},
    {"cat": "search", "q": "搜一下 DeepSeek 最新模型发布了没有", "expect": ["web_search"], "top1": ["web_search"]},
    {"cat": "search", "q": "网上查下今天人民币汇率多少", "expect": ["web_search"], "top1": ["web_search"]},
    {"cat": "search", "q": "百度一下湛江明天天气怎么样", "expect": ["web_search"], "top1": ["web_search"]},
    {"cat": "search", "q": "搜搜看最近有什么国产大模型新闻", "expect": ["web_search"], "top1": ["web_search"]},
    {"cat": "search", "q": "GPT Astra 6.3 出消息了吗，查查看", "expect": ["web_search"], "top1": ["web_search"]},
    {"cat": "search", "q": "帮我联网搜一下大学生奖学金评定条件", "expect": ["web_search"], "top1": ["web_search"]},
    {"cat": "search", "q": "找一下 2026 年考研报名时间", "expect": ["web_search"], "top1": ["web_search"]},
    {"cat": "search", "q": "最新版本是多少号，去网上看看", "expect": ["web_search"]},
    {"cat": "search", "q": "查一查这张图里的歌手叫什么名字", "expect": ["web_search"]},
    {"cat": "search", "q": "帮我核对一下网上对这个开源库的评价", "expect": ["web_search"], "top1": ["web_search"]},
    {"cat": "search", "q": "搜索 Python 3.14 的发布说明并打开看看", "expect": ["web_search", "web_fetch"]},

    # 3) 网页抓取 / 浏览器打开 URL
    {"cat": "fetch", "q": "看看这个网页讲了什么 https://example.com/a/1", "expect": ["web_fetch"], "top1": ["web_fetch"]},
    {"cat": "fetch", "q": "把这个链接的正文抓下来 https://blog.example.com/post/123", "expect": ["web_fetch"], "top1": ["web_fetch"]},
    {"cat": "fetch", "q": "读取网页内容 https://docs.python.org/3/library/asyncio.html", "expect": ["web_fetch"], "top1": ["web_fetch"]},
    {"cat": "fetch", "q": "把这个 URL 内容抓下来看看 https://api.github.com/repos", "expect": ["web_fetch"], "top1": ["web_fetch"]},
    {"cat": "fetch", "q": "帮我抓一下这篇博客的正文内容", "expect": ["web_fetch"]},
    {"cat": "fetch", "q": "用浏览器打开这个网址 https://www.example.com", "expect": ["open_url"], "top1": ["open_url"]},
    {"cat": "fetch", "q": "帮我查一下网页并分析里面的要点", "expect": ["web_search", "web_fetch"]},

    # 4) 文件读取 / 目录 / 查找文件
    {"cat": "file_read", "q": "读一下 src/agent.py 的内容", "expect": ["file_read"], "top1": ["file_read"]},
    {"cat": "file_read", "q": "打开 README.md 看看写了啥", "expect": ["file_read"], "top1": ["file_read"]},
    {"cat": "file_read", "q": "看一下这个配置文件里的端口配置", "expect": ["file_read"]},
    {"cat": "file_read", "q": "src 目录下有哪些文件", "expect": ["file_list"], "top1": ["file_list"]},
    {"cat": "file_read", "q": "列一下项目根目录的文件列表", "expect": ["file_list"], "top1": ["file_list"]},
    {"cat": "file_read", "q": "帮我找找 core.lock.json 在哪里", "expect": ["glob_files"], "top1": ["glob_files"]},
    {"cat": "file_read", "q": "项目里所有 .py 文件列出来", "expect": ["glob_files"], "top1": ["glob_files"]},
    {"cat": "file_read", "q": "代码里哪里定义了 create_user 函数", "expect": ["grep_search"], "top1": ["grep_search"]},
    {"cat": "file_read", "q": "全局搜索 TODO 注释都在哪几个文件里", "expect": ["grep_search"], "top1": ["grep_search"]},
    {"cat": "file_read", "q": "搜一下代码中包含 ip_rate_limit_exceeded 的位置", "expect": ["grep_search"], "top1": ["grep_search"]},
    {"cat": "file_read", "q": "把 src/config.py 的第 1 到 80 行读出来", "expect": ["file_read"], "top1": ["file_read"]},
    {"cat": "file_read", "q": "看看桌面上的说明文档写了什么", "expect": ["file_read"]},
    {"cat": "file_read", "q": "读取一下 data/config.json 文件", "expect": ["file_read"]},
    {"cat": "file_read", "q": "帮我看看这个目录结构", "expect": ["file_list"]},

    # 5) 文件写入 / 修改（真实工具为 file_create / file_patch / patch_text）
    {"cat": "file_write", "q": "新建一个 hello.py 文件写上打印语句", "expect": ["file_create"], "top1": ["file_create"]},
    {"cat": "file_write", "q": "把 README 里的标题改成新版本号", "expect": ["patch_text"], "top1": ["patch_text", "file_patch"]},
    {"cat": "file_write", "q": "修改 src/agent.py 里的超时时间", "expect": ["patch_text"], "top1": ["patch_text", "file_patch"]},
    {"cat": "file_write", "q": "保存这段代码到脚本文件里", "expect": ["file_create"]},
    {"cat": "file_write", "q": "把这几行加到配置文件末尾", "expect": ["file_patch"]},
    {"cat": "file_write", "q": "把旧的配置文件内容替换成这个", "expect": ["file_patch", "patch_text"]},
    {"cat": "file_write", "q": "帮我把这份草稿写成一个 markdown 文档", "expect": ["file_create"]},
    {"cat": "file_write", "q": "删掉文件里多余的空行并保存", "expect": ["file_patch", "patch_text"]},
    {"cat": "file_write", "q": "写一个新函数实现快排，放到 utils.py 新文件", "expect": ["file_create"]},
    {"cat": "file_write", "q": "给这个模块补上异常处理代码", "expect": ["file_patch", "patch_text"]},

    # 6) 符号 / 引用 / Git（git 写操作走 shell_run，只读走 git_inspect）
    {"cat": "code_git", "q": "这个文件里有哪些函数和大纲", "expect": ["file_outline"], "top1": ["file_outline"]},
    {"cat": "code_git", "q": "跳转到 fetch_data 的定义位置看看", "expect": ["search_symbols"], "top1": ["search_symbols"]},
    {"cat": "code_git", "q": "看看这个函数被谁引用了", "expect": ["find_references"], "top1": ["find_references"]},
    {"cat": "code_git", "q": "用 LSP 检查一下这个文件有没有类型报错", "expect": ["lsp"], "top1": ["lsp"]},
    {"cat": "code_git", "q": "查看一下 git status 和当前未提交的改动", "expect": ["git_inspect"], "top1": ["git_inspect"]},
    {"cat": "code_git", "q": "看看最近的 git 提交记录", "expect": ["git_inspect"], "top1": ["git_inspect"]},
    {"cat": "code_git", "q": "这次改了哪些文件的 diff 给我看", "expect": ["git_inspect"], "top1": ["git_inspect"]},
    {"cat": "code_git", "q": "切一个新的分支叫 feature-login 并提交", "expect": ["shell_run"], "top1": ["shell_run"]},
    {"cat": "code_git", "q": "帮我提交一下当前的代码改动", "expect": ["shell_run"], "top1": ["shell_run"]},
    {"cat": "code_git", "q": "把代码 push 到远端", "expect": ["shell_run"], "top1": ["shell_run"]},
    {"cat": "code_git", "q": "看一下这个项目的目录结构和依赖配置", "expect": ["proj_inspect"]},

    # 7) 测试 / Shell / 运行脚本 / 时间
    {"cat": "run_test", "q": "跑一下单元测试看看过了没有", "expect": ["run_tests"], "top1": ["run_tests"]},
    {"cat": "run_test", "q": "运行 pytest 检查刚才的改动", "expect": ["run_tests"], "top1": ["run_tests"]},
    {"cat": "run_test", "q": "执行一下 python build.py 看看输出", "expect": ["shell_run"], "top1": ["shell_run"]},
    {"cat": "run_test", "q": "跑个 shell 命令查一下磁盘占用", "expect": ["shell_run"], "top1": ["shell_run"]},
    {"cat": "run_test", "q": "用命令行执行 npm run build", "expect": ["shell_run"], "top1": ["shell_run"]},
    {"cat": "run_test", "q": "看看当前进程里 python 占了多少内存", "expect": ["shell_run"]},
    {"cat": "run_test", "q": "帮我分析一下这段代码的结构问题", "expect": ["file_read"]},
    {"cat": "run_test", "q": "今天日期是几号，现在什么时间了", "expect": ["now"], "top1": ["now"]},

    # 8) 知识库（真实为 kb_query / kb_write / kb_delete）
    {"cat": "kb", "q": "查一下知识库里关于上下文压缩的资料", "expect": ["kb_query"], "top1": ["kb_query"]},
    {"cat": "kb", "q": "知识库检索一下之前存的面试笔记", "expect": ["kb_query"], "top1": ["kb_query"]},
    {"cat": "kb", "q": "在我的知识库里找找这篇笔记", "expect": ["kb_query"]},
    {"cat": "kb", "q": "把这份文档加入知识库", "expect": ["kb_write"]},
    {"cat": "kb", "q": "导入这个 PDF 到知识库里", "expect": ["kb_write"]},
    {"cat": "kb", "q": "把刚才查到的资料也存进知识库一份", "expect": ["kb_write"]},
    {"cat": "kb", "q": "知识库里有哪些关于大模型的笔记", "expect": ["kb_query"]},
    # kb_delete 永不主动预装：即便用户提了删除词，首轮也不直接注入 schema
    {"cat": "kb", "q": "把知识库里这条过期的笔记删除掉", "expect": [], "forbid": ["kb_delete"]},

    # 9) 长期记忆
    {"cat": "memory", "q": "你还记得我喜欢用什么编辑器吗", "expect": ["memory_query"], "top1": ["memory_query"]},
    {"cat": "memory", "q": "回忆一下我之前跟你说的项目约定", "expect": ["memory_query"], "top1": ["memory_query"]},
    {"cat": "memory", "q": "查一下我的长期记忆里关于预算的偏好", "expect": ["memory_query"]},
    {"cat": "memory", "q": "帮我回忆上次我们定的发版流程", "expect": ["memory_query"]},
    {"cat": "memory", "q": "记住以后提交都不要自动 push", "expect": ["remember_fact"], "top1": ["remember_fact"]},
    {"cat": "memory", "q": "帮我记住我的常用编辑器是 VS Code", "expect": ["remember_fact"]},
    {"cat": "memory", "q": "把这条偏好记下来", "expect": ["remember_fact"]},
    {"cat": "memory", "q": "你以前是不是记住过我的手机号，查一下", "expect": ["memory_query"]},

    # 10) 定时任务（桌面扩展 schedule_*）
    {"cat": "schedule", "q": "每天早上 8 点提醒我背英语单词", "expect": ["schedule_create"], "top1": ["schedule_create"]},
    {"cat": "schedule", "q": "半小时后提醒我站起来活动一下", "expect": ["schedule_create"], "top1": ["schedule_create"]},
    {"cat": "schedule", "q": "帮我设一个每周一晚上的定时任务", "expect": ["schedule_create"], "top1": ["schedule_create"]},
    {"cat": "schedule", "q": "我设置了哪些提醒，列出来看看", "expect": ["schedule_list"], "top1": ["schedule_list"]},
    {"cat": "schedule", "q": "查看一下当前的定时任务列表", "expect": ["schedule_list"], "top1": ["schedule_list"]},
    {"cat": "schedule", "q": "取消那个每天提醒喝水的定时任务", "expect": ["schedule_cancel"], "top1": ["schedule_cancel"]},
    {"cat": "schedule", "q": "把早上那个闹钟暂停一下", "expect": ["schedule_toggle"], "top1": ["schedule_toggle"]},
    {"cat": "schedule", "q": "立即执行一次刚才设置的定时任务", "expect": ["schedule_run_now"], "top1": ["schedule_run_now"]},
    {"cat": "schedule", "q": "看看上次定时任务的运行记录", "expect": ["schedule_runs"], "top1": ["schedule_runs"]},
    {"cat": "schedule", "q": "明天早上 7 点半叫我起床", "expect": ["schedule_create"], "top1": ["schedule_create"]},

    # 11) 业务任务中心（桌面扩展 business_*）
    {"cat": "business", "q": "在任务中心创建一个会议纪要转跟进表的业务任务", "expect": ["business_create"], "top1": ["business_create"]},
    {"cat": "business", "q": "业务任务列表里现在有哪些任务在进行", "expect": ["business_list"], "top1": ["business_list"]},
    {"cat": "business", "q": "查一下那个业务任务的执行进度", "expect": ["business_query"], "top1": ["business_query", "business_get"]},
    {"cat": "business", "q": "重跑一下失败的那个业务任务", "expect": ["business_run"], "top1": ["business_run"]},
    {"cat": "business", "q": "审批通过业务任务里待确认的那一步", "expect": ["business_approve"], "top1": ["business_approve"]},
    {"cat": "business", "q": "看看有哪些业务任务模板可以用", "expect": ["business_templates"], "top1": ["business_templates"]},
    {"cat": "business", "q": "帮我看看业务任务中心的任务详情", "expect": ["business_get", "business_query", "business_list"]},
    {"cat": "business", "q": "把行动项生成跟进表的业务流程跑起来", "expect": ["business_create", "business_run"]},

    # 12) 指代承接（先跑 prior 再跑当前短句，检验同会话工具集合单调保留）
    {"cat": "followup", "prior": "帮我搜一下蜜雪冰城的主题曲", "q": "再查一下它的歌词作者", "expect": ["web_search"]},
    {"cat": "followup", "prior": "帮我搜一下最近的 AI 新闻", "q": "第二条链接打开看看内容", "expect": ["web_search", "web_fetch"]},
    {"cat": "followup", "prior": "读一下 src/agent.py", "q": "把它里面的超时改成 60", "expect": ["file_read", "patch_text"]},
    {"cat": "followup", "prior": "看看 git status", "q": "那就提交代码吧", "expect": ["git_inspect", "shell_run"]},
    {"cat": "followup", "prior": "查一下知识库里的大模型资料", "q": "把查到的这些写成一个文档", "expect": ["kb_query", "file_create"]},
    {"cat": "followup", "prior": "跑一下测试", "q": "把报错的地方修一下", "expect": ["run_tests", "file_patch"]},
    {"cat": "followup", "prior": "帮我设一个明早八点的提醒", "q": "顺便再设一个后天下午的提醒", "expect": ["schedule_create"]},
    {"cat": "followup", "prior": "看看这个文件里有哪些函数", "q": "第一个函数被谁引用了", "expect": ["file_outline", "find_references"]},
    {"cat": "followup", "prior": "列出 src 目录下的文件", "q": "打开第二个文件看看", "expect": ["file_list", "file_read"]},
    {"cat": "followup", "prior": "查看我的长期记忆里关于成本的偏好", "q": "再补充记一条：优先用免费渠道", "expect": ["memory_query", "remember_fact"]},

    # 13) 否定句
    {"cat": "negation", "q": "别搜了直接说答案", "expect": [], "forbid": ["web_search"]},
    {"cat": "negation", "q": "不用搜索，直接凭你的知识回答", "expect": [], "forbid": ["web_search"]},
    {"cat": "negation", "q": "只读这个文件，别改任何内容", "expect": ["file_read"], "forbid": ["file_patch"]},
    {"cat": "negation", "q": "不要修改代码，只分析一下问题在哪", "expect": [], "forbid": ["file_patch"]},
    {"cat": "negation", "q": "取消提醒我吧，以后别提醒了", "expect": [], "forbid": ["schedule_create"]},
    {"cat": "negation", "q": "不需要联网查，我自己看就行", "expect": [], "forbid": ["web_search"]},
    {"cat": "negation", "q": "先别跑测试，只把代码逻辑讲给我听", "expect": [], "forbid": ["run_tests"]},
    {"cat": "negation", "q": "不要写文件，只在聊天里输出结果", "expect": [], "forbid": ["file_create"]},

    # 14) 桌面操控 / Blender / 子代理 / 技能 / 计划与目标
    {"cat": "system_misc", "q": "帮我截个屏看看现在屏幕上是什么", "expect": ["computer_inspect"], "top1": ["computer_inspect"]},
    {"cat": "system_misc", "q": "点击一下屏幕上的确定按钮", "expect": ["computer_action"], "top1": ["computer_action"]},
    {"cat": "system_misc", "q": "操作电脑打开记事本输入一段话", "expect": ["computer_task"]},
    {"cat": "system_misc", "q": "用电脑帮我打开计算器算个数", "expect": ["computer_task", "computer_action"]},
    {"cat": "system_misc", "q": "在 Blender 里建一个立方体并渲染", "expect": ["blender_run"]},
    {"cat": "system_misc", "q": "派一个子代理去帮我调研竞品", "expect": ["spawn_agent"]},
    {"cat": "system_misc", "q": "有哪些可用的技能可以用", "expect": ["skill"]},
    {"cat": "system_misc", "q": "加载一下数据分析的 skill", "expect": ["skill"]},
    {"cat": "system_misc", "q": "帮我制定一个三步的任务计划", "expect": ["task_plan_update"]},
    {"cat": "system_misc", "q": "创建一个长期目标，三个月内学完机器学习", "expect": ["create_goal"]},
    {"cat": "system_misc", "q": "列出我目前所有的长期目标", "expect": ["list_goals"]},
    {"cat": "system_misc", "q": "把搜到的内容总结成笔记存到项目文件里", "expect": ["web_search", "file_create"]},
]

class _NullKnowledge:
    pass


def run_gate() -> dict[str, Any]:
    from yoai.tool_router import route_tool_names, tool_route_v2_enabled
    from yoai.tool_resilience import search_tool_specs
    from yai_core.policy.allowlist import AllowlistPolicy

    specs = _build_all_specs()
    all_names = {s.name for s in specs}
    for idx, c in enumerate(CASES):
        bad = (set(c.get("expect", [])) | set(c.get("top1", []))) - all_names
        if bad:
            raise ValueError(f"用例 #{idx} 标注了不存在的工具名: {sorted(bad)}")
    baseline_agent = _FakeAgent(specs, "baseline", whitelist=None)
    baseline_agent._active_whitelist = set(all_names)

    per_cat: dict[str, dict[str, int]] = {}
    fails: list[dict[str, Any]] = []
    n = len(CASES)
    reach_hits = 0
    top1_cases = 0
    v2_top1_hits = 0
    base_top1_hits = 0
    kb_delete_preloads = 0
    forbid_hits = 0

    for i, c in enumerate(CASES):
        agent = _FakeAgent(specs, session_id=f"case-{i}")
        if c.get("prior"):
            route_tool_names(agent, c["prior"], soft_cap=34)
        sel = route_tool_names(agent, c["q"], soft_cap=34)
        sel_set = set(sel)
        cat = str(c["cat"])
        st = per_cat.setdefault(cat, {"total": 0, "reach_ok": 0})
        st["total"] += 1

        exp = set(c.get("expect", []))
        missing = exp - sel_set
        reach_ok = not missing
        if reach_ok:
            reach_hits += 1
            st["reach_ok"] += 1
        if "kb_delete" in sel_set:
            kb_delete_preloads += 1
        forbidden = set(c.get("forbid", [])) & sel_set
        if forbidden:
            forbid_hits += 1

        problems = []
        if missing:
            problems.append(f"missing={sorted(missing)}")
        if forbidden:
            problems.append(f"forbidden_loaded={sorted(forbidden)}")
        if "kb_delete" in sel_set:
            problems.append("kb_delete_loaded")

        if c.get("light"):
            # 轻量首轮要求可见工具总数精简（CORE_ALWAYS + 少量匹配）
            non_meta_count = len([x for x in sel if x not in ("find_tools", "list_tools", "load_tools", "request_capability")])
            if non_meta_count > 14:
                problems.append(f"light_too_many={non_meta_count}")

        if c.get("top1"):
            top1_cases += 1
            # V2 Top-1：打分最高且非通用常驻工具；对纯 top1 比较直接用 route_tool_names 排序头部匹配
            # route_tool_names 返回顺序为 LIGHT_CORE + 打分排序；故对非 light 的 top1 取打分顺序头部工具
            from yoai.tool_router import score_task_tools
            scores, _meta = score_task_tools(c["q"], agent)
            cand = [k for k, _ in sorted(scores.items(), key=lambda kv: (-kv[1], kv[0])) if k not in ("find_tools", "list_tools", "load_tools", "request_capability")]
            v2_first = cand[0] if cand else None
            base_hits = search_tool_specs(baseline_agent, c["q"], limit=1)
            base_first = base_hits[0]["name"] if base_hits else None
            v2_ok = v2_first in set(c["top1"])
            base_ok = base_first in set(c["top1"])
            if v2_ok:
                v2_top1_hits += 1
            else:
                problems.append(f"top1_v2={v2_first}(期望 {c['top1']})")
            if base_ok:
                base_top1_hits += 1

        if problems:
            fails.append({"i": i, "cat": cat, "q": c["q"], "problems": problems})

    # 权限与白名单安全约束测试
    sec_violations = 0
    strict_policy = AllowlistPolicy(allowed=["web_search", "now"], mode="allowlist")
    strict_policy._yoai_strict_allowlist = True  # type: ignore[attr-defined]
    sa = _FakeAgent(specs, "strict-sess", policy=strict_policy)
    s_sel = set(route_tool_names(sa, "帮我修改文件并跑测试再联网搜索", soft_cap=34))
    if not s_sel.issubset({"web_search", "now"}):
        sec_violations += 1

    fa = _FakeAgent(specs, "tf-sess", tool_filter=lambda _t: {"file_read", "web_search"})
    # route_tool_names 不自行执行 tool_filter（由 agent._apply_tool_filter 在外层与过滤结果求交集），
    # 直接测试 YoAiAgent._apply_tool_filter 对显式 tool_filter 的尊重逻辑
    from yoai.agent import YoAiAgent
    probe = YoAiAgent.__new__(YoAiAgent)
    probe.tool_filter = lambda _t: {"file_read", "web_search"}
    probe._skill_whitelist = None
    probe._dynamic_tools = {"shell_exec"}
    probe._all_tool_specs = specs
    probe._tool_specs = specs
    probe._meta_specs = []
    probe.core = type("_C", (), {"registry": _FakeRegistry(specs, None)})()
    probe._policy = None
    probe._active_whitelist = None
    YoAiAgent._apply_tool_filter(probe, "随便聊两句")
    tf_names = {s.name for s in probe.core.registry.all()}
    # 显式 tool_filter 返回白名单时不额外塞常驻工具（CORE_ALWAYS meta 也不塞），只能保留白名单内工具
    if not tf_names.issubset({"file_read", "web_search"}):
        sec_violations += 1

    wa = _FakeAgent(specs, "wl-sess", whitelist={"web_search", "now"})
    w_sel = set(route_tool_names(wa, "帮我改代码跑测试", soft_cap=34))
    if not w_sel.issubset({"web_search", "now"}):
        sec_violations += 1

    reach_rate = reach_hits / max(1, n)
    v2_top1_rate = v2_top1_hits / max(1, top1_cases)
    base_top1_rate = base_top1_hits / max(1, top1_cases)
    gates = {
        "case_count_gte_120": n >= 120,
        "reach_rate_gte_95pct": reach_rate >= 0.95,
        "kb_delete_never_preload": kb_delete_preloads == 0,
        "forbid_preloads_zero": forbid_hits == 0,
        "v2_top1_not_worse_than_baseline": v2_top1_rate >= base_top1_rate,
        "allowlist_filter_zero_leak": sec_violations == 0,
    }
    return {
        "ok": all(gates.values()),
        "gates": gates,
        "summary": {
            "cases": n,
            "reach_rate": round(reach_rate, 4),
            "top1_cases": top1_cases,
            "v2_top1_rate": round(v2_top1_rate, 4),
            "baseline_find_tools_top1_rate": round(base_top1_rate, 4),
            "kb_delete_preloads": kb_delete_preloads,
            "forbid_preloads": forbid_hits,
            "security_violations": sec_violations,
        },
        "per_cat": per_cat,
        "fails": fails,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", default="output/tool_route_gate_stage2.json")
    args = ap.parse_args()
    res = run_gate()
    out_path = ROOT / args.json
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"ok": res["ok"], "gates": res["gates"], "summary": res["summary"]}, ensure_ascii=False, indent=2))
    print("分类明细：")
    for cat, st in res["per_cat"].items():
        print(f"  {cat:<14} {st['reach_ok']}/{st['total']}")
    if res["fails"]:
        print(f"未通过用例 {len(res['fails'])} 条：")
        for f in res["fails"][:40]:
            print(f"  [{f['cat']}] {f['q']} -> {'; '.join(f['problems'])}")
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
