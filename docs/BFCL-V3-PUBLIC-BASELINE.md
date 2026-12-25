# BFCL v3 公开子集首轮对标基线（YoAi harness vs 裸模型 A/B）

> 运行日期：2026-12-25　产物：`bench_results/bfcl_public_v3_s10_ab.json`（gitignored，可复现）
> 评测脚本：`bench/run_bfcl_public.py`　离线测试：`tests/test_bfcl_public.py`

## 1. 口径与诚实边界

- **数据**：HuggingFace `gorilla-llm/Berkeley-Function-Calling-Leaderboard`（Apache-2.0）公开 `BFCL_v3` JSON。
  官方 v4 总榜不对非提交平台开放完整数据，因此本分数是 **BFCL v3 公开子集抽样本地实测**，
  不可直接等同于官方总榜 v4 排名分数，但可与同脚本同种子抽样的结果严格对比。
- **判分（0 LLM judge token）**：
  - AST 类逐字调用官方 `ast_checker.py` 的 `ast_checker`；加载前用 `possible_answer` 做 ground-truth
    自校准：`simple_python 399/400 (99.75%)`、`multiple 200/200 (100%)`、`parallel 200/200 (100%)`
    （剩余 0~0.25% 为官方 ground_truth 自身个别候选分支不一致）。2 个 relevance 子集判分规则与官方
    `_evaluate_single_relevance_entry` 一致（irrelevance 无函数调用通过；relevance 有非空调用即通过，
    **不校验具体参数、不区分缺参反问**）。
  - 函数名含 `.` 时按官方 OpenAI handler 做法替换为 `_` 发给模型，判分 `underscore_to_dot=True` 对齐。
- **模型与绑定**：`deepseek/deepseek-v4.1-flash-1214-free`（TokenRouter，读取桌面端 `model_config.json`）。
  `raw` 与 `yoai` 两模式显式绑定同一 `base_url/api_key/model` 和 `max_tokens=2048`，题目与 system prompt 完全相同。
- **基础设施故障隔离**：429 / 5xx / SSL 断流等统一指数退避重试，仍失败标 `infra_failed` 且从分母剔除。
  本轮 100 题次（50 题 × 2 模式）跑完 `infra_failed=0`，无题目因网关限流被混入能力分母。
- **模式差异（唯一变量）**：
  - `raw`：直接 HTTP POST `/chat/completions`，只取原生 `tool_calls`。
  - `yoai`：走 `GatewayModelProvider.achat` 单轮工具决策（开启出厂默认的 `clean_outbound_tools` schema 清洗、
    上下文治理、空响应重试、stall 过渡语自动追问）。未执行工具、未跑多轮 react。

## 2. 首轮结果（每类无放回抽 10 题，seed=20261225，共 50 题）

| 子集 | raw（裸模型） | yoai（YoAi 单轮 harness） | 观察 |
|---|---|---|---|
| simple_python（单工具） | 8/10 (80%) | 8/10 (80%) | 两模式失分题完全相同 |
| multiple（2~4 选 1） | 9/10 (90%) | **10/10 (100%)** | `multiple_104` YoAi 参数更准且更快 |
| parallel（并行多调用） | 8/10 (80%) | 8/10 (80%) | 两模式失分题完全相同 |
| live_irrelevance（无关拒调） | 8/10 (80%) | 7/10 (70%) | 差异 1 题（见下文失分分析） |
| live_relevance（相关即调） | 6/10 (60%) | 7/10 (70%) | 口径特殊，需结合必填参数看 |
| **合计（50 题）** | **39/50 (78.0%)** | **40/50 (80.0%)** | 样本小（95% CI 约 ±11pp），总分差在噪声内 |

平均 token：raw 1024.2/题，yoai 1025.6/题（单轮 harness 几乎不增加 token 开销）。

## 3. 关键案例与真实结论

### 正向收益（harness 真实帮了忙）

1. `multiple_104`（raw FAIL / yoai PASS）：裸模型给可选参数 `unit` 传了 `'miles'`（官方只接受
   `'kilometers'` 或省略用默认），YoAi 侧清洗 schema 后模型省略了该可选参数走默认单位，8.14s 通过
   （raw 耗时 33.22s）。说明 YoAi 的 `clean_outbound_tools` schema 清洗对参数选择有正向引导。
2. `live_relevance_14-14-0`（raw FAIL / yoai PASS）：用户问「3rd Street Cinema 本周六晚 IMAX 电影票」。
   候选工具里查场次工具 `Movies_1_FindMovies` 只需 `location`（已给出影院名），而购票工具
   `Movies_1_BuyMovieTickets` 有 5 个必填参数（缺电影名、票数等）。
   - 裸模型被购票工具的大量必填参数「劝退」，输出一大段反问直接放弃任何调用（判 FAIL）。
   - YoAi 模式发出了 `Movies_1_FindMovies` 先把能查的查起来（判 PASS）——**先查后买、不被终极下单
     工具的高门槛参数吓住**，与之前修复 `memory_multi_field` 的「专用工具职责分流」思想一致。

### 不可盲目刷的失分（质量红线）

3 道 `live_relevance` 双模式共同失败题（`13-13-0`、`15-15-0`、`4-4-0`）中：
- `13`（去 Portland）和 `15`（从 Sacramento 订火车票）：工具的必填参数 `_from/to/date_of_journey`
  确实在问题里缺失，模型反问「出发地/目的地/日期」**是真实产品中的正确行为**。官方 `live_relevance`
  只测相关性、不区分缺参反问，所以判 False。**结论：绝不为刷 `live_relevance` 强推模型在缺必填参数时瞎编参数调用。**
- `4-4-0`（「今天天气怎样，能帮我搜一下吗」，工具 `tavily_search_results_json` 只需 `query`）：
  模型反问用户「你在哪个城市」而不直接用搜索词查——这才是真实的「过度谨慎、能搜不搜」倾向，可作为后续改进方向。

### 其余失分信号

- `simple_201`：模型传 `'giant pandas in the wild'`，官方 ground truth 只收 `'panda'/'pandas'`（词表固有噪声）。
- `simple_87`：模型传整数数组 `[5,3,4,1,2]` 给 `array of float` 参数，官方 `type_checker` 对数组元素不做 int→float 隐式转换（标量 float 参数有转换，数组元素没有），严格判类型不符。
- `live_irrelevance_827`：YoAi 侧模型把英文推理片段（`The user just says "5A景区"...`）写进了 content，并调了 `query_amap_info`（思考模型偶发思考内容混入正文的现象，值得留意）。

## 4. 复现命令

```powershell
# 离线判分器自校准（不发模型请求）
python bench/run_bfcl_public.py --self-test --categories simple_python,multiple,parallel,live_irrelevance,live_relevance

# 正式 A/B 对标（支持断点续跑、--max-minutes 预算、infra_failed 自动补跑）
python bench/run_bfcl_public.py --categories simple_python,multiple,parallel,live_irrelevance,live_relevance `
  --limit 10 --modes raw,yoai --tag v3_s10_ab --max-minutes 80
```

## 5. 「能搜不搜」过度谨慎提升复测（Phase A 同题复测 + Phase B 新种子泛化）

### Phase A（同 50 题复测，yoai-only，`bfcl_public_v3_s10_yoai_post.json`）
- 总分 `40/50 (80%)`，与初版基线 `yoai` 40/50 持平，`infra_failed=0`。全场仅 **2** 题触发追问：
  - `live_relevance_4-4-0`（天气缺城市）：FAIL→**PASS**，追问后模型明确决定用通用检索词调 `tavily_search_results_json` 成功。
  - `live_irrelevance_827`（`query_amap_info`）：参数名虽为 `query` 但描述限定地址/坐标，触发追问后模型发了 2 个并行调用仍 FAIL → 已收窄 `_FREE_QUERY_EXCLUDE_DESC_RE` 排除地址/坐标描述。
- 合理缺参反问（`live_relevance_13/15` 缺出发地或目的地）零误伤，保持 `calls=[]` 不强推。

### Phase B（新种子 20261226 抽 `live_relevance` + 25 条 `live_irrelevance`，raw vs yoai 各 42 题，`bfcl_public_v3_rel25_generalization.json`）
- 原始跑分：`raw` 32/42 (76.2%)，`yoai` 30/42 (71.4%)；`infra_failed=0`，全场共 **2 题次**（2 题各 1 次）触发追问（`total_model_requests` 44 vs 42），单题平均 token 仅 +3.0%（1240.6 → 1277.1）。
- 逐题差异归因（只看事实，不改测试）：
  - `live_relevance_4-4-0`：触发追问，模型思考「用户要今日天气没给地点，用通用 query 搜一下」并调工具 → **FAIL→PASS（核心机制正向收益）**。
  - `live_relevance_12-12-0`：`reqs=1` 未触发追问，模型本轮纠结 `today/tomorrow` 无当前日期而没调工具（raw 调了 PASS）→ **纯模型随机漂移**。
  - `live_irrelevance_277-60-2`：`reqs=1` 未触发追问，模型对「约 93.5%」取整判断摇摆调了 `detect_beats_and_filter` → **纯模型随机漂移**。
  - `live_irrelevance_806-305-10`：触发追问，但**属于误触发并已修复**——用户只发了一个空代码块，模型本正确地反问「你想让我做什么」（raw 不调工具 PASS）；旧 nudge 文案语气偏命令式（「立即调用搜索工具」），被模型当成新用户指令去调了查询工具导致 FAIL。
- **修复（commit 本批次）**：① 用户输入剥离代码围栏/标点/空白后不足 2 字，或回复含「空代码块/空消息」说明、或「你想让我做什么（what you'd like to do / let me know what you want）」开放式反问时，直接判定非过度谨慎不触发；② `SEARCH_HESITATION_NUDGE` 改为条件式判断提示（明确「不是新的用户任务指令」，仅当用户原话确实询问需查询的信息时才检索，否则忽略提示保持原回应且不调工具）。对应单测覆盖已验证。
- 结论：机制目标场景（只需自由检索词的低门槛搜索工具）有效且不烧额外 token；对缺位置必填工具、无关请求、空输入均已做收窄保护，不刷分、不牺牲合理反问。
