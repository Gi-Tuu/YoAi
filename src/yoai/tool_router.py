"""工具路由 V2（阶段 2.1）：纯本地打分 + 轻量核心集 + 会话内只增不删。

解决的问题：
1. 默认全量注入 45～80 个工具 schema（约 5k～9k tokens），闲聊也要背上固定底座；
2. 旧的 Core 模型聚焦 / 纯文字目录不给 schema 导致模型瞎猜工具名、漏掉 `web_search`；
3. `find_tools → load_tools → 目标工具` 需要 2～3 轮额外模型调用才能开始干活。

设计原则：
- 零额外模型调用、纯标准库毫秒级打分，首轮直接把 Top 工具的真实 JSON Schema 放进 `tools`；
- 轻量闲聊只放约 10 个真实小 schema 工具（含 `find_tools` / `request_capability` 兜底，不死锁）；
- 工具族成对预装（搜索+抓取、目录+读文件、知识库+记忆兜底），消除“相近常驻工具替代隐藏工具”；
- 会话内工具集合单调递增 + 规范顺序稳定，保护前缀缓存与连续追问；
- 安全硬约束优先：`tool_filter` / Skill 白名单 / 无人值守 `_yoai_strict_allowlist` / `kb_delete` 禁预装。
"""
from __future__ import annotations

import os
import re
from typing import Any


def _env_on(name: str, default: str = "1") -> bool:
    return os.environ.get(name, default).strip().lower() not in ("0", "off", "false", "no", "关")


def tool_route_v2_enabled() -> bool:
    """工具路由 V2 总开关（默认开；设 YOAI_TOOL_ROUTE_V2=0 立即回滚旧全量/披露逻辑）。"""
    return _env_on("YOAI_TOOL_ROUTE_V2", "1")


# 永不通过本地关键词路由主动预装的高危/破坏工具（仍可被用户显式要求的链路或 find_tools 按需找到）
NEVER_PRELOAD: frozenset[str] = frozenset({"kb_delete"})

# 轻量闲聊/表情/纯寒暄核心集：全部为真实可 function-call 的小 schema 工具
LIGHT_CORE: tuple[str, ...] = (
    "web_search", "file_read", "file_list", "memory_query", "remember_fact",
    "now", "find_tools", "list_tools", "load_tools", "request_capability",
)

# 非闲聊任务常驻的内部协同小工具（Core/YoAi 钩子与系统提示词会直接引用，隐藏会导致模型调不到）。
# 注意：remember_fact / remember_event 必须保持可见，记忆写入门禁才能在模型误调时返回规范的
# 「未写入长期记忆」拒绝收据，而不是报“工具不存在”导致整轮验收状态异常。
TASK_COORD_TOOLS: tuple[str, ...] = (
    "memory_query", "remember_fact", "remember_event",
)

# guard（自检/返工）轮不重新按提示词关键词扩预装，仅确保少量只读核对工具可用。
_GUARD_READONLY_CORE: tuple[str, ...] = ("file_read", "file_list", "git_inspect")
_GUARD_TASK_PREFIXES = ("收尾自检：", "上一轮任务已经结束，但自动验收")


def _is_guard_turn(task: str) -> bool:
    """判断当前任务是否为宿主自检/返工/催办轮（guard 轮）。"""
    try:
        from yoai.models.call_ledger import current_purpose
        purpose = str(current_purpose.get(None) or "")
        if purpose.startswith("guard_"):
            return True
    except Exception:  # noqa: BLE001
        pass
    t = (task or "").lstrip()
    return t.startswith(_GUARD_TASK_PREFIXES)

# 每轮必带元工具（与 Core/YoAi 既有约定一致）
META_ALWAYS: tuple[str, ...] = (
    "list_tools", "find_tools", "load_tools", "request_capability",
)

# 否定/抑制规则：命中后不把这些意图词当作对应工具的正向信号
_NEG_SEARCH_RE = re.compile(r"(别搜|不用搜|不要搜|别查了|不用查|别联网|不用联网|不需要联网|直接说|直接回答|不用你搜)")
_NEG_WRITE_RE = re.compile(
    r"(别改|不要改|不用改|只读|只看|先别动|别动文件|不要修改|不修改|别写|不要写|不需要写|只在聊天|只在对话|先别改)"
)
_NEG_REMIND_RE = re.compile(r"(别提醒|不用提醒|取消提醒|关掉提醒|以后别提醒)")
_NEG_TEST_RE = re.compile(r"(先别跑测试|别跑测试|不要跑测试|不用跑测试|先不跑测试)")

# 纯闲聊/情绪/极短无工具意图模式（整条消息匹配或短句高置信）
_CASUAL_EXACT = {
    "你好", "您好", "在吗", "在不在", "早", "早上好", "晚上好", "晚安", "午安",
    "谢谢", "谢谢你", "感谢", "辛苦了", "哈哈", "哈哈哈", "哈哈哈哈", "呵", "呵呵",
    "嗯", "嗯嗯", "哦", "哦哦", "噢", "好", "好的", "好哒", "好嘞", "好啊", "行",
    "可以", "收到", "知道了", "明白", "ok", "okay", "nice", "厉害", "牛逼", "牛",
    "赞", "666", "？", "?", "。", "！",
}
_CASUAL_RE = re.compile(
    r"^(你好[呀啊]?|您好|在吗|在不在|早上好|早啊|晚上好|晚安|谢谢[你您啦啊]?|辛苦了|"
    r"哈哈[哈]*|呵[呵]*|嗯[嗯]*|哦[哦]*|好[的啊呀吧]?[呀啊]?|行吧?|可以[啊呀]?|收到|知道了|明白[了啦]?|"
    r"我累[了死]*|好烦[啊呀]?|烦死[了啦]|emo[了]?|抱抱|哭死[了]?|呜呜+|qaq|qwq|orz)[!！。~～\s]*$",
    re.IGNORECASE,
)

# (组名, 权重, 工具名集合, 触发词/短语元组) —— 全部使用 YoAi 真实存在的内置/扩展工具名，纯字面匹配
_RULES: tuple[tuple[str, float, tuple[str, ...], tuple[str, ...]], ...] = (
    ("web_search", 4.0, ("web_search",),
     ("搜一下", "搜搜", "帮我搜", "搜索", "查一下", "查查看", "查查", "查一查", "网上查", "上网查",
      "网上搜", "百度", "谷歌", "必应", "热搜", "新闻", "天气", "多少钱", "价格", "报价", "股价",
      "汇率", "排行榜", "哪里买", "官网", "版本号", "发布了吗", "出了吗", "出消息", "是谁", "什么意思",
      "什么梗", "真的假的", "主题曲", "歌词", "查证", "核实一下", "报名时间", "叫什么", "歌手叫什么",
      "查一下资料", "核对一下网上", "最新版本", "网上看看", "去网上看看", "是多少号", "搜到的")),
    ("web_fetch", 4.0, ("web_fetch",),
     ("抓取网页", "网页正文", "这个链接", "这个网址", "打开链接", "读一下网页", "看看这个网页", "读取网页",
      "总结这篇文章", "文章正文", "http://", "https://", "正文抓下来", "链接的正文", "网页内容", "链接看看",
      "网页并分析", "抓一下这篇", "博客的正文", "正文内容")),
    ("open_url", 5.2, ("open_url",),
     ("用浏览器打开", "浏览器打开网页", "用系统浏览器", "打开官网",
      "预览文件", "预览一下", "预览这个", "预览svg", "预览html", "预览效果",
      "打开预览", "打开本地文件", "打开svg", "打开html", "看看这个svg")),
    ("file_read", 3.2, ("file_read",),
     ("读文件", "读取文件", "看下文件", "看一下文件", "读一下", "打开文件", "文件内容", "看看代码",
      "读源码", "文件里写", "查看文件", ".py", ".ts", ".tsx", ".js", ".json", ".md", ".toml",
      ".yaml", ".yml", ".ps1", ".txt", ".csv", ".html", ".css", "看看写了啥", "文档写了什么", "说明文档",
      "里的端口配置", "读出来", "打开第二个文件", "看看这个目录结构", "看看桌面上的", "这段代码", "只读")),
    ("file_list", 3.5, ("file_list", "glob_files"),
     ("有哪些文件", "列一下文件", "列出文件", "看目录", "列目录", "文件夹里", "目录里有什么",
      "目录结构", "看看目录", "工作区里有什么", "目录下的文件", "项目根目录的文件")),
    ("glob_files", 4.2, ("glob_files", "file_list"),
     ("glob", "通配符", "按后缀找", "所有 py 文件", "所有 .py", "匹配文件名", "文件在哪里",
      "文件名匹配", "在哪几个文件")),
    ("grep_search", 4.2, ("grep_search", "file_read"),
     ("代码里哪里", "哪里定义", "在哪定义", "哪里用了", "哪里调用", "搜代码", "代码里搜", "全局搜",
      "全文搜索", "搜索文本", "正则搜", "正则", "正则表达式", "按正则", "grep", "这个函数在哪",
      "哪些文件包含", "关键字搜", "搜一下代码", "文本行")),
    ("file_create", 4.4, ("file_create", "proj_write", "file_patch"),
     ("新建文件", "创建文件", "建个文件", "写一个文件", "写个文件", "生成文件", "保存成文件",
      "保存到文件", "写入新文件", "另存为", "保存这段代码", "新建一个 hello", "写一个新函数",
      "生成", "写入", "保存为", "导出", "交付物", "简报", "纪要")),
    ("office_doc", 4.8, ("office_doc",),
     ("office_doc", "word", "excel", "pdf", "docx", "xlsx", "pptx",
      ".docx", ".xlsx", ".pptx", ".pdf", "合并pdf", "拆分pdf", "转pdf", "导出pdf",
      "做个表格", "生成表格", "做个excel", "做张表", "工作簿", "幻灯片", "演示文稿")),
    ("browser_ctl", 4.6, ("browser_ctl",),
     ("browser_ctl", "浏览器自动化", "操作浏览器", "浏览器自动", "点击网页", "网页按钮",
      "网页表单", "自动填表", "填一下网页", "网页截图", "浏览器截图", "网页快照",
      "操控浏览器", "在网页里点", "网页上填写")),
    ("workbench", 4.9, ("workbench_query", "workbench_action"),
     ("workbench_query", "workbench_action", "私人工作台", "便利贴", "钥匙库", "钥匙串",
      "备忘库", "我的备忘", "工作台备忘", "工作台的备忘", "监控仓库", "仓库流量", "仓库访问量",
      "仓库访客", "github流量", "存个快照", "流量快照", "star墙", "钥匙填到模型")),
    ("canvas", 4.9, ("canvas_query", "canvas_action"),
     ("canvas_query", "canvas_action", "无限画布", "画布上", "画布里", "画布", "生图", "画张图", "画一张",
      "画幅画", "ai绘画", "出图", "改图", "参考图", "生成视频", "图生视频", "文生视频", "视频生成",
      "3d模型", "3d建模", "建模", "立体模型", "glb", "blender建模", "视频抽帧", "截一帧",
      "拼成视频", "图片合成视频", "创作画布")),
    ("connectors", 4.9, ("connector_query", "connector_action"),
     ("connector_query", "connector_action", "github", "issue", "issues", "提issue", "建issue",
      "查issue", "关issue", "pull request", "合并请求", "提pr", "开pr", "建pr", "pr列表",
      "pr详情", "pr评论", "pr合并", "合并pr", "关pr", "外部服务连接器", "外部连接器", "连接器配置",
      "ci状态", "流水线检查", "流水线状态", "分支列表", "仓库文件",
      "gitee", "码云", "render", "部署状态", "部署日志", "部署失败", "线上日志", "重新部署",
      "r2", "cloudflare", "对象存储", "存储桶", "存储对象")),
    ("patch_text", 4.5, ("patch_text", "file_patch", "file_read"),
     ("精确替换", "局部修改", "改这几行", "改这一行", "改成", "改为", "替换这段", "更新文件",
      "帮我改", "改一下文件")),
    ("file_patch", 4.2, ("file_patch", "patch_text", "file_read"),
     ("修改文件", "修改代码", "改代码", "修 bug", "修一下", "报错", "补丁", "重构", "补上异常处理",
      "修改一下", "大面积重写")),
    ("proj_inspect", 3.8, ("proj_inspect", "file_list", "file_read"),
     ("项目结构", "项目文件", "项目目录", "项目源码", "查看项目", "项目的目录结构", "依赖配置")),
    ("proj_write", 4.0, ("proj_write", "proj_patch"),
     ("写进项目", "项目里新建", "项目里新增文件")),
    ("proj_patch", 4.0, ("proj_patch", "proj_inspect"),
     ("改项目文件", "项目里修改", "项目文件改写")),
    ("file_outline", 4.5, ("file_outline",),
     ("符号大纲", "函数大纲", "文件大纲", "有哪些函数", "列出函数", "函数列表", "文件里有哪些函数")),
    ("find_references", 4.5, ("find_references", "search_symbols", "grep_search"),
     ("谁引用了", "引用处", "引用位置", "所有引用", "调用处", "调用方有哪些", "哪些地方调用了",
      "被谁调用", "在哪里被调用", "引用关系", "被谁引用")),
    ("search_symbols", 4.2, ("search_symbols", "file_outline"),
     ("跳转到定义", "的定义位置", "定义位置看看", "符号定义", "符号索引", "找函数定义", "找类定义")),
    ("lsp", 4.5, ("lsp", "grep_search"),
     ("lsp", "类型检查", "语言服务器", "类型报错", "静态检查", "类型错误")),
    ("git_inspect", 4.5, ("git_inspect",),
     ("git status", "git diff", "git log", "看 git", "git 状态", "未提交", "提交记录", "提交记录",
      "改了哪些文件", "diff 给我看", "查看一下 git", "看 git diff")),
    ("shell_run", 4.2, ("shell_run",),
     ("运行命令", "执行命令", "跑一下命令", "终端", "命令行", "powershell", "bash", "shell",
      "npm ", "pip install", "执行一下", "跑个 shell", "git commit", "git push", "切一个新的分支",
      "帮我提交一下", "把代码 push", "用命令行执行",
      "删除文件", "删掉文件", "删掉这个文件", "删除这个文件", "清理残留",
      "移动文件", "复制文件", "重命名文件")),
    ("run_tests", 4.6, ("run_tests", "shell_run"),
     ("跑测试", "运行测试", "跑一下测试", "pytest", "单元测试", "回归测试", "测试套件", "npm test",
      "测试过了没有", "跑一下单元测试", "检查刚才的改动", "仓库测试", "测试用例", "失败的用例",
      "测试失败", "跑测试用例")),
    ("now", 4.0, ("now",),
     ("现在几点", "当前时间", "现在什么时间", "今天日期", "今天几号", "现在的时间")),
    ("kb_query", 4.3, ("kb_query",),
     ("知识库", "资料库", "知识库里", "项目笔记", "查资料库", "之前存的资料", "收录的资料",
      "查笔记", "笔记里", "知识库检索", "知识库里找找")),
    ("kb_write", 4.3, ("kb_write", "kb_query"),
     ("加入知识库", "存进知识库", "存到知识库", "写进知识库", "收录进知识库", "添加进知识库", "存进知识库一份")),
    ("memory_query", 4.2, ("memory_query",),
     ("记忆", "记住过", "你还记得", "你记得我", "我说过什么", "我的偏好", "我喜欢什么", "我的习惯",
      "上次说的", "我之前说", "我以前提", "回忆一下", "记忆里的", "长期记忆", "之前跟你说过", "帮我回忆", "上次我们定的")),
    ("remember_fact", 4.4, ("remember_fact", "memory_query"),
     ("记住以后", "帮我记住", "你记住", "请记住", "记一下", "以后都", "以后叫我", "记下来", "记一条",
      "补充记一条", "记住这个偏好", "记住这条", "方便以后用")),
    ("remember_event", 4.2, ("remember_event", "memory_query"),
     ("记住这件事", "记个事", "记件事", "把这件事记下", "发生过的事记下来")),
    ("forget_fact", 4.5, ("forget_fact", "memory_query"),
     ("忘掉这个事实", "忘掉我", "忘记我", "删除记忆里的")),
    ("schedule_create", 4.6, ("schedule_create", "schedule_list"),
     ("定时", "提醒我", "提醒一下", "每天早", "每天晚上", "每周", "到点提醒", "分钟后提醒",
      "小时后提醒", "定时任务", "闹钟", "日程提醒", "几点叫我", "定期执行", "每半小时",
      "叫我起床", "定时执行", "再设一个")),
    ("schedule_list", 4.5, ("schedule_list", "schedule_query"),
     ("有哪些定时", "定时任务列表", "设置了哪些提醒", "定时任务有哪些", "已设置的提醒", "哪些提醒")),
    ("schedule_cancel", 4.5, ("schedule_cancel", "schedule_toggle"),
     ("取消那个每天提醒", "删除定时任务", "关闭定时任务", "取消定时任务", "取消那个提醒")),
    ("schedule_toggle", 4.4, ("schedule_toggle", "schedule_cancel"),
     ("暂停一下", "暂停提醒", "开关定时任务", "启用定时任务")),
    ("schedule_run_now", 4.4, ("schedule_run_now",),
     ("立即执行一次", "立即运行定时任务", "手动执行一次定时任务", "马上跑一次定时")),
    ("schedule_runs", 5.0, ("schedule_runs",),
     ("运行记录", "执行记录", "历史运行记录")),
    ("business_create", 4.3, ("business_create", "business_run"),
     ("创建业务任务", "新建业务任务", "发起业务任务", "在任务中心创建", "业务流程跑起来")),
    ("business_list", 4.2, ("business_list", "business_query"),
     ("业务任务列表", "任务中心的任务", "有哪些业务任务", "任务在进行", "业务任务中心的任务")),
    ("business_query", 4.2, ("business_query", "business_get"),
     ("业务任务的执行进度", "业务任务进度", "业务任务的执行", "任务详情", "查一下那个业务任务")),
    ("business_run", 4.4, ("business_run", "business_create"),
     ("重跑一下失败", "重跑那个业务任务", "运行业务任务", "重试业务任务", "流程跑起来")),
    ("business_approve", 4.4, ("business_approve", "business_query"),
     ("审批通过业务任务", "待确认的那一步", "审批业务任务", "确认业务任务步骤")),
    ("business_templates", 4.4, ("business_templates",),
     ("业务任务模板", "工作流模板", "任务模板可以用")),
    ("task_plan", 3.5, ("task_plan_update", "get_task_plan"),
     ("任务计划", "列个计划", "制定计划", "拆解步骤", "计划步骤", "更新计划", "看看计划", "分几步做")),
    ("goals", 3.5, ("create_goal", "list_goals", "update_goal_steps", "set_goal_status", "complete_goal"),
     ("长期目标", "目标", "目标列表", "新建目标", "设定目标", "目标进度", "完成目标", "创建目标")),
    ("computer_inspect", 4.4, ("computer_inspect",),
     ("截图", "截屏", "看屏幕", "屏幕上是什么", "现在屏幕上", "桌面窗口", "看一下桌面", "当前窗口",
      "前台应用", "剪贴板内容", "屏幕截图")),
    ("computer_action", 4.3, ("computer_action", "computer_inspect"),
     ("点击一下", "点一下屏幕", "鼠标点击", "键盘输入", "按回车", "快捷键", "帮我点开",
      "输入文字", "滚动页面", "双击", "右键点击", "确定按钮")),
    ("computer_task", 4.3, ("computer_task", "computer_action", "computer_inspect"),
     ("帮我操作电脑", "操作桌面软件", "操作电脑打开", "用微信发", "自动操作软件", "用电脑帮我", "帮我打开计算器")),
    ("blender", 4.5, ("model_compose_blender", "blender_run", "blender_render", "blender_inspect", "preview_file", "file_patch", "skill"),
     ("blender", "建模", "3d 模型", "3d模型", "三维", "3d", "渲染一张", "三维模型", ".blend", "bpy", "立方体", "手办")),
    ("js_3d_modeling", 4.5, ("model_compose_web3d", "preview_file", "file_create", "file_patch", "browser_ctl"),
     ("three.js", "threejs", "js 建模", "js建模", "用 js 建模", "3d 网页", "三维网页", "网页 3d",
      "网页3d", "webgl", "用网页建", "用网页做", "three 建模", "js 捏", "three建模")),
    ("preview_file", 4.4, ("preview_file",),
     ("preview_file", "预览效果", "打开预览", "看看效果", "看下效果", "看下渲染", "检查渲染",
      "看效果", "看看渲染", "预览文件", "帮我预览", "预览 html", "预览 svg", "效果图看看",
      "看看生成的网页", "看看网页效果", "图片附件：", "查看图片实际画面")),
    ("spawn_agent", 4.4, ("spawn_agent", "spawn_agents"),
     ("子代理", "派一个 agent", "多智能体并行", "开几个 agent", "拆给多个")),
    ("skill", 4.0, ("skill", "skill_run"),
     ("加载技能", "技能包", "查看技能", "可用的技能", "技能脚本", "加载一下数据分析的 skill")),
    ("revert_file", 4.2, ("revert_file_change", "file_patch"),
     ("撤销刚才那一处文件修改", "撤销文件修改", "回滚这次文件", "恢复刚才改的文件")),
    ("pdf_read", 3.2, ("web_fetch", "file_read"),
     ("pdf 里", "这份 pdf", "pdf 文件内容")),
)

# 多条件组合规则：(组名, 权重, 工具名集合, 必须全部出现的子串元组) —— 处理“改 + 文件”跨词组合
_COMBOS: tuple[tuple[str, float, tuple[str, ...], tuple[str, ...]], ...] = (
    ("combo_create_file", 4.6, ("file_create", "file_patch"),
     ("新建", "文件")),
    ("combo_create_doc", 4.4, ("file_create",),
     ("写成", "文档")),
    ("combo_write_code", 4.2, ("file_create", "file_patch"),
     ("写", "文件")),
    ("combo_save_file", 4.3, ("file_create",),
     ("保存", "文件")),
    ("combo_append_file", 4.5, ("file_patch", "patch_text"),
     ("加到", "末尾")),
    ("combo_append_config", 4.4, ("file_patch", "patch_text"),
     ("配置文件", "加")),
    ("combo_replace_config", 4.5, ("patch_text", "file_patch"),
     ("替换", "配置")),
    ("combo_patch_py", 4.6, ("patch_text", "file_patch"),
     ("修改", ".py")),
    ("combo_patch_file", 4.5, ("patch_text", "file_patch"),
     ("修改", "文件")),
    ("combo_fix_module", 4.3, ("file_patch", "patch_text"),
     ("补上", "代码")),
    ("combo_clean_lines", 4.5, ("file_patch", "patch_text"),
     ("删掉", "保存")),
    ("combo_all_py_glob", 4.5, ("glob_files",),
     (".py", "列出来")),
    ("combo_core_lock_find", 4.6, ("glob_files", "grep_search"),
     ("找找", ".json")),
    ("combo_search_include", 4.5, ("grep_search",),
     ("包含", "的位置")),
    ("combo_search_word", 4.5, ("grep_search",),
     ("搜一下", "代码")),
    ("combo_grep_mentions", 4.6, ("grep_search",),
     ("todo", "文件")),
    ("combo_git_recent", 4.6, ("git_inspect",),
     ("最近", "提交")),
    ("combo_git_diff", 4.6, ("git_inspect",),
     ("改了哪些文件", "diff")),
    ("combo_git_commit", 4.5, ("shell_run",),
     ("提交", "代码")),
    ("combo_py_run", 4.5, ("shell_run",),
     ("python", ".py")),
    ("combo_mem_proc", 4.4, ("shell_run",),
     ("进程", "内存")),
    ("combo_kb_ingest", 4.5, ("kb_write", "kb_query"),
     ("文档", "知识库")),
    ("combo_kb_ingest_pdf", 4.4, ("kb_write",),
     ("导入", "知识库")),
    ("combo_kb_list_like", 4.2, ("kb_query",),
     ("知识库", "有哪些")),
    ("combo_followup_timeouts", 4.4, ("file_patch", "patch_text"),
     ("里面", "改成")),
    ("combo_followup_commit", 4.5, ("shell_run", "git_inspect"),
     ("那就", "提交")),
    ("combo_followup_fix", 4.5, ("file_patch", "patch_text"),
     ("报错", "修")),
    ("combo_schedule_view", 4.6, ("schedule_list",),
     ("查看", "定时任务")),
    ("combo_schedule_cancel", 4.6, ("schedule_cancel",),
     ("取消", "定时任务")),
    ("combo_sched_list_all", 4.6, ("schedule_list",),
     ("查看", "定时")),
    ("combo_sched_pause", 4.5, ("schedule_toggle",),
     ("暂停", "闹钟")),
    ("combo_sched_run_now", 4.5, ("schedule_run_now",),
     ("立即执行", "定时任务")),
    ("combo_biz_create2", 4.5, ("business_create",),
     ("创建一个", "业务任务")),
    ("combo_biz_list2", 4.5, ("business_list",),
     ("业务任务", "列表")),
    ("combo_biz_progress", 4.4, ("business_query", "business_get"),
     ("业务任务", "进度")),
    ("combo_biz_detail", 4.4, ("business_get", "business_query"),
     ("业务任务", "详情")),
    ("combo_biz_tpl", 4.4, ("business_templates",),
     ("模板", "业务任务")),
    ("combo_computer_click", 4.5, ("computer_action",),
     ("点击", "按钮")),
    ("combo_computer_type", 4.5, ("computer_action", "computer_task"),
     ("输入", "一段话")),
    ("combo_skill_load", 4.5, ("skill",),
     ("skill", "加载")),
    ("combo_read_fetch_search", 4.4, ("file_read", "web_search"),
     ("报错", "搜一下")),
    ("combo_search_fetch", 4.4, ("web_search", "web_fetch"),
     ("搜", "打开看看")),
    ("combo_readonly_file", 4.6, ("file_read",), ("只读", "文件")),
    ("combo_pc_open_app", 4.4, ("computer_task", "computer_action"), ("电脑", "打开")),
    ("combo_save_proj_file", 4.6, ("file_create", "proj_write"), ("存到", "项目文件")),
    ("combo_run_test_word", 4.5, ("run_tests", "shell_run"), ("测试", "有没有失败")),
    ("combo_run_test_exec", 4.4, ("run_tests",), ("测试", "运行")),
    ("combo_run_test_exec2", 4.4, ("run_tests",), ("测试", "跑一下")),
    ("combo_preview_svg_effect", 5.2, ("open_url",), ("效果", "svg")),
    ("combo_preview_html_effect", 5.2, ("open_url",), ("效果", "html")),
    ("combo_del_svg_path", 4.8, ("shell_run",), ("删掉", ".svg")),
    ("combo_del_clean_svg_path", 4.8, ("shell_run",), ("清理", ".svg")),
)

# 工具族成对规则：命中主工具时一并带入同伴，消除“相近常驻替代隐藏工具”
_PAIR_ADD: dict[str, tuple[str, ...]] = {
    "web_search": ("web_fetch",),
    "web_fetch": ("web_search",),
    "file_list": ("file_read",),
    "file_read": ("file_list",),
    "grep_search": ("glob_files", "file_read"),
    "glob_files": ("grep_search", "file_read"),
    "file_outline": ("grep_search", "file_read"),
    "search_symbols": ("find_references", "file_read"),
    "find_references": ("search_symbols", "file_read"),
    "lsp": ("grep_search", "file_read"),
    "patch_text": ("file_read",),
    "file_patch": ("file_read", "patch_text"),
    "file_create": ("file_read",),
    "office_doc": ("file_read",),
    "kb_query": ("memory_query",),
    "kb_write": ("kb_query",),
    "remember_fact": ("memory_query",),
    "remember_event": ("memory_query",),
    "schedule_create": ("schedule_list",),
}

# 口语指代/承接信号
_COREFERENCE_HINTS = (
    "再试", "再跑", "再搜", "再查", "再来一次", "换一个", "换个词", "换个说法", "接着",
    "继续查", "继续搜", "接着查", "接着搜", "刚才那个", "刚刚那个", "上面那个", "这个链接",
    "这篇文章", "那个文件", "刚才的文件", "再来一遍", "重试一下", "重跑", "重新搜", "重新查",
)


def _clean_task_text(task: str) -> str:
    """剥掉 YoAi 拼给 Core 的任务板/知识前缀与 Plan/Goal 模式包装，只看用户真实意图。"""
    text = str(task or "")
    if "【当前请求】" in text:
        text = text.rsplit("【当前请求】", 1)[-1]
    if "用户请求：\n" in text:
        text = text.split("用户请求：\n", 1)[1]
    return text.strip()


def _hit(text: str, kw: str) -> bool:
    """字面关键词命中：纯英文单词按词边界，含点号/路径/中文的扩展名与短语按普通子串。"""
    low_t = text.lower()
    low_k = kw.lower().strip()
    if not low_k:
        return False
    if re.fullmatch(r"[A-Za-z0-9_-]+", low_k):
        return bool(re.search(rf"(?<![A-Za-z0-9_]){re.escape(low_k)}(?![A-Za-z0-9_])", low_t))
    return low_k in low_t


def is_light_smalltalk(text: str) -> bool:
    """高置信纯闲聊/表情/极短寒暄判定（零模型调用，宁保守勿误伤真实任务）。"""
    t = text.strip()
    if not t:
        return True
    low = t.lower().strip()
    low_strip = low.rstrip("!！?？。~～，, ")
    if low in _CASUAL_EXACT or low_strip in _CASUAL_EXACT or _CASUAL_RE.match(t):
        return True
    # 纯 emoji / 纯标点符号（如 😭、🤔、👍🏻）且无文字
    letters = re.sub(r"[\W_\d]+", "", t, flags=re.UNICODE)
    if not letters and len(t) <= 24:
        return True
    return False


_NEG_WRITE_TOOLS = frozenset({"file_patch", "patch_text", "file_create", "proj_patch", "proj_write"})
_NEG_TEST_TOOLS = frozenset({"run_tests"})


# 弱匹配兜底通用停用词：这些词出现在大量工具描述里，不能作为领域相关性的判据。
_WEAK_MATCH_STOP_TOKENS = frozenset({
    "文件", "文件夹", "目录", "路径", "命令", "终端", "执行", "运行", "查看", "看看", "列出",
    "内容", "工具", "系统", "当前", "相关", "数据", "修改", "删除", "创建",
    "操作", "处理", "使用", "返回", "支持", "如果", "需要",
    "用户", "记录", "信息", "列表", "查询", "设置", "状态", "成功", "指定",
})


def score_task_tools(task: str, agent: Any = None) -> tuple[dict[str, float], dict[str, Any]]:
    """对候选工具打分；返回 (分数表, 诊断信息)。仅打分本地已编译工具池里的真实工具名。"""
    text = _clean_task_text(task)
    all_names: set[str] = set()
    specs = list(getattr(agent, "_all_tool_specs", None) or ()) if agent is not None else []
    for s in specs:
        n = str(getattr(s, "name", "") or "")
        if n:
            all_names.add(n)
    restrict_names = agent is not None and bool(all_names)

    scores: dict[str, float] = {}

    def add(tools: tuple[str, ...], val: float) -> None:
        for pos, name in enumerate(tools):
            if name in NEVER_PRELOAD:
                continue
            if restrict_names and name not in all_names:
                continue
            # 规则首个工具为主目标给满分，同伴（兜底/配对）给 0.85 倍
            w = val if pos == 0 else val * 0.85
            scores[name] = scores.get(name, 0.0) + w

    neg_search = bool(_NEG_SEARCH_RE.search(text))
    neg_write = bool(_NEG_WRITE_RE.search(text))
    neg_remind = bool(_NEG_REMIND_RE.search(text))
    neg_test = bool(_NEG_TEST_RE.search(text))
    has_url = ("http://" in text.lower()) or ("https://" in text.lower())

    for group, weight, names, keywords in _RULES:
        if neg_search and group in ("web_search",) and not has_url:
            continue
        if neg_write and group in ("file_create", "patch_text", "file_patch", "proj_write", "proj_patch", "revert_file"):
            continue
        if neg_remind and group in ("schedule_create",):
            continue
        if neg_test and group == "run_tests":
            continue
        matched_weight = 0.0
        hit_count = 0
        for kw in keywords:
            if _hit(text, kw):
                hit_count += 1
                matched_weight = max(matched_weight, weight if len(kw) >= 2 else weight * 0.6)
                if len(kw) >= 4:
                    matched_weight = max(matched_weight, weight + 0.5)
        if hit_count >= 2:
            matched_weight = max(matched_weight, weight + 0.8)
        if matched_weight > 0:
            add(names, matched_weight)

    low_text = text.lower()
    for _group, weight, names, terms in _COMBOS:
        if neg_search and "web_search" in names and "file_read" not in names and not has_url:
            continue
        if neg_write and any(n in _NEG_WRITE_TOOLS for n in names):
            continue
        if neg_remind and any(n == "schedule_create" for n in names):
            continue
        if neg_test and "run_tests" in names:
            continue
        if all(term.lower() in low_text for term in terms):
            add(names, weight)

    # 显式写出工具英文名时直接给最高分
    for name in all_names:
        if len(name) >= 4 and name.lower() in low_text and name not in NEVER_PRELOAD:
            scores[name] = max(scores.get(name, 0.0), 8.0)

    # 未命中专门规则的宿主/插件/MCP 工具：描述+工具名分词弱匹配兜底。
    # 外部业务工具描述往往只有 6~12 个字，若要求 >=3 个重叠词几乎永远进不了首轮预载，
    # 模型只能连调多轮 find_tools/list_tools 白白烧掉工具轮次预算。这里放宽到 >=1 有效词
    # 并按重叠数梯度给分，受 Top 18 名额与 soft_cap 双重约束，不会让上下文无限膨胀。
    if specs and not is_light_smalltalk(text) and len(text) >= 6:
        from yoai.tool_resilience import _tokenize
        q_tokens = {
            t for t in _tokenize(text)
            if len(t) >= 2 and t.lower() not in _WEAK_MATCH_STOP_TOKENS
        }
        external_names = set(getattr(agent, "_external_tool_names", None) or ())
        # 当外部工具池本身很小（≤6 个）且非纯闲聊时，直接把外部工具放进候选预载：
        # 3~4 个业务小 schema 仅几百字符，却省掉 find_tools→load_tools 的 2~6 轮空转（上千字符历史+高延迟）。
        # 外部工具很多（如接了大量 MCP 服务器）时仍按词面重叠取 Top 6，避免上下文膨胀。
        _is_light_meta = is_light_smalltalk(text)
        if external_names and len(external_names) <= 6 and not _is_light_meta:
            for n in sorted(external_names):
                if n in scores or n in NEVER_PRELOAD or n not in all_names:
                    continue
                if (neg_write and n in _NEG_WRITE_TOOLS) or (neg_test and n in _NEG_TEST_TOOLS) or (neg_search and n == "web_search"):
                    continue
                add((n,), 3.4)
        weak_ext: list[tuple[int, str]] = []
        for s in specs:
            name = str(getattr(s, "name", "") or "")
            if not name or name in scores or name in NEVER_PRELOAD:
                continue
            if (neg_write and name in _NEG_WRITE_TOOLS) or (neg_test and name in _NEG_TEST_TOOLS) or (neg_search and name == "web_search"):
                continue
            desc = str(getattr(s, "description", "") or "")[:80].lower()
            if name in external_names:
                # 外部 MCP / 宿主插件工具：描述短，放宽到 >=1 领域词重叠即可预载
                hay = (name.replace("_", " ").lower() + " " + desc)
                overlap = sum(1 for t in q_tokens if t.lower() in hay)
                if overlap >= 1:
                    weak_ext.append((overlap, name))
            else:
                # 内置工具维持原 >=3 词门槛，避免 lsp / blender 等无关内置工具被泛词蹭进首轮
                overlap = sum(1 for t in q_tokens if t.lower() in desc)
                if overlap >= 3:
                    add((name,), 2.5)
        weak_ext.sort(key=lambda item: (-item[0], item[1]))
        for overlap, name in weak_ext[:6]:
            weight = 4.0 if overlap >= 3 else (3.6 if overlap == 2 else 3.1)
            add((name,), weight)

    if neg_search:
        scores.pop("web_search", None)
        if scores.get("web_fetch", 0) < 8.0:
            scores.pop("web_fetch", None)
    if neg_write:
        for n in _NEG_WRITE_TOOLS:
            if scores.get(n, 0) < 8.0:
                scores.pop(n, None)
    if neg_remind:
        scores.pop("schedule_create", None)
    if neg_test:
        scores.pop("run_tests", None)

    meta = {
        "text_len": len(text),
        "light": is_light_smalltalk(text) and not any(v >= 2.5 for v in scores.values()),
        "neg_search": neg_search,
        "neg_write": neg_write,
        "neg_remind": neg_remind,
        "neg_test": neg_test,
    }
    return scores, meta


def _hard_policy_allowed(agent: Any) -> set[str] | None:
    policy = getattr(agent, "_policy", None)
    if getattr(policy, "_yoai_strict_allowlist", False) and hasattr(policy, "allowed"):
        return set(getattr(policy, "allowed") or set())
    return None


def _session_key(agent: Any) -> str:
    cc = getattr(agent, "change_context", None) or {}
    sid = str(cc.get("session_id") or "") if isinstance(cc, dict) else ""
    return sid or f"__default__{id(agent)}"


def route_tool_names(agent: Any, task: str, *, soft_cap: int = 26) -> set[str]:
    """为当前任务计算本轮注入 registry 的工具名集合（含会话只增不删与核心元工具）。"""
    scores, meta = score_task_tools(task, agent)
    all_specs = list(getattr(agent, "_all_tool_specs", None) or [])
    all_names = {str(getattr(s, "name", "") or "") for s in all_specs}
    forbidden = set(NEVER_PRELOAD)
    if bool(getattr(agent, "_is_subagent", False) or getattr(agent, "_subagent_depth", 0)):
        forbidden |= {"spawn_agent", "spawn_agents"}

    selected: set[str] = {n for n in META_ALWAYS if n in all_names or n == "request_capability"}

    if meta["light"]:
        for n in LIGHT_CORE:
            if n not in forbidden and (n in all_names or n == "request_capability"):
                selected.add(n)
    elif _is_guard_turn(task):
        # guard（自检/返工/催办）轮：主任务会话已预装的工具经下方“只增不删”并集自动保留，
        # 不再拿 guard 提示词里的“执行/修改/文件”等词触发新工具族预装，避免 schema 膨胀
        # 与把写文件等工具误塞进自检轮。这里只补齐核对常用的少量只读工具。
        for n in _GUARD_READONLY_CORE:
            if n not in forbidden and n in all_names:
                selected.add(n)
    else:
        for n in TASK_COORD_TOOLS:
            if n not in forbidden and n in all_names:
                selected.add(n)
        # 得分 >= 2.5 的候选保留召回；主预载收紧为 Top 12（非元工具）+ Top 6 同伴，
        # 其余靠透明按需装载/find_tools 零额外轮次兜底，减少小模型首轮选择干扰。
        ranked = sorted(
            ((n, sc) for n, sc in scores.items() if sc >= 2.5 and n not in forbidden and n not in selected),
            key=lambda kv: (-kv[1], kv[0]),
        )
        picked = [n for n, _ in ranked[:12]]
        # 工具族成对补齐（同伴在池内且非禁止项）
        pair_added: list[str] = []
        neg_blocked: set[str] = set()
        if meta.get("neg_write"):
            neg_blocked |= _NEG_WRITE_TOOLS
        if meta.get("neg_test"):
            neg_blocked |= _NEG_TEST_TOOLS
        if meta.get("neg_search"):
            neg_blocked.add("web_search")
        if meta.get("neg_remind"):
            neg_blocked.add("schedule_create")
        for n in picked:
            if n in neg_blocked:
                continue
            for peer in _PAIR_ADD.get(n, ()):
                if peer in neg_blocked:
                    continue
                if peer not in forbidden and peer in all_names and peer not in picked and peer not in pair_added:
                    pair_added.append(peer)
        for n in picked + pair_added[:6]:
            selected.add(n)
        # 超长工具结果句柄回读小工具（只读、极短 schema）随任务模式常驻，保证折叠存根随时可读回
        if "read_tool_output" in all_names and "read_tool_output" not in forbidden:
            selected.add("read_tool_output")
        # 任务模式下把 read_tool_output 也放入动态可读集，确保首轮出站折叠后即可回读

    # 会话内“只增不删”：并上本会话此前轮次已可见工具，保持跨轮连续性与 schema 前缀稳定
    store = getattr(agent, "_route_session_active", None)
    if not isinstance(store, dict):
        store = {}
        try:
            agent._route_session_active = store
        except Exception:  # noqa: BLE001
            pass
    skey = _session_key(agent)
    prev: list[str] = list(store.get(skey, [])) if isinstance(store, dict) else []
    # 过滤此前会话集中已被策略收回/禁止预装的名字
    for n in prev:
        if n in forbidden or (n in all_names and n not in forbidden):
            selected.add(n)

    # 会话内显式动态装载（load_tools / find_tools / request_capability）与本轮工具过滤合并
    dyn = set(getattr(agent, "_dynamic_tools", None) or ())
    selected |= {n for n in dyn if n in all_names and n not in forbidden}

    # 软上限（保护最坏情况下 prompt 膨胀）：先留元工具、本轮新得分工具与动态装载，再留近期会话工具
    if len(selected) > soft_cap:
        keep_priority = set(selected - set(prev))
        ordered = [n for n in META_ALWAYS if n in selected]
        ordered += [n for n in sorted(selected, key=lambda x: (-scores.get(x, 0.0), x)) if n not in ordered]
        ordered += [n for n in prev if n in selected and n not in ordered]
        ordered += [n for n in selected if n not in ordered]
        selected = set(ordered[:max(soft_cap, min(len(selected), len(keep_priority)))])

    if meta.get("neg_write"):
        selected -= _NEG_WRITE_TOOLS
    if meta.get("neg_test"):
        selected -= _NEG_TEST_TOOLS
    if meta.get("neg_remind"):
        selected.discard("schedule_create")
    if meta.get("neg_search"):
        selected.discard("web_search")
        selected.discard("web_fetch")

    skill_wl = getattr(agent, "_skill_whitelist", None)
    if skill_wl is not None:
        selected = {n for n in selected if n in skill_wl}
    allowed = _hard_policy_allowed(agent)
    if allowed is not None:
        selected = {n for n in selected if n in allowed}

    # 持久化回会话集合（按 _all_tool_specs 规范顺序存，稳定且可重现）
    canon_order = {str(getattr(s, "name", "") or ""): i for i, s in enumerate(all_specs)}
    ordered_session = sorted(
        selected,
        key=lambda n: (canon_order.get(n, len(canon_order)), n),
    )
    if isinstance(store, dict):
        if len(store) > 256:
            for old_k in list(store.keys())[:64]:
                store.pop(old_k, None)
        store[skey] = ordered_session

    # 元工具名（如 request_capability）也放进白名单供 _meta_specs 匹配保留；
    # _apply_tool_filter 遍历 _all_tool_specs 时自然忽略不存在的普通工具名。
    return set(ordered_session)
