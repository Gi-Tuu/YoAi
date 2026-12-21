# 项目记忆 / 个人知识库（Knowledge Graph）

> 代码：`src/yoai/knowledge.py`、`src/yoai/knowledge_capture.py`、
> `apps/desktop-tauri/src/components/KnowledgePage.tsx`、
> `KnowledgeGraphCanvas.tsx`、`knowledge.css`、`apps/desktop-tauri/runtime/yoai_runtime.py`。
> 测试：`tests/test_knowledge.py`、`tests/test_knowledge_capture.py`、
> `apps/desktop-tauri/tests/knowledge-page.test.tsx`。

## 目标与边界

- **项目记忆**：每个项目（`ProjectStore` 的 project id）一份独立作用域；**个人知识库**：`global` 作用域。
- **可沉淀**：用户可在「记忆」页手动新建 / 编辑 / 导入 Markdown；模型通过 `kb_*` 工具保存决策、约定、事实、资料。
- **可检索**：自然语言查询清洗（停用词/口语）+ 中文二元/三元组与英文词 + 轻量领域同义词扩展 + 文档频次（IDF）加权 + 标题/标签/正文/精确短语加权排序；返回 `score`、`matched_terms`、`snippet`。自动注入优先用检索命中，只补充置顶/高重要度背景并做近重复折叠，减少无关条目稀释。`knowledge_context=False` 或 `YOAI_KNOWLEDGE=0` 关闭。
- **可关联**：显式关系（`kb_link` / UI 添加）、正文标题互相提及自动 `mentions`、标签在图谱投影为 `#tag` 枢纽节点。
- **零外部依赖 / 不绑定其他项目**：独立 JSON 存储，不复用 Graphiti 等外部项目代码，不引入图数据库或额外服务。
- **与 Core Memory 解耦**：`PersonalContext` / `TemporalMemory` 继续负责个人事实与时间事件；知识库是独立的长期条目层，避免污染既有记忆门控语义。

## 数据模型（`<data_dir>/knowledge/graph.json`）

```jsonc
{
  "version": 1,
  "entries": [{
    "id": "k-xxxxxxxxxx",
    "title": "发布约定",
    "content": "发布前同步 runtime 与 python 随包副本……",
    "kind": "convention",            // note/fact/decision/convention/goal/file/insight
    "tags": ["发布", "桌面端"],       // 去重、去 #、最多 12 个
    "scope": "global",               // "global" 或项目 id
    "source": "user",                // manual/agent/user/import
    "importance": 4,                 // 1..5
    "pinned": true,
    "created_at": "…", "updated_at": "…"
  }],
  "edges": [{
    "id": "e-xxxxxxxxxx", "source": "k-a", "target": "k-b",
    "relation": "related",           // related/mentions/depends_on/part_of/decided/source/contradicts
    "weight": 1.0, "created_at": "…"
  }],
  "candidates": [{
    "id": "cand-xxxxxxxxxx",
    "title": "包管理器约定", "content": "以后都用 pnpm",
    "kind": "convention", "tags": ["约定"], "scope": "global",
    "source": "rule-heuristic",      // rule-heuristic / assistant-summary / …
    "reason": "检测到约定 / 规范类表述",
    "confidence": 0.78, "created_at": "…"
  }]
}
```

- 候选收件箱（`candidates`）最多保留 100 条；超限时按 `(confidence, created_at)` 保留更高置信度/更新的候选。同主题/近似候选会原地更新并累计 `duplicate_count`，不重复打扰；旧版 `graph.json` 缺少该字段时自动按空列表加载。

- 原子写（临时文件 + `fsync` + `os.replace`），线程锁保护；损坏文件备份为 `graph.json.corrupt` 后从空库恢复。
- 条目上限 2000；超出返回可读错误。每对节点只保留一条边；显式 `link` 会更新关系类型，自动提及不会覆盖显式关系。
- 自动提及：标题长度 ≥ 2，且出现于另一条目正文/标题；每条新增最多自动连 6 条。跨作用域只在可见时连接（项目 ↔ global）。
- 标签节点不落盘、不占条目额度：`graph()` 按当前可见条目实时投影出 `tag:<标签>` 节点与 `tagged` 边。
- `snapshot(scope)`：`scope=""` 全部；`global` 仅个人库；项目 id 仅该项目条目。`search/render_context` 在项目作用域下默认带上 `global`。

## Agent 工具与自动上下文

| 工具 | 性质 | 说明 |
|---|---|---|
| `kb_query(action="search", query, scope_filter?, limit?)` | 只读 | 当前作用域 + global；`scope_filter="global"` 或 `"all"` |
| `kb_query(action="get", entry_id)` | 只读 | 完整条目 + 关系邻居 |
| `kb_write(action="remember", title, content, kind, tags, importance, link_to?)` | 写入 | 固定写入当前会话作用域，模型不能跨作用域写 |
| `kb_write(action="update", entry_id, …)` | 写入 | 修改标题/正文/类型/标签/重要度 |
| `kb_write(action="link", source_id, target_id, relation)` | 写入 | 建立/更新显式关系 |
| `kb_delete(entry_id)` | 写入 | 删除条目及其关系（独立保留，避免混入普通写入） |

- **自动注入**：`YoAiAgent.astream(task)` 调 `KnowledgeStore.context_block(scope, task, max_chars)`，把检索命中（最多 5 条）+ 置顶/高重要度补充条目（查询命中时最多 6 条，无查询时最多 7 条）拼成前缀（默认 1400 字，`YOAI_KNOWLEDGE_CONTEXT_CHARS` 可调），再附 `【当前请求】`。
- **会话作用域**：聊天/IM/定时会话为 `global`；项目会话由 `kwargs_for_session` 传 `knowledge_scope=proj.id`，自动检索时带全局知识。
- **子代理**：`SUBAGENT_EXCLUDED_TOOLS` 排除 `kb_write/kb_delete`，保留 `kb_query` 只读知识，避免子代理写入归属不清。
- **权限**：
  - 智能档白名单（`bootstrap.readonly_and_internal`）：`kb_query` 自动放行；写入工具走审批。
  - 定时任务无人值守：`scheduler/policy.READ_ONLY_TOOLS` 加入 `kb_query`；写入工具**不**进入 `DEFAULT_UNATTENDED`（不擅自改长期事实/知识）。
- 运行时轻量隔离与模块化：`KnowledgeStore` 可单独注入 `YoAiAgent(knowledge=..., knowledge_scope=...)`，便于测试与后续外接。

## 自动沉淀与待确认收件箱

- 提取器 `src/yoai/knowledge_capture.py` 为确定性启发式（零模型调用、可测试）：
  - **明确“记住”**（`记住：…` / `帮我记一下…` / `remember …`）→ 高置信度（0.95），`auto=True`，直接写入当前会话作用域（项目会话为 project id，其余 `global`）。
  - **指代上一轮**（“记住刚才的结论 / 记住这个”）→ 从本轮助手最终回复截取摘要，`auto=False` 进待确认（`source=assistant-summary`，0.62）。
  - **规则启发式**（`以后都用 / 以后统一 / 统一用 / 约定： / 决定 / 改为 / 采用 / 我习惯…`）→ 进待确认（`source=rule-heuristic`，0.64–0.78）；问句、条件/举例、转述（“你刚才说… / 听说…”）、临时决定、口语填充词、闲聊、slash 命令、普通任务不产生候选。
- 写入统一走 `KnowledgeStore.capture(candidate)`：
  - 与已有条目精确/近似重复（归一化相等或相似度阈值）→ `duplicate`，显式记住可补充已有条目（`updated`）；同标题但内容明显不同的显式记住 → 直接更新已有条目并记录历史版本；
  - 与待确认候选同主题/近似 → 原地更新候选（`pending` + `updated=True`）或 `duplicate_candidate`；低置信度（< 0.55）启发式候选直接 `ignored`；
  - 启发式检测到与已有条目冲突 → 进入收件箱并在 `reason` / `conflict_with` 标明；
  - `auto=True` → `saved` 直接入条目（decision/convention 默认重要度 4，其余 3）；
  - 手动新增/模型 `kb_remember`/导入统一走 `merge_or_add`：重复合并标签/重要度/来源，同标题冲突按新内容更新并保留历史。
- 待确认处理：`accept_candidate(id)`（接受时再次查重：重复则合并标签，同标题冲突则更新并留历史；`created=False`）、`dismiss_candidate(id)`、`accept_all_candidates(scope=None)`；接受后的条目保留候选原 `source` 便于审计。
- **个人事实回填**：`import_personal_facts(facts, scope="global")` 把 `PersonalContext` 键值事实转为 `kind=fact`、`source=personal-facts`、标签 `个人事实` 的条目；同范围归一化标题幂等跳过未变化值，值变化时更新由本模块管理的条目（`updated`），手动维护的同名条目不被覆盖；空值/空键计入 `skipped`，非字符串值 JSON 序列化。
- **runtime 接线**：正常对话结束发送 `status done` 后调用 `_capture_knowledge_after_run()`；跳过定时任务会话、跳过本轮已调用 `kb_remember` 的回合；有自动写入或新候选时推送 `knowledge.changed {scope, saved, pending, message}`。失败只记日志，不影响对话。
- `snapshot(scope)` 增加 `candidates`（全部待确认，按时间倒序）与 `stats.candidates`。

## Runtime 协议（前端 ↔ Python）

| 命令 | 行为 |
|---|---|
| `knowledge.state {scope?}` | 推 `knowledge.state`：`scope/projects/entries/edges/graph/stats` |
| `knowledge.add {title, content, kind?, tags?, scope?, importance?, pinned?, links?}` | 新增/去重合并/同标题冲突更新 → `knowledge.ack`（含 `created/action`）+ 推送最新 state |
| `knowledge.update {id, …}` | 修改任意字段（含 `pinned`）→ ack + state |
| `knowledge.delete {id}` | 删除条目及关系 → ack + state |
| `knowledge.link {source, target, relation?}` | 显式关联 → ack + state |
| `knowledge.unlink {edge_id? | source+target}` | 删除关系 → ack + state |
| `knowledge.import {text, scope?, tags?, kind?}` | Markdown `#` 标题拆条，否则按空行分段，最多 200 条；重复跳过、同标题变更合并更新 → ack(`imported/updated`) + state |
| `knowledge.inbox_accept {id, scope?}` | 保留候选为条目（重复则合并/冲突更新）→ ack(`created/updated`) + state |
| `knowledge.inbox_dismiss {id, scope?}` | 丢弃候选 → ack + state |
| `knowledge.inbox_accept_all {scope?}` | 批量保留（`scope=""` 全部）→ ack(`accepted/created/merged`) + state |
| `knowledge.backfill_facts {scope?}` | 读取 `PersonalContext` 回填个人事实到知识库 → ack(`imported/updated/skipped`) + state |
| `knowledge.changed {scope, saved[], pending[], message}` | 后端主动推送（对话自动沉淀后），前端提示并刷新当前范围 |

- 错误通过统一 `error` 消息返回（`source="knowledge"`），页面用 toast 展示；非法 scope/标签/标题由 `KnowledgeError` 拦截。

## 前端「记忆」页

- 侧栏主页入口：`galaxy / knowledge / schedule / comms`（`lib/sidebar.ts`）；`PagePulse` 信号 `knowledge.state`。
- 头部：范围 tab（全部 / 个人知识库 / 项目列表）、统计（条目 / 关系 / 标签 / 待确认）、搜索、回填个人事实（仅全部/个人范围）、待确认 pill/弹层（逐条保留/丢弃、全部保留；候选清空后自动收起）、导入、新建条目。
- 收件箱弹层展示候选标题、类型、正文、置信度、归属范围、命中原因与来源；监听 `knowledge.changed` 提示并重新拉取当前范围。
- 关系图谱（`KnowledgeGraphCanvas`，纯 Canvas 2D）：
  - 深色星图风格（黑底、白灰条目节点、空心标签枢纽、细灰连线、微弱星空点阵与辉光）。
  - 力导向布局（斥力 + 弹簧 + 中心引力 + 碰撞），增量更新保留已有节点位置；新节点才重新热启动。
  - 交互：拖拽节点、拖拽空白平移、滚轮缩放（以光标为中心）、放大/缩小/适应画布按钮；点击节点选中、点击标签枢纽列出标签下条目。
  - 标签避让：选中/邻居/置顶/高亮/标签枢纽优先；缩放 ≥ 1.0 或节点 ≤ 26 时尽量全显；标签带深色描边保证可读。
  - 搜索 / 类型 / 标签筛选时高亮匹配节点并淡化其余节点与连线；选中节点时高亮其直接邻居。
- 侧栏：默认浏览列表（搜索/类型/标签筛选、置顶标记、摘要、归属、更新时间）；选中条目 → 详情（类型、归属、置顶、重要度、正文、标签、关系列表、添加关系、编辑/置顶/删除）；选中标签 → 标签下条目列表。
- 弹层：新建/编辑条目、导入 Markdown/文本、删除确认；操作结果 toast。
- 响应式：≤ 820px 图谱与侧栏上下堆叠；支持 `prefers-reduced-motion`。

## 验证与同步

- 后端：`tests/test_knowledge.py`（存储/关系/搜索/上下文/工具/权限/子代理过滤/runtime 协议）、`tests/test_knowledge_capture.py`（候选提取/收件箱/去重/回填/runtime 自动捕获与跳过规则）。
- 前端：`apps/desktop-tauri/tests/knowledge-page.test.tsx`（画布/筛选/增删改/关系/导入/收件箱/回填/`knowledge.changed` 刷新）。
- 改动 `agent.py` / `knowledge.py` / `knowledge_capture.py` / `runtime/yoai_runtime.py` 后需同步随包副本（runtime 4 处 + `resources/python/Lib/site-packages/yoai` 两处）并跑 `tests/test_runtime_copies.py`。