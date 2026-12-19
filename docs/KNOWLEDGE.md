# 项目记忆 / 个人知识库（Knowledge Graph）

> 代码：`src/yoai/knowledge.py`、`apps/desktop-tauri/src/components/KnowledgePage.tsx`、
> `KnowledgeGraphCanvas.tsx`、`knowledge.css`、`apps/desktop-tauri/runtime/yoai_runtime.py`。
> 测试：`tests/test_knowledge.py`、`apps/desktop-tauri/tests/knowledge-page.test.tsx`。

## 目标与边界

- **项目记忆**：每个项目（`ProjectStore` 的 project id）一份独立作用域；**个人知识库**：`global` 作用域。
- **可沉淀**：用户可在「记忆」页手动新建 / 编辑 / 导入 Markdown；模型通过 `kb_*` 工具保存决策、约定、事实、资料。
- **可检索**：标题 / 内容 / 标签加权检索 + 自动相关上下文注入 + 项目会话自动带上全局知识。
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
  }]
}
```

- 原子写（临时文件 + `fsync` + `os.replace`），线程锁保护；损坏文件备份为 `graph.json.corrupt` 后从空库恢复。
- 条目上限 2000；超出返回可读错误。每对节点只保留一条边；显式 `link` 会更新关系类型，自动提及不会覆盖显式关系。
- 自动提及：标题长度 ≥ 2，且出现于另一条目正文/标题；每条新增最多自动连 6 条。跨作用域只在可见时连接（项目 ↔ global）。
- 标签节点不落盘、不占条目额度：`graph()` 按当前可见条目实时投影出 `tag:<标签>` 节点与 `tagged` 边。
- `snapshot(scope)`：`scope=""` 全部；`global` 仅个人库；项目 id 仅该项目条目。`search/render_context` 在项目作用域下默认带上 `global`。

## Agent 工具与自动上下文

| 工具 | 性质 | 说明 |
|---|---|---|
| `kb_search(query, scope_filter?, limit?)` | 只读 | 当前作用域 + global；`scope_filter="global"` 或 `"all"` |
| `kb_get(entry_id)` | 只读 | 完整条目 + 关系邻居 |
| `kb_remember(title, content, kind, tags, importance, link_to?)` | 写入 | 固定写入当前会话作用域，模型不能跨作用域写 |
| `kb_update(entry_id, …)` | 写入 | 修改标题/正文/类型/标签/重要度 |
| `kb_link(source_id, target_id, relation)` | 写入 | 建立/更新显式关系 |
| `kb_delete(entry_id)` | 写入 | 删除条目及其关系 |

- **自动注入**：`YoAiAgent.astream(task)` 调 `KnowledgeStore.context_block(scope, task, max_chars)`，把检索命中 + 置顶/高重要度条目拼成前缀（默认 1400 字，`YOAI_KNOWLEDGE_CONTEXT_CHARS` 可调），再附 `【当前请求】`。`knowledge_context=False` 或 `YOAI_KNOWLEDGE=0` 关闭。
- **会话作用域**：聊天/IM/定时会话为 `global`；项目会话由 `kwargs_for_session` 传 `knowledge_scope=proj.id`，自动检索时带全局知识。
- **子代理**：`SUBAGENT_EXCLUDED_TOOLS` 排除 `kb_remember/kb_update/kb_link/kb_delete`，保留 `kb_search/kb_get` 只读知识，避免子代理写入归属不清。
- **权限**：
  - 智能档白名单（`bootstrap.readonly_and_internal`）：`kb_search`、`kb_get` 自动放行；写入工具走审批。
  - 定时任务无人值守：`scheduler/policy.READ_ONLY_TOOLS` 加入 `kb_search/kb_get`；写入工具**不**进入 `DEFAULT_UNATTENDED`（不擅自改长期事实/知识）。
- 运行时轻量隔离与模块化：`KnowledgeStore` 可单独注入 `YoAiAgent(knowledge=..., knowledge_scope=...)`，便于测试与后续外接。

## Runtime 协议（前端 ↔ Python）

| 命令 | 行为 |
|---|---|
| `knowledge.state {scope?}` | 推 `knowledge.state`：`scope/projects/entries/edges/graph/stats` |
| `knowledge.add {title, content, kind?, tags?, scope?, importance?, pinned?, links?}` | 新增 → `knowledge.ack` + 推送最新 state |
| `knowledge.update {id, …}` | 修改任意字段（含 `pinned`）→ ack + state |
| `knowledge.delete {id}` | 删除条目及关系 → ack + state |
| `knowledge.link {source, target, relation?}` | 显式关联 → ack + state |
| `knowledge.unlink {edge_id? | source+target}` | 删除关系 → ack + state |
| `knowledge.import {text, scope?, tags?, kind?}` | Markdown `#` 标题拆条，否则按空行分段，最多 200 条 → ack(`imported`) + state |

- 错误通过统一 `error` 消息返回（`source="knowledge"`），页面用 toast 展示；非法 scope/标签/标题由 `KnowledgeError` 拦截。

## 前端「记忆」页

- 侧栏主页入口：`galaxy / knowledge / schedule / comms`（`lib/sidebar.ts`）；`PagePulse` 信号 `knowledge.state`。
- 头部：范围 tab（全部 / 个人知识库 / 项目列表）、统计（条目 / 关系 / 标签）、搜索、导入、新建条目。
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

- 后端：`tests/test_knowledge.py`（存储/关系/搜索/上下文/工具/权限/子代理过滤/runtime 协议）。
- 前端：`apps/desktop-tauri/tests/knowledge-page.test.tsx`（画布/筛选/增删改/关系/导入/入口）。
- 改动 `agent.py` / `knowledge.py` / `runtime/yoai_runtime.py` 后需同步随包副本（runtime 4 处 + `resources/python/Lib/site-packages/yoai` 两处）并跑 `tests/test_runtime_copies.py`。