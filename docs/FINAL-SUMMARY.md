# YoAi 审查 · 评测基线 · 记忆层改造 — 最终成果总览

> 周期：2026-11-21 ~ 2026-11-22（主体，105 项任务全部完成）；
> 2026-11-24 产品能力补全（工具/渲染/过程可见/流式），见第九节；
> 2026-11-25 ~ 11-26 桌面端切换 Tauri 2、RSI 闭环与扩展体系（MCP/Skill），见第十节。
> 2026-12-09 模型网关改造 + 模型配置页，见文末"近期更新"。
> 测试数已随产品与扩展能力增长至 **521 passed + 3 skipped**（前端 48 passed），成绩口径不变（仍能复现）。
> 模型（评测期历史口径）：算里 `deepseek/deepseek-v4.1-flash-1017`（当时免费额度近乎无限，
> 故所有实验按"用量非约束"设计，关键结论均全量 500 题验证）。**当前生产后端**：
> 讯飞 MaaS `spark-x2.6`（10 亿词元/9 天）+ 可选 Responses API，见 `RESPONSES-PROVIDER-SETUP.md`。
> 口径声明：anscheck prompt / yes-no 判定逐字保留官方，**judge 由 gpt-4o 替换为 deepseek**
> （本机无 OpenAI key），分数不可与官方榜单直接对比。
> **内核改动口径（2026-11-24 修正）**：Core 是 YoAi 的产品内核，不是外部第三方，
> 可以改——但改动必须能跟随 Core 上游更新（优先 YoAi 侧扩展/覆盖，必要时
> 本地 fork + 上游版本锚点 + 可重放补丁）。2026-11-21~22 主体阶段确实零改动；
> 2026-11-24 thinking 透传分支已合并进 Core main（用户拍板"都是我的项目"）。

---

## 一、一句话结论

YoAi 主执行链路完整可用；建立了可复现的 LongMemEval 全量评测；
定位并修复了多个真实工程 bug；找到三个真瓶颈——
① **模型自记 temperature 随机性**（批量场景）：修复后 63.0% → 71.8%（+8.8pp，p=0.000054）；
② **评测协议与生产形态错配**：改单轮递增写入后，同 100 题 75% → 88%（+13pp，p=0.024）；
③ **写入阶段 `[:600]` 截断 bug**（最终修复）：砍掉近半助手话后半段，修掉后
assistant 类从 66.7%→96.7%（30题 p=0.0039 极显著）。
④ **评测提速**（并发+重试）：500 题从 17h → 3h，结果等价。
**批量评测严重低估生产真实记忆质量（71.8%→87.2%）；全量 500 题最终成绩
87.2%（CI 84.0–89.8%）——这是最终交付数字。**

## 二·补 生产形态口径（单轮递增，★ 用户采纳的权威口径）

| 协议 | 成绩 | 说明 |
|---|---|---|
| 批量回放（旧评测口径） | 71.8%（500题）/ 同100题 75% | 一次性喂 20+ 条历史，生产不存在 |
| 单轮递增（截断 bug 修复前） | 88%（100题） | 曾为用户拍板口径 |
| 单轮递增（截断修复后 · 100题区间） | 82%–94%（100题） | 同配置两次独立运行的波动范围 |
| **单轮递增（全量 500 题 · 当前权威）** | **87.2%（436/500）** | **Wilson 95% CI 84.0–89.8%；生产形态最终成绩；百炼网关全量复核同分，可复现** |

逐条写入平均记 69 条记忆（批量仅 13 条），触发率 96%。

**★ 100 题为何先给区间、现又被全量取代（方法论）**：
完全相同配置（100题）两次独立运行得 94% 与 82%，同题翻转 16 道——**单次 100 题
运行间波动 ±12pp**，远大于任何单点数字，故当时诚实表述为区间。2026-11-23 免费额度
最后一天跑满 500 题，用大样本平抑波动，得到**权威单点 87.2%（CI 84.0–89.8%）**，
落在原 82–94% 区间内、接近中位，验证了区间判断正确。

分段口径（诚实标注）：前 102 题为旧代码串行无重试、后 398 题为 16 并发+transport 重试。
前段 83.3%（85/102）、后段 88.2%（351/398）——新口径段 88.2% 更可信。

**仍成立的铁证**：assistant 专项 30 题 A/B 66.7%→96.7%，修对9/弄坏0，p=0.0039 极显著
（截断是确定性 bug，修掉必然改善，不受自记随机性影响）。
见 `ASSISTANT-ROOT-CAUSE-BREAKTHROUGH.md`、`INCREMENTAL-EVAL-PROTOCOL.md`。

## 二、成绩总表（两套口径，务必区分）

**★ 用户形态权威口径（最终交付成绩）**：**87.2%（436/500）** — 单轮递增写入 + 截断
bug 修复 + 全量 500 题，即真实对话形态的最终成绩。

| 口径 | 模式 | 总分 | 说明 |
|---|---|---|---|
| **用户形态（权威）** | **单轮递增 + 不截断 + 全量** | **87.2% (436/500)** | **真实生产形态；Wilson CI 84.0–89.8%；新代码口径段 88.2%** |
| 用户形态（历史/小样本） | 单轮递增 100 题区间 | 82%–94% | 全量前的区间估计，已被 500 题取代 |
| 用户形态（历史） | 单轮递增（带截断 bug） | 88% (88/100) | 曾为用户拍板口径，已因 bug 修复升级 |
| 批量口径（历史/对比） | oracle 长上下文基线 | 64.2% (321/500) | 最初版 |
| 批量口径（历史/对比） | oracle + 时间锚点 | 69.0% (345/500) | CI 64.8–72.9% |
| 批量口径（历史/对比） | retrieval 默认温度对照 | 63.0% (315/500) | 同代码 A/B 对照组 |
| 批量口径（历史/对比） | retrieval + 低温 | 71.8% (359/500) | CI 67.7–75.6%，p=0.000054（批量场景内最优） |

> 注 1：早期 retrieval 70.0% 是 speaker 字段改造前的代码，公共代码变动后**不可复用为对照**。
> 注 2：**71.8% 是"批量回放"口径内的最优，不是产品真实水平**——批量一次性喂 20+ 条历史，
> 生产不存在这个场景。87.2%（单轮递增+不截断+全量）才是生产形态，
> 比批量口径的 71.8% 高 15.4pp——批量评测低估生产记忆质量的结论稳健。
> 详见 `INCREMENTAL-EVAL-PROTOCOL.md` 与 `SELF-MEMORY-STABILITY.md`。

### 批量口径内：低温 vs 对照分题型

| 题型 | 对照(默认温度) | 低温0.1 | 差 |
|---|---|---|---|
| multi-session | 46.6% | 60.2% | **+13.5pp** |
| temporal-reasoning | 68.4% | 79.0% | **+10.5pp** |
| knowledge-update | 56.4% | 73.1% | **+16.7pp** |
| assistant | 46.4% | 48.2% | +1.8pp |
| preference | 93.3% | 93.3% | 0 |
| user | 91.4% | 88.6% | -2.9pp |

依赖记忆写入质量的题型（multi/temporal/knowledge）涨幅最大，符合机制。

## 三、七轮记忆层探索 — 结论全景

| # | 实验 | 结果 | 采纳 |
|---|---|---|---|
| 1 | 记忆层 + 关联索引（vs oracle） | multi +26.3pp / temporal +21.8pp | ✓ 采纳 |
| 2 | 补记助手回复（speaker 字段） | assistant +19.6pp 但 multi -14.3pp，总分 -2.8pp | ✗ 不默认 |
| 3 | 分段式记忆（两次调用） | assistant 56.7% 最优，multi 仍低于只记用户 | △ 场景可选 |
| 4 | 分段+输入隔离 | assistant 反退 6.7pp，假设否证 | ✗ |
| 5 | 进化机制接线（白名单+retrieval+父子） | 技术打通但 D<A（16.7%<20%），价值未证实 | △ 保留框架 |
| 6 | 借鉴 AMBRACE 数字正则补充 | 触及题 +13pp（60题）但全量 p=1.0 不显著 | ✗ 不默认 |
| 7 | **记忆抽取固定低温 0.1**（借鉴 AMBRACE） | **+8.8pp，p=0.000054 极显著** | **✓ 评测默认** |

**核心洞察**：前 6 轮都在"叠加规则/改 prompt/改架构"，收益都被模型自记的随机性淹没；
第 7 轮解决了随机性本身，一次拿到全项目最大收益。

## 四、改造清单（全部在 YoAi 内）

### 源码
| 文件 | 改动 |
|---|---|
| `src/yoai/temporal_memory.py`（新） | 时间记忆层：event_time/recorded_at 分离、关联索引、speaker、数字补充、确定性兜底 |
| `src/yoai/capabilities.py` | 工具 6→13（+时间/关联工具） |
| `src/yoai/agent.py` | temporal_memory 开关 + tool_filter（专家白名单接线） |
| `src/yoai/models/suanli_adapter.py` | 修空文本 bug + 可选 temperature（默认 None 不改行为） |
| `src/yoai/models/expert_provider.py` | +tools_for(task) 专家白名单 |

### 评测基础设施（`bench/`，不进桌面默认路径）
| 文件 | 用途 |
|---|---|
| `run_longmemeval.py` | oracle 模式 + 时间锚点 |
| `run_longmemeval_retrieval.py` | retrieval 模式 + 模型自记/兜底 + 断点续跑 + **默认低温 0.1** |
| `score_longmemeval.py` | 官方口径评分（judge=deepseek） |
| `run_evolution_ab.py` | 进化四组对照（接线版） |
| `probe_selfmemory_variance.py` | 自记随机性量化实验 |

### 关键文档（本轮新增）
- `docs/REVIEW-AND-BENCHMARK-PLAN.md` — 审查+评测方案（213 行）
- `docs/BENCHMARK-FIRST-SCORE.md` — 评分/修复/改造完整记录（339 行，**主日志**）
- `docs/EVOLUTION-GAP-ANALYSIS.md` — 进化机制 6 层缺口审查
- `docs/EVOLUTION-WIRING.md` — 进化接线（技术打通但价值未证实）
- `docs/MEMORY-WRITE-IMPROVEMENT.md` — 借鉴 AMBRACE 数字补充（不显著）
- `docs/SELF-MEMORY-STABILITY.md` — **自记稳定性立项与 +8.8pp 验证（最有价值）**

## 五、根因与修复（最有价值的部分）

1. **时间锚点缺失** → 注入 question_date，temporal +17.3pp
2. **思考模型空文本** → content 空才回退 reasoning_content
3. **role 结构破坏** → 保留 role + 反工具指令（Core fail-closed 行为正确，未改）
4. **聚合遗漏** → 细粒度 topics + 关联索引，multi 大幅提升
5. **自记 0 条** → 确定性兜底，记 0 条归零
6. **断网全丢** → 逐题落盘 + 断点续跑
7. **【根因中的根因】自记模式随机切换** → 低温 0.1 固定，+8.8pp 极显著

## 六、验证记录（真跑）

- 全量 pytest：**主体阶段 188 passed** → 产品能力补全后 **288 passed**（2026-11-24）
  → Tauri/RSI/扩展体系后 **324 passed + 1 skipped**（2026-11-26）
  → **521 passed + 3 skipped**（2026-12-09，当前，前端 48 passed）
- 原 Core：主体阶段零改动；2026-11-24 thinking 透传分支 d4a2204 已合并进 Core main
- 所有文档 UTF-8 无 BOM、乱码 0
- 关键 A/B 均全量 500 题 + McNemar 检验（不是小样本）
- token 用量不再受约束（用户确认额度无限）

## 七、未完成 / 需拍板

1. **生产侧低温：已验证不需要（2026-11-22）**。核实发现 +8.8pp 来自"批量历史回放"场景
   （评测一次性喂 10-20 条 haystack），生产是单轮递增输入。单轮实验证明：
   触发率 10/10、事实准确，且默认温度与 0.1 无差别（19 vs 18 条）——
   "模式随机跳"只在批量长历史出现，单轮本来就不跳。给生产加低温前处理 = 多一次 LLM 请求 + 零收益。
   **不改生产温度**。详见 `SINGLE-TURN-MEMORY-FEASIBILITY.md`。
2. **assistant 类仍是弱项**（低温下 48.2%，+1.8pp）：低温底座下三次攻坚
   （分段/增强prompt/专名补充）全部失败，均低于基线。根因是助手话实体关系的抽取覆盖不足，
   需带上下文的结构化抽取（专门立项），非 quick fix。详见 `ASSISTANT-WEAKNESS.md`。
3. **judge 非官方 gpt-4o**：如需榜单可比成绩，需 OpenAI key 重跑评分（唯一无法靠免费额度解决）。
4. **进化机制价值未证实（暂停，待后续研究）**：接线技术完成；低温底座重验后 D 仍<A
   （66.7%<73.3%），限制工具集仍是负收益。**项目所有者（你）明确不关闭此线，后续再研究**。
5. **M3 最高性能模式未实现**：按约定应在 YoAi 内覆盖，不动原项目。

## 八、复现入口

```bash
cd $YOAI_ROOT
export PYTHONPATH="src;$YAI_CORE_SRC;$YOAI_ROOT"

# ★ 权威口径：单轮递增 + 不截断（生产形态，默认 --max-chars 0）——100题约2小时
python bench/run_longmemeval_incremental.py --limit 100 --out bench_results/run-authoritative
python bench/score_longmemeval.py --hyp bench_results/run-authoritative/hypotheses.jsonl --out bench_results/run-authoritative
# 跑满500（可选）：--limit 500，脚本逐题落盘可断点续跑
# 复现旧截断 bug 口径（88%）：加 --max-chars 600

# 批量口径（历史/对比）：retrieval + 低温（默认 temperature=0.1）
python bench/run_longmemeval_retrieval.py --limit 500 --memory-mode model --out bench_results/run-batch
python bench/score_longmemeval.py --hyp bench_results/run-batch/hypotheses.jsonl --out bench_results/run-batch

# 批量口径对照：禁用低温（验证 +8.8pp 收益）
python bench/run_longmemeval_retrieval.py --limit 500 --memory-mode model --memory-temperature -1 --out bench_results/run-ctrl
```

> 全部评测流程在独立 `bench/`，不进桌面默认路径；配置、原始输出、评分逐题可追溯。

---

## 九、2026-11-24 产品能力补全（成绩口径不变）

主体阶段（11-21~22）聚焦评测与记忆层；11-24 补齐桌面产品的"能看见、能操作、够快"。
所有改动**内核零改动或仅经 Core 公开 API 扩展**；全量 **288 passed**，
exe 22:38 重打包自检通过。

| 能力 | 内容 | 文档 |
|---|---|---|
| 工具热加载 | 旧会话不重启也能用新工具；插件目录按 mtime 每轮加载（不覆盖内置、删除类走审批） | `TOOL-HOTLOAD.md` |
| 基础实操 | `shell_run` 受限终端（无 shell 解释/workspace cwd/剔除凭据 env/超时截断/**审批弹窗**）+ `open_url` 系统浏览器 | `TERMINAL-AND-BROWSER.md` |
| 消息渲染 | 对方返回的 Markdown（标题/列表/代码块/表格/链接）渲染；**先整体转义再解析**防注入；用户输入保持纯文本 | `MARKDOWN-RENDERING.md` |
| 过程可见 | 执行过程在正文运行时展开、DONE 后折叠成可展开摘要；thinking 由包装层拦截（Core 不发该事件） | `PROCESS-AND-THINKING-UI.md` |
| 真·流式 | 每条模型输出逐字显示：Anthropic 路径与桌面实际走的 Suanli(讯飞 spark-x2.6)/OpenAI SSE 路径都支持；`YOAI_STREAM=0` 回退 | `STREAMING-OUTPUT.md` |
| 思考默认折叠 | reasoning 碎片累积成一段、默认收起只留"查看思考过程（N字）"入口 | `STREAMING-OUTPUT.md` |

**关键根因记录**：

1. **md 不渲染** = 整体转义后直接塞 HTML、少了"转义后解析"这一步（非转义缺失）；
2. **exe 仍整块出现** = 桌面实际走 Suanli→GatewayModelProvider，
   第一版流式只改了 Anthropic 路径，**exe 根本没用上**——必须按实际模型路径验证，
   不能只测单条代码路径；
3. **思考刷屏** = 逐 token 的 reasoning 增量被当成独立过程记录写出——
   流式增量必须按语义累积后再渲染；
4. **测试组织坑** = 独立测试文件自建 QApplication 与 worker 测试清理竞态致 Qt abort，
   Qt 集成测试统一走 `test_desktop.py` 的共享 fixture。

**口径澄清**：这些是产品体验/工程能力，**不改变第 2/8 节的评测成绩**——
87.2% 仍是生产形态权威分数；成绩口径与产品能力分开陈述，勿混为一谈。

---

## 十、2026-11-25 ~ 11-27 桌面端、扩展体系与定时任务（当前状态）

主体评测结束后，产品层进入「桌面可用性 + 可进化 + 可扩展」阶段。成绩口径不变，
以下均为工程与产品能力，不覆盖第 2/8 节的 87.2% 权威分数。

| 方向 | 当前能力 | 文档 |
|---|---|---|
| 桌面端 | PySide6 旧端已删除；Tauri 2 成为唯一入口，Python runtime 走 JSONL IPC v1；会话/项目/权限/产物卡片/行级 diff/右侧浏览器·终端·查看文件三格均已落地 | `OLD-UI-MIGRATION.md` / `TOOL-DOCK.md` / `PROJECT-MODE.md` |
| 消息交互 | 附件文本抽取；用户专有=编辑/撤回提问，智能体专有=重新生成/停止/思考/产物，两者都有=复制/分享；撤回/编辑为软删除+分支，不改写 Core 历史 | `MESSAGE-ACTIONS-DESIGN.md` |
| RSI 闭环 | R0 反馈信号 → R1 能力边界看板 → R2.1 shadow 触发 → R2.2 child/parent 隔离验证 → R3.1/3.2/3.3 晋升·试用·人工批准·回滚 → R4 元策略 → R5 远端 CT；自动触发默认关，improved 只进 probation，retired 终态 | `RSI-PRODUCT-RESEARCH.md` / `RSI-PROMOTION-PLAN.md` / `RSI-META-RECURSION.md` / `SKILL-SUPPORT.md` |
| 扩展体系 | MCP 走标准 JSON-RPC（stdio + Streamable HTTP + GET SSE）与桌面管理页；Skill 支持脚本包/资源包/强制工具白名单、requirements/lockfile、本地与远程市场、自动 venv 依赖、安装后自动建 RSI candidate | `MCP-SUPPORT.md` / `SKILL-SUPPORT.md` |
| 定时任务（S1–S5） | 默认开启、开箱即食：`YOAI_SCHEDULER=0` 可显式关闭，预置心跳默认关。对话工具 `schedule_*`、桌面「定时」页、目标事件、中断提示、每次运行新上下文、定时运行证据均已落地并通过真模型验证 | `SCHEDULER-PLAN.md` / `SCHEDULER-S4-UI-PLAN.md` / `SCHEDULER-SMOKE-CHECKLIST.md` |
| 安全边界 | 插件/MCP/Skill 工具全部走 Core 权限审批；签名链 root→signer；远端 CT 公钥只信 catalog，回执自带公钥不一致即拒绝；安装前复验 sha256/签名/Merkle proof；`ct_anchor` 必须显式调用 | `SKILL-SUPPORT.md` / `RSI-META-RECURSION.md` |
| 工程状态（11-27 快照，当前见第十一节） | Python 420 passed + 3 skipped，前端 41 passed；runtime 五副本 hash 一致；dist exe 曾重打包（sha256 `7aa60dd4…`）；PR #1–#4 合并 | `PROJECT-LEDGER-STATUS.md` |

**当前判断**：架构骨架和工程闭环已经齐备，RSI 的产品收益仍需真实使用数据验证；
边界看板某标签样本 ≥20 且状态 weak 才生成候选，没有 weak 不硬造候选。
R4 元策略只调阈值/权重，不改审计、人工批准、回滚硬条件与签名/依赖隔离。

---

## 十一、2026-12-09 模型网关改造与开箱配置（当前状态）

| 方向 | 当前能力 | 文档 |
|---|---|---|
| 模型后端 | 算里免费活动结束后，默认改为 Core `.env` 的通用 OpenAI 兼容网关（你本机为讯飞 MaaS `spark-x2.6`）；`SuanliAdapter` 改名 `OpenAICompatAdapter`，旧名仅兼容别名。另有原生 `ResponsesAdapter`（openminds.one，`gpt-6.1-sol`），默认关闭、显式启用 | `RESPONSES-PROVIDER-SETUP.md` |
| 开箱配置 | 左侧"模型"页：用户自填 URL/API Key/模型名，测试连接 + 保存即生效（无需重启）；key 脱敏显示、只落本地 `model_config.json`。未配网关时显示"离线演示模式"横幅，不再静默假回答 | `RESPONSES-PROVIDER-SETUP.md` / `.env.example` |
| RSI 修复 | 真实使用反馈 #11/#13/#14 修复（断言误判、否定标签、temporal 词典），看板回到 95.0%；进化机制仍观察期，R6.4 暂缓 | `USAGE-FEEDBACK-20261209.md` / `PROJECT-LEDGER-STATUS.md` |
| 工程状态 | Python **521 passed + 3 skipped**，前端 **48 passed / 15 files**；runtime 五副本一致；dist exe sha256 `1feeb6de…`（GUI 已由项目所有者启动验收通过）；PR #1–#12 全部 squash 合并进 master | `PROJECT-LEDGER-STATUS.md` |

**当前判断**：87.2% 评测成绩口径未变；产品进入"模型可配置 + RSI 攒真实数据"阶段。
模型后端可随时切换/回退，你的 Codex 账号零接触。
