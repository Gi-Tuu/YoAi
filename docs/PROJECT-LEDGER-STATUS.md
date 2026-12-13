# 项目台账一 · 状态（当前是什么）

> 2026-11-23 建立。只记录当前事实，不写计划（待办见 `PROJECT-LEDGER-PLAN.md`）。

## 当前快照（2026-12-09 15:00）

- **成绩**：权威仍为单轮递增+不截断+全量 500 题 **87.2%（436/500）**，CI 84.0–89.8%（11-23 产物，未重跑）。**2026-12-10 发现口径漂移**：12-09 新增的记忆写入门控会拦掉评测写入（prompt 含「不要记寒暄」被判整轮否定 +「记下来（类型枚举）」被当 scope 限制），导致 `events_recorded=0` 静默失真；已修门控误伤（`5d5b37e`）+ 评测 prompt 适配（`8efd849`），**串行 1 题验证写入恢复（11 条事件）**，但 500 题复现尚未完成——当前默认模型已从 deepseek 换成讯飞 `spark-x2.6`，工具调用行为不同，分数不可直接等同权威值。
- **桌面**：Tauri 2 是唯一入口，Python runtime 走 IPC v1；消息动作/附件/项目模式/右侧三格工具面板已落地。全量 **521 passed + 3 skipped**，前端 **48 passed**，exe 已重打包（sha256 `1feeb6de…`）。**模型配置页**（PR #12）：左侧"模型"导航，用户自填 URL/API Key/模型名，支持测试连接 + 保存即生效（无需重启），key 脱敏显示、只落本地 `model_config.json`（gitignore）；未配网关时显示"离线演示模式"横幅。你已启动 exe 目视验收通过（按钮配色修复后）。含 R6.1 节点能力画像、对话区渐隐、统一验收口径与证据基线。
- **长期记忆门控（12-09）**：临时安排留在本轮，阻止模型通过事实、事件或规则兜底误写长期记忆。明确授权限于对应内容，原样或改述的临时待办均有离线回归；被拦写入不记成功，保留同轮其他工具真实结果。主仓库真实 Core 全量 **543 passed + 9 skipped**；Windows exe 已重新构建，SHA-256 `187cdb7c…`，本地 runtime 握手通过。
- **RSI**：R0 反馈信号 → R1 边界看板 → R2.1 shadow 触发 → R2.2 child/parent 隔离验证 → R3.1/3.2/3.3 晋升·试用·回滚 → R4 元策略 → **R5 远端 CT 回执** 全链落地；12-08 修复「看板恒 0/78、RSI 盲」：统一验收口径（`not_verifiable` 不进分母）、网关错误补录、按工具补能力标签、代码版本与按标签证据基线（参照 Sentry release）、**R6.1 节点能力画像（只读，不改路由）**；improved 只进 probation，probation→active 必须人工批准，retired 为终态。真实数据回填后看板 67 样本 / 94.7%（修复前 9.4%），memory 33 成功 / 94.3%，files 18 条修复前样本被基线排除、样本不足不触发进化；**真实数据收益仍在观察期**。
- **扩展体系**：MCP 支持 stdio/Streamable HTTP/GET SSE 与管理页；Skill 支持脚本包/资源包/强制白名单/requirements+lockfile/本地与远程市场/自动 venv 依赖/RSI candidate/签名链/远端 CT。所有扩展工具走 Core 权限审批。
- **安全边界**：自动触发默认关；R4 元策略只改阈值权重不改安全边界；远端 CT 公钥只信 catalog；`ct_anchor` 显式调用，不自动提交公网；签名/依赖安装隔离，失败拒绝安装。
- **供应链边界**：公网 CT 服务 / gossip 审计 21:20 拍板暂时不做；保持只校验外部 CT 回执与显式锚定，不自建服务、不自动提交。
- **定时任务**：S1/S1.1/S2（PR #1 `67542be`）、S3/S4（PR #2 `9ce38bc`）、S5（PR #3 `296bdec`）均已 squash 合并进 `master`；S5 含共享记忆覆盖修复、目标事件、中断提示、每次运行新上下文、定时运行证据。`schedule_create` 真模型弹窗并落盘任务、`schedule_list` 免弹窗正确列出；新上下文真模型对照通过（`FRESH=1` 看不到上一轮，`FRESH=0` 看得到）。默认开启、开箱即食；`YOAI_SCHEDULER=0` 可显式关闭，预置任务默认全关不会自动跑。
- **GUI 验证**：R5 技能页 20:37 目视确认通过——CT 状态、包 sha256/回执指纹、校验/锚定按钮与本地透明日志展示正常；S4 定时页 21:10 你确认目视通过——开启态按钮可用、预置任务/运行记录正常、页头按钮不再与窗口控件重叠；12-08 R6.1 看板目视通过——「无法判定」卡 29、样本列「可判定 N」、底部「节点能力画像」（通用根 2be19f58dc · 生效 · 85 条证据）齐全，对话区 24px 渐隐 CSS 核对通过。
- **RSI 进化 R6**：R6.1 节点能力画像（只读）随 PR #6 进 master；R6.3 基因维度 + 差异化判据 + 规则表变异（PR #7 `c2c0da4`）、R6.2 Thompson 采样路由（默认关，`YOAI_ROUTER=ts` 才开）+ 同格替换/旧精英 retired（PR #8 `1b57ffb`）均已合并。**旧档案能加载是前提**，已用真实档案验证；默认关时路由逐字与旧版一致（真实档案 7 任务对照 `base == off`）。工具只偏好不删除；同格替换后新节点仍只进 probation，人工批准硬条件不变。
- **数据积累（12-09）**：助手自己用 YoAi 发了 6 条工单式只读小任务（memory/temporal/research/files/coding/chat），经 `task.start` 主对话链落 **6 条真实 evolution 证据**（85→91）；工具 `tools/collect_rsi_data.py` 默认预览。真实使用发现 15 条问题，记在 `docs/USAGE-FEEDBACK-20261209.md`；#11/#13/#14 已由 PR #9（`7a8b10a`）修复（断言误判、否定式标签、temporal 词典），历史证据两份备份后重算，看板总览 92.7%→**95.0%**、memory 91.7%→**94.3%**（回到 12-08 基线）、temporal 0→3 条样本。#4–#7 协议问题只记录未改代码。
- **真人式对话采样（12-09 晚）**：新增 `tools/chat_sim.py`（常驻一个 runtime 进程、同一会话内连续多轮、口语化追问/纠正/闲聊，走 `task.start` 主对话链落证据）+ `tools/chat_sim_cleanup.py`（按时间戳清理模拟副作用：定时任务/记忆事实/目标/工作区文件）。**10 个会话 39 轮全部成功**，证据 **116→151（+35）**，各标签可判定样本普涨：files 21→29、research 1→6、temporal 5→7、planning 1→3、coding 1→2、memory 41→44、writing 3→4；看板总览 89→133 条。**记忆门控行为真机验证通过**：否定（"先别记下来"）与临时安排（"这周六去超市"）被拒且不落盘，明确长期要求（"以后都要记着"）正常写入；模型被门控挡住后会**换路径**（改写成工作区文件 / 建定时任务）而不是硬写。副作用已按时间戳清理，用户原有 3 条事实与预置 heartbeat 任务未受影响（备份 `context.json.bak-chatsim` / `goals.json.bak-chatsim` / `jobs.json.bak-chatsim`）。发现两个待修缺陷：①**门控拦下的记忆调用丢标签**——Core 的 gate 在 TOOL_CALL 之前拒绝，采集器拿不到工具名，该轮落 `(untagged)` 而非 `memory`（已复现 1 例）；②**"把目标状态改成进行中"无对应工具**，模型只能如实说做不到（能力缺口，非 bug）。
- **门控丢标签已修（12-09 晚，YoAi 侧，内核零改动）**：根因是 Core 只在 gate 通过**之后**才发 TOOL_CALL（`yai_core/policy/authorize.py:250`），被门控拒绝的调用只有收据（not_started）没有 TOOL_CALL，采集器拿不到工具名。修法：门控自己知道拦了哪些工具（`MemoryWriteGate.blocked_tools()`），宿主把它传给采集器——①`evidence/tags.py` 新增来源 `gate`（`enrich_tags` 增 `blocked_tools` 参数）；②`ExecutionEvidence` 新增 `blocked_tools` 字段并落盘（重算标签时能补回来）；③`collector.finish()` 透传；④runtime 新增 `_gate_blocked_tools()` 并在主链与 shadow 父节点两处传入，**5 份 runtime 副本已同步**；⑤`tools/rederive_evidence.py` 新增"规则 4"从验收原因回收历史证据的 `blocked_tools`（只认 remember_fact/remember_event——它们的 handler 前置拒绝路径只有门控，不会和权限拒绝混淆）。顺手补上 **`remember_event` 之前根本没映射任何标签**（与 remember_fact 受同一道门控管，漏了它被拒的事件写入仍会丢标签）。回归测试新增 7 项（`tests/test_memory_gate_tagging.py` 6 项 + `tests/test_e2e_journey.py` runtime 端到端 1 项），**已验证修复前会红**（`fingerprint_tags=()`）。全量 **550 passed / 9 skipped**。历史证据已回填（备份 `evidence.json.bak-rederive-20261209194358`）：1 条补回 `blocked_tools`、标签来源记 `gate`，memory 可判定 44→46（95.5%→93.5%），(untagged) 可判定 6→4（66.7%→75.0%）。
- **采样又抓到一个假失败并已修（12-09 晚）**：第二轮采样（6 会话 24 轮，证据 151→175）里出现 1 条 `verified_failure`——任务是"再写一段，讲讲为什么聊天记录需要脱敏"，**这是个写作任务不是记忆写入**。根因两条：①`_REMEMBER_WORDS` 含"记录"，而"聊天记录"里的"记录"只是普通名词 → 误判为有记忆意图；②取值正则 `[是为叫]` 把"**为什么**"里的"为"当成系词 → 抽出整句问句当待核对的值 → 个人事实里当然没有 → 硬判失败。修法（`verification/context_assertion.py`，YoAi 侧）：①疑问句直接判 `not_verifiable`（新增 `_QUESTION`，不进分母）；②系词正则加否定后顾 `(?<!么)`，"什么为/什么是"不再被当系词。回归测试 2 项（`tests/test_verification.py`），**已验证修复前会红**（复现出同一条 `verified_failure`），另加一项护栏确保"真要求记住却没落盘"仍然判失败。全量 **552 passed / 9 skipped**。`tools/rederive_evidence.py` 新增"规则 5"把历史假失败改回无法判定（备份 `evidence.json.bak-rederive-20261209200458`）：writing 可判定 5→4、成功率 60%→**75%**，全盘 109→108 可判定、成功率 84.4%→**85.2%**。
- **第二轮采样结果（12-09 晚）**：6 个针对弱标签的会话（文件目录深挖/时间线追问/检索核实续/代码阅读/目标与安排/写作与闲聊）**24/24 轮全通**，证据 **151→175**。**files 越过 20 样本门槛，状态从 insufficient 升为 watch**（可判定 21、成功率 85.7%）；research 9、temporal 9、planning 7、writing 4。看板总览 133→**157**。副作用（2 个重复目标）已按时间戳清理，用户原有 3 条事实与预置 heartbeat 未受影响。另发现**能力缺口两处**（非 bug，模型如实说明做不到）：①"把目标状态改成进行中"没有对应工具；②"把目标拆成步骤"没有"更新已有目标"的工具，模型只能**新建一个同名目标**造成重复（模型自己在下一轮列目标时指出了重复）。
- **目标工具补齐（12-09 晚）**：补上两处能力缺口——`set_goal_status`（改状态：pending/active/done/cancelled，**认中文说法**"进行中/完成/取消"和 in_progress 这类变体；模型说的是中文，判非法等于让它以为没这能力）与 `update_goal_steps`（更新**已有**目标的步骤，replace/append 两种模式，默认整份替换）。配套：`GoalManager.update_steps()` 刷新 `updated_at`——改了步骤说明目标有新进展，"停滞 N 天未更新"的计时随之重置（scheduler 的 goal_stale 触发看的就是它）；两个工具进智能档自动放行白名单（只改目标元数据，不是破坏性操作，删除类仍然弹窗）。**真机验收 5/5 轮通过**：建目标 → "把它拆成几个步骤"模型改为**更新原目标**（11 步）而不是另建一个 → 列目标确认**只有 1 个**（补齐前会留下同名重复）→ "状态改成进行中"生效 → 再问状态回读一致。回归测试 15 项（`tests/test_goal_update_tools.py`），含端到端脚本模型走工具链；全量 **567 passed / 9 skipped**。
- **启动健壮性补一个洞（12-09 晚）**：会话索引里 `current_id` 为空或指向已不存在的会话时，`agent_for()` 抛 KeyError → **runtime 直接 fatal 退出、应用打不开**（脏索引 / 删会话时没同步改索引）。`SessionManager._load_index()` 现在退回最近活跃的那条会话；回归测试 2 项，已验证修复前会红。
- **一个模型行为观察（12-09 晚，已修）**：验收时模型有一轮"把目标状态改成进行中"**只说了没做**（工具调用为空，直接回复"已更新 ✅"），下一轮自查时才发现状态没变、才真正调用工具。工具是可见可用的（同一路由、同一工具表），这是模型"只说不做"的行为问题，不是能力缺失。好在证据系统如实记下了：`tool_calls` 为空 → 无收据 → 该轮判 `not_verifiable`，看板不会把它算成成功。
- **「宣称完成但无工具收据」运行时护栏（12-09 晚）**：给上面那条观察补上真正的拦截。检测在 `verification/unverified_claim.py`：回复开头 120 字里有「已/已经 + 完成动词」且动词后不接率/数/量/版（排除"已更新率 30%"），同时用户这一轮的要求带"要动手做"的动词——三条都满足才判定为假宣称。**runtime 侧**（`yoai_runtime.py`）：一轮跑完若收据数为 0 且命中判定，就**追问一次**（"你上一条回复宣称已经完成了，但本轮没有任何工具调用记录……请真正调用工具完成它"），把 DONE 的收尾挪到两轮之后统一做，保证只发一条 final。收据数为 0 也保证了追问不会造成重复副作用（没调过工具 = 没有副作用可重复）。`YOAI_CLAIM_GUARD=0` 可关。
  **真机验收**：连续 4 轮"建目标"请求，修复前模型宣称 4 个目标但实际只建了 2 个；护栏上线后追问触发 1 次，**3 个目标全部真的建出来了**（模型回"这次真正调用了工具"）。回归测试 11 项（`tests/test_claim_guard.py`，含 runtime 端到端：追问一次、只发一条 final、有收据不追问、纯问答不追问、开关可关、不无限纠缠），全量 **580 passed / 9 skipped**。
  口径是照着**真实回复样本**调的（采样里模型说"好的，目标已创建 ✅""已帮你建好第二个目标 ✅""已把 X 拆成 6 个步骤"——"已"和动词之间常有客套话），不是凭空想正则。
- **模型后端（12-09 PR #10 `4f59ca4`）**：新增**原生** Responses API 适配器（自写 HTTP，不经 Codex CLI、不读 `~/.codex/`、不碰 Codex 账号）；`YOAI_MODEL_BACKEND=responses` 才启用，默认仍算里可回退。key/base_url/model 全走环境变量，不落盘。默认读超时 240s + 重试 2 次（仅 transport 与 524/502/503/504/408，401/403/402/429 不重试），结果带 `attempts` 可审计。实测 endpoint 可达、纯文本与工具调用均正确，WebSocket 服务端不支持（426）。**Codex 配置兼容层按你的要求整个 revert**，并有守护测试锁死"零读取 ~/.codex"。配置说明 `docs/RESPONSES-PROVIDER-SETUP.md`。
- **后端供应商（12-09 PR #11 `20fce32`）**：算里免费活动结束，实际后端换成 Core `.env` 的通用 OpenAI 兼容网关（当前**讯飞 MaaS** `maas-api.cn-huabei-1.xf-yun.com/v2` / `spark-x2.6`，10 亿词元 / 9 天）。`SuanliAdapter` 改名 **`OpenAICompatAdapter`**（去掉算里品牌），旧名与旧导入路径通过 `sys.modules` 别名兼容、零改动可用；主链路改用新名。顺带修 `YAI_CORE_SRC` 口径（兼容 Core 根目录与 Core/src 两种，本机是后者，之前读不到 `.env`）。真机回"收到"验证通过。PR #10 的 responses 适配器（默认关、环境变量、不碰 Codex）仍在。
- **只读权限档位（12-12）**：新增第四档 `readonly`（UI「只读访问」）——Core `deny_all` + 纯只读白名单，写/删/执行/定时变更/`open_url` 直接拒绝（不弹窗、不可批准绕过），只读调研从「靠任务文本约束模型」升级为系统级保证（回应 `USAGE-FEEDBACK-20261209` #7）；按会话独立持久化，定时任务会话仍锁定不受影响，IPC 为追加枚举值。守护测试在 `tests/test_permission_levels.py`（3 项新增），全量 **586 passed**（另有 15 项既有环境依赖失败：缺 `anthropic`/`pytest-asyncio`，与本次改动无关）。
- **工具收据 unknown 重分类（12-12，交接单 §4-1）**：Core 对 handler 抛错一律记 `unknown`（防副作用未知的写操作盲目重试，设计如此），导致只读工具报错（读不到文件等）也落 `unknown`/`partial`，判不出确定失败。修在 YoAi 验收层（收据原文与哈希链不动）：`ReceiptVerifier` 对 `READONLY_ALLOWED` 内工具的 `unknown` 收据按 `verified_failure` 计（只读无副作用、抛错即确定失败），与 readonly 权限档位共用同一份名单；写工具 `unknown`、`not_started`、表外工具（MCP/技能）仍保守。效果：纯只读失败由 `unknown`(0.3) 变 `verified_failure`(0.9)，可被归因引擎当硬失败信号；混合轮由 `partial` 变确定失败。历史证据不回写（`rederive` 暂不覆盖此口径，detail 里 tool/status 齐全，后续可补规则重算）。回归测试 5 项（已验证修复前会红），全量 **591 passed**（15 项既有环境失败同前）。
- **证据落盘确认事件（12-12，反馈 #6）**：新增追加消息 `evidence.recorded`——runtime 在 `evidence_store.add` 成功后推 `recorded=true`+`evidence_id`、落盘失败推 `recorded=false`+`error`（发送失败不影响任务与归因旁路），前端在该轮回复头标「证据✓」（悬停看 id）。终结「`final` 已到但证据晚约 1s、前端靠猜」的状态；仅主对话链路且证据存储可用时发。Python 新增 3 项（构造器 + e2e 顺序/失败两路）、前端新增 1 项，全量 **594 passed** / 前端 48 passed（15 项既有环境失败同前）。
- **上下文摘要压缩（12-12）**：Core 的 `CompactionPolicy`（旧轮压成一条摘要、最近轮完整保留、失败回退硬裁剪）此前宿主侧从未开启，长会话到 Context 硬上限（24000 字符）就静默丢弃最旧轮。现 `YoAiAgent` 默认开启（`YOAI_CONTEXT_COMPACT=0` 关、`YOAI_CONTEXT_MAX_CHARS` 调预算，默认 24000 对齐硬上限，高水位 0.85 / 目标 0.5，保留最近 3 轮），`compaction_model` 不注入即摘要走主模型（仅触发时多一次调用），前端过程面板已有「压缩上下文」标签并补明细行。已知边界：压缩只作用于单轮运行的 ctx，持久化历史仍是原文——超水位后每轮会重新摘要一次（正确但费一次调用）；后续可考虑把摘要写回记忆实现增量压缩。新增 5 项 Python 测试（接线/环境开关/真链路摘要替换断言）+ 1 项前端测试，全量 **599 passed** / 前端 49 passed（15 项既有环境失败同前）。
- **历史证据只读 unknown 改判（12-12）**：rederive 工具新增规则 6（`readonly_unknown_is_failure`，名单照抄 `bootstrap.READONLY_ALLOWED` 并有守护测试），与验收器新口径一致。已对真实证据 --apply：195 条中 8 条改判 `verified_failure`（7×partial+1×unknown，全是 file_list/file_read 的目录读取失败），自带备份 `evidence.json.bak-rederive-20261212225949`，`rederived` 留痕可审计。新代码侧第 3 笔提交已让以后的证据直接按此口径判定。
- **反馈 #4/#5 收尾（12-12）**：IPC 协议文档补「命令与推送对照总表」——写清 `task.start`（主对话任务链，落证据/验收/RSI）与 `chat.send`（通讯 peer 通道，不落证据、不进 RSI）的分工，及全部可发命令 vs 主动推送清单（`snapshot` 是推送不是命令，误发回 unknown command）；通讯页头部常驻「通讯消息不落证据、不进能力评估」说明（`CommsPage` + `.comms-note`，带渲染测试）。反馈文档 #4/#5 已标注落地。
- **废弃打包脚本清理（12-12）**：根目录 `build_exe.py` 已删除。它是旧 PySide6 端的 PyInstaller 打包脚本（调用已不存在的 `yoai.spec`，运行必失败），且其清理逻辑会删 `dist/` 下除 output/图标外的全部文件——当前 Tauri 产物（dist/YoAi.exe）若误跑此脚本会被清掉。现行构建走 Tauri（`apps/desktop-tauri` 的 `tauri build`，见其 README/脚本）。交接单「可能已废弃」就此确认关闭。
- **上下文压缩增量化（12-12）**：摘要写回记忆覆盖层（`ConversationMemory` 新增 compact 隐藏区间 + 摘要原文记录，`history()` 读视图合成摘要消息），`YoAiAgent` 每轮在循环前用同口径区间选择先行摘要（复用 Core 的 `select_compaction_range`/`render_for_summary` 纯函数，失败吞掉由循环内压缩兜底）。超水位时才多一次摘要调用，下轮直接命中、不再每轮重摘要；原始历史仍在底层 store 可审计，UI 下标视图不变，撤回/编辑区间不受影响。多次压缩与 Core 一致地保留多条摘要（旧摘要不进新区间）。仅当 memory 是 `ConversationMemory` 时生效（桌面 runtime 路径）；普通 InMemoryStore 仍走循环内单轮压缩。事件形态不变，附加 `written_back=true`。新增 3 项测试，全量 **604 passed**。
- **未打标签证据的模型分类（12-12）**：词典判不出的长句约占证据两成、永远进不了能力桶。证据落盘后旁路异步补标签：`evidence/classify.py` 固定 8 标签表（与词典同口径，差集有守护测试）+ 容错解析（只收表内词）+ 触发条件（进化样本 ∧ 空标签 ∧ 未判过）；runtime 在 `evidence.recorded` 后登记后台任务问主模型一次，`EvidenceStore.update_tags` 只增不删写回（来源 `model` 可审计）；`YOAI_EVIDENCE_CLASSIFY=0` 可关。已有标签/验证集样本不触发，不多花钱。新增 5 项测试（含 runtime 链路），全量 **609 passed**（`test_web_tools_real` 为联网不稳定用例，单跑通过，与本改动无关）。历史存量空标签证据的批量回填（脚本走 bootstrap 模型）留待需要时再做。
- **子代理工具 spawn_agent（12-12，第一梯队差距专项）**：主智能体把自成一体的子任务派给隔离上下文的子代理，只取回结果文本，主上下文不被中间过程污染。新模块 `yoai/subagent.py`：全新 InMemoryStore、不带主会话历史（背景写进 task/context）；深度封顶 1（子代理工具表排除 spawn_agent）；权限与审批通道与主智能体共用同一对象（只读档下同样只读，测试钉死）；remember_fact/remember_event 与 list_tools 不进子表（记忆归属与误导问题）；超时 `YOAI_SUBAGENT_TIMEOUT` 默认 600s、开关 `YOAI_SUBAGENT=0`；失败以结果文本说明不抛异常。证据只记一条 spawn_agent 收据，内部工具调用写进返回文本（v1 不做嵌套证据）。新增 7 项测试，全量 **616 passed**。后续可演进：嵌套证据、子代理数并发上限、并行下派多个。
- **历史空标签回填（12-12）**：`tools/classify_untagged_evidence.py` 复用旁路分类模块对存量回填（默认预览、`--limit` 分批、`--min-chars` 跳过无语义短句；无网关时拒写；apply 前备份）。已实跑：35 条候选补上 31 条（来源 model），(无标签) 40→9 条（余下为纯标点与模型判无匹配，按「不误标」保留）；备份 `evidence.json.bak-classify-20261212232308` 等。新增 4 项脚本测试，全量 **621 passed**。
- **子代理并行派发 spawn_agents（12-12）**：`spawn_agent` 的批量版——一次多个互不依赖子任务，信号量限并发（默认 3，`YOAI_SUBAGENT_CONCURRENCY` 可调，钳制 1..8；单次条数上限 8），逐项编号回结果、单项失败不拖其余；深度仍封顶 1（排除集同步加 spawn_agents）。新增 2 项测试（含并发峰值钉死断言），全量 **623 passed**，工具总数 26。
- **Anthropic 400 复核关闭（12-12）**：复核 `docs/ANTHROPIC-TOOL-RESULT-400.md` 两坑现状——多 tool_result 合并（Core `8ce7174`）与 thinking 块回传链路（Core `raw_content_blocks` 全链路 + 测试覆盖，OpenAI 路径发请求前剔除）均已在 Core 落地，YoAi 已切 Core 官方 Anthropic provider；遗留 DeepSeek adapter 仅剩 peer 同步路径（不启用 thinking）。文档已补复核结论，本机缺 `anthropic` 包、provider 测试以 CI 为准。
- **子代理证据归属与过程可见（12-12）**：每次子代理运行以 `subagent_completed` 事件进主事件流（复用流式 poller 的 drain 通道），前端过程面板显示「[子代理] ✓ 任务（工具：…）」；collector 采集进证据新增字段 `subagent_runs`（task/status/tool_calls/final_preview/errors，老记录缺键兼容为空）。主证据仍只记 spawn 收据、结果未经主流程验收的口径不变，只是内部运行从「只在返回文本里」升级为结构化归属。新增 2 项测试（事件进流、证据往返），全量 **624 passed** / 前端 51 passed。本轮另已 push 此前 14 笔到 origin（6906900..4168f94）。
- **子代理单轮上限（12-12）**：`YOAI_SUBAGENT_MAX_PER_TURN`（默认 16）限制单轮派发次数（spawn_agent 与 spawn_agents 每项各计 1，按轮清零），超限以文本拒绝、不抛异常、不跑子代理。另：push 的远端 CI 已确认 success（run 48993882788，含 anthropic 环境全量）。新增 1 项测试，全量 **625 passed**。
- **新版 exe 已构建部署（12-13）**：Today 所有改动此前只在源码/测试里，dist/YoAi.exe 还停在 12-11 版。已用 `tauri build` 重新构建并部署新 `dist/YoAi.exe`（12-13 00:00，含最新前端与 runtime 资源：只读档/证据确认/模型分类/子代理齐全），旧 exe 备份为 `dist/YoAi.exe.bak-20261212-235928`。未代为启动 GUI（助手另起进程的路径与用户实际使用不同，按交接单约定）。远端 CI 对 520e21a 亦 success。
- **第一梯队对齐四连（12-13，Core + YoAi）**：① 上下文天花板——Core 新增 `context_max_chars` 配置链（Core `9aa319b`，默认 24000 旧行为不变；GitHub 主分支 PR 制，经 PR #249 合入 `21312d0`，Gitee 已同步），YoAi 默认预算 24000→**120000 字符**并透传、子代理继承（`145b864`）；② 代码工具四件套——`grep_search`/`glob_files`/`patch_text`（精确替换+diff，替代小改整文件重写）/`git_status`/`git_diff`/`run_tests`，只读四件套进 readonly+smart 白名单、写类走审批、证据进 coding 桶（`7711fd8`）；③ 子代理 worktree 隔离——`isolated=true` 在基于 HEAD 的临时副本改代码、补丁 `--check` 后合并回主工作区，冲突保留副本不强覆盖（`4aaeeab`，顺带修复子代理未继承 `full_schema_budget` 导致工具不执行的既有缺陷）；④ 代码级撤销——`revert_file_change` 按改动记录恢复并核对一致性防覆盖 + patch_text 行尾双写修复（`442e2a3`）。
- **真模型冒烟通过（12-13，本机装 anthropic + pytest-asyncio 后）**：anthropic 线（deepseek-flash[1m]，Core AnthropicProvider）与 openai 线（spark-x2.6）各一次真实任务均正确调用新 `grep_search` 定位 `src/alpha.py:1`；openai 线另验证 `patch_text` 真实改文件（42→43）+ `run_tests` 回路。全量 Python **652 passed**（仅联网用例 1 项偶发，单跑通过）/ 前端 51 passed。未做的仍是：500 题在现模型复现（成本/时长）、judge 换 gpt-4o 与 Claude/GPT 前沿模型真机验证（缺 OpenAI/Anthropic 官方 key；当前验证的是 DeepSeek/讯飞网关线）。
- **新版 exe 已构建部署（12-13 下午）**：`tauri build` 重新构建并部署 `dist/YoAi.exe`（12-13 12:53，含本轮全部改动），旧版备份 `dist/YoAi.exe.bak-20261213-125240`；runtime 副本已用 `sync_runtime_copies.py` 同步。未代启 GUI。
- **下一步**：见 `PROJECT-LEDGER-PLAN.md`；PR #1–#12 全部 squash 合并进 master（另有 2 个构建/样式修复提交 `0a868a3` / `dc20ca7`）。23:55 你拍板 **R6 开发暂收**：R6.1–R6.3 先跑一段真实数据再评估，R6.4 暂不开工、不作为待办反复提；当前只做 RSI 真实数据观察。

## A. 成绩与评测

| 项 | 当前状态 | 出处 |
|---|---|---|
| 权威成绩 | **87.2%（436/500）**，Wilson CI 84.0–89.8%；**现可复现**（百炼全量复核436/500同分） | FINAL-SUMMARY.md |
| 成绩口径 | 单轮递增 + 不截断 + 全量；新代码段 88.2%（351/398），前102题旧段 83.3% | bench_results/lme-inc-500-fix/ |
| 分题型 | assistant 100%、user 98.6%、knowledge 87.2%、temporal 85.7%、preference 80%、multi 78.9% | — |
| 确定性铁证 | assistant 专项 A/B 66.7%→96.7%，修对9/弄坏0，p=0.0039 | ASSISTANT-ROOT-CAUSE-BREAKTHROUGH.md |
| 批量口径（历史） | 71.8%（500题，低温）/ 63.0% 对照；非产品真实水平 | SELF-MEMORY-STABILITY.md |
| 最新评测产物 | `bench_results/lme-bailian-500/`（当前可复现基线）、`lme-inc-500-fix/`（原始） | — |
| 网关迁移 | 算里key到期(401)→百炼同款ds；30题76.7%=76.7%，**全量436/500=436/500**，68翻转34:34对称McNemar p≈1 | MODEL-GATEWAY-CANDIDATES.md |
| 评测成本/缓存 | 全量1.13亿token(31977次调用)；缓存命中62.2%省36%；实际¥106(空闲)/¥211(高峰)，错峰是最大杠杆 | lme-bailian-500/usage_stats.json |
| 生产写入保障 | A/B/C已实施：按来源计数可观测 + 确定性兜底(opt-in) + 数字补充(opt-in)；**真实生产验证兜底接管成功**(中文事实信号bug已修) | PRODUCTION-MEMORY-WRITE-PLAN.md |
| 生产网关(2026-11-24) | 算里死key→**讯飞 spark-x2.6**(10亿token/31天)：tool_calls完美、串行12/12=100%稳定、2.4s/次；Core .env已切，备份.env.bak-20261124-010247 | 本机Core/.env |
| 生产工具集 | **18个**：12记忆/目标 + 4文件(file_list/read/create/patch) + 2联网(web_search/fetch)；文件工具用Core现成电池+gate，读全workspace/、写限白名单子目录 | PRODUCTION-TOOL-SILENT-FAILURE.md |
| 生产问题修复 | ①DIRECT静默失败→工具优先路由(YoAiRouter) ②UI错误可见 ③实操工具 ④过渡语停住→适配层re-ask；均YoAi侧不改内核 | PRODUCTION-STALL-REASK.md 等 |
| **工具扩展(2026-11-24)** | YoAi 自检反馈五项能力落地：now 时间源 / forget_fact+forget_event+recent_events 删除 / file_ro_list+file_ro_read 只读挂载(YOAI_READONLY_ROOTS) / list_tools 自省 / request_capability 接线；删除类不进 auto 白名单（弹窗）；全量 **249 passed**，CI 绿，exe 18:40 重打包自检通过 | SELF-REPORT-TOOLS-2026-11-24.md |
| 桌面exe(2026-11-24) | **18:40重新打包** `dist/YoAi.exe`(57.6MB，含工具扩展+模型迁移)，自检 SELFCHECK_OK（只读挂载默认关，设 YOAI_READONLY_ROOTS 后生效） | SELF-REPORT-TOOLS-2026-11-24.md |
| **工具热加载(2026-11-24)** | 旧会话不重启也能用上新工具：refresh_tools() diff 补缺 + `data_dir/plugins/*.py` 插件每轮 astream 前按 mtime 热加载（坏插件跳过、不许覆盖内置工具、删除类照走审批）；桌面端插件目录 `output/sessions/shared/plugins/`；8 项新测试，全量 **257 passed** | TOOL-HOTLOAD.md |
| **终端/浏览器(2026-11-24)** | `shell_run` 受限终端（无 shell 解释/cwd 限 workspace/超时/截断/剔除凭据环境变量/**不进 auto 白名单走审批**）+ `open_url` 系统浏览器（仅 http/https，auto 档）；内置 QWebEngine 面板未做（UI 编辑中+exe 增重）；9 项测试，全量 **266 passed** | TERMINAL-AND-BROWSER.md |
| **Markdown渲染(2026-11-24)** | 根因=消息整体转义后直接塞 HTML、少了"转义后解析 md"；新增 markdown_html.py（先 escape 再解析，代码块/标题/列表/链接白名单，纯标准库）；assistant/peer 消息渲染、用户输入仍纯文本；10 项测试，全量 **276 passed** | MARKDOWN-RENDERING.md |
| **过程/thinking可见(2026-11-24)** | 正文过程块：运行时展开 thinking+工序，DONE 后折叠成摘要（可点击回看）；thinking 由 YoAi 包装层拦截 raw_content_blocks 成自定义事件（**内核零改动**，跟随上游）；表格语法补齐；全量 **281 passed** | PROCESS-AND-THINKING-UI.md |
| **真·流式输出(2026-11-24)** | 每轮模型输出逐字可见：provider 用 SDK stream=True（复用 Core 公开函数组装请求/parse_response，内核零改动）；agent 起 poller 并发 drain 增量成 delta 事件（20ms 轮询、不取消 Core task）；UI 每轮独立缓冲、DONE 定稿折叠；YOAI_STREAM=0 可关；真实网关单轮+两轮工具流式冒烟通过，全量 **283 passed** | STREAMING-OUTPUT.md |
| **桌面exe流式修复(2026-11-24)** | 根因：桌面走 SuanliAdapter(讯飞 spark-x2.6)→GatewayModelProvider，第一版流式只在 Anthropic 路径、exe 未使用；修：Suanli 加 OpenAI 兼容 SSE（content/reasoning_content 增量、tool_calls 聚合），agent drain 穿透 .base+.adapter 包装链；真实网关 text/thinking 增量验证通过；**22:24 重打包 exe(57.6MB)自检通过**（22:07 首版曾有 reasoning 逐 token 裂成多行的显示 bug，已修为合并成一段）；全量 **286 passed** | STREAMING-OUTPUT.md |
| **思考默认折叠(2026-11-24)** | 用户拍板：思考内容默认折叠，只留「▸ 查看思考过程（N字）」入口；独立锚点 yoai:think:N 与过程块折叠互不干扰；已展开时一段连续文本+收起入口；22:38 exe 重打包自检通过 | STREAMING-OUTPUT.md |
| **过程行同行(2026-11-24)** | 截图反馈 [步骤] 标签与内容分行：md_to_html 段落块级 `<p>` 所致；加 inline=True（span）供过程行用，默认行为不变；**22:57 exe 重打包自检通过**，全量 **288 passed** | MARKDOWN-RENDERING.md |
| **桌面稳定态(2026-11-25 16:05)** | Tauri 新端为唯一默认（`dist/YoAi.exe` 9.9MB，回退稳定版）；原生浮窗 5 轮尝试全白屏已放弃并回退到常驻三卡侧栏；保留 60s→180s 超时修复与只读工具可发现性修复；权限三档按会话独立、按会话配置持久化；历史 thinking 落盘可见；用户旅程守护测试 7 类；本地全量 **258 passed + 1 skipped**、前端 11 passed | OLD-UI-MIGRATION.md / PERMISSION-SESSION-ISOLATION.md / DESKTOP-SWITCH.md |
| **超时口径调整(2026-11-26)** | 模型调用总时长硬上限默认取消（`model_timeout=None`，60s/180s 都误杀长推理）；卡住靠 socket 读超时、重连靠 transport_retries（流式已补重试+失败轮 outbox 回滚）；`YOAI_MODEL_TIMEOUT=<正数>` 可显式加回；全量 267 tests 0 失败 | SELF-MEMORY-STABILITY.md / STREAMING-OUTPUT.md |
| **右侧工具方格(2026-11-26)** | 现有三卡下方新增浏览器/终端/查看文件三格：iframe 内嵌+系统浏览器兜底；终端走普通任务链保留审批、展示 shell_run 的 tool_result；查看文件只读 fs.list/fs.read 锁在项目根/workspace；协议 v1 追加 3 命令+3 消息，三份 runtime 同步；全量 269 tests / 前端 20 passed / 构建通过 | TOOL-DOCK.md |
| **消息动作与附件(2026-11-26)** | 设计见 `MESSAGE-ACTIONS-DESIGN.md`：用户专有=附件/编辑/撤回，智能体专有=重新生成/停止/思考/产物，两者都有=复制/分享；附件文本抽取进上下文，撤回/编辑软删除+分支（Core 历史零改写），分享导出本地 md/html；协议 v1 追加 6 命令 3 消息 | MESSAGE-ACTIONS-DESIGN.md / IPC-PROTOCOL.md |
| **进化树研究(2026-11-26)** | 结论：骨架完整、闭环未通、价值未证（生产未调 EvolutionEngine、parent 样本为 0、两次 D<A）。已拍板补 A 闭环：生产显式开关 `YOAI_EVOLUTION=1` + 报告持久化 + 父子成对验证样本 + 星图证据链；先小样本判定 | EVOLUTION-TREE-RESEARCH.md |
| **进化树30题判定(2026-11-26)** | A 73.3%/B 76.7%/C 73.3%/D 76.7%；D vs C +3.3pp、McNemar p=1.0，不显著，**不跑全量**；父子验证样本 parent_items 从 0→28，但按标签分组仍 insufficient；judge 因网关切换改 spark-x2.6 | EVOLUTION-AB-30-RESULT.md |
| **RSI R0 反馈信号(2026-11-26)** | 编辑/撤回/重新生成/复制/分享动作全部写 `evidence/feedback.jsonl`，绑定执行证据与能力标签；协议追加 feedback.record/recorded；**只采集，不触发进化**；Python 279 tests / 前端 24 passed | RSI-PRODUCT-RESEARCH.md |
| **RSI R1 能力边界看板(2026-11-26)** | 左侧导航新增「边界」页；按能力标签展示样本数、成功率、Wilson 区间、返工率、正向信号、相对基线与状态分级；协议追加 boundary.get/state；**只统计，不触发进化**；Python 282 tests / 前端 25 passed | RSI-PRODUCT-RESEARCH.md |
| **RSI R2.1 shadow 触发(2026-11-26)** | 新增 TriggerEngine：样本≥20+weak+归因门槛+7天冷却才生成 candidate；一次只改一个能力维度；看板薄弱行可手动触发，星图显示候选与触发报告；**不进路由、不晋升**；协议追加 rsi.trigger/triggered | RSI-PRODUCT-RESEARCH.md |
| **RSI R2.2 隔离验证(2026-11-26)** | 新增 CandidateValidator + rsi.validate/validated；星图候选节点可手动验证；三类 smoke 结论 improved/regression/no_regression 均不晋升；协议/文档/台账同步 | RSI-PRODUCT-RESEARCH.md |
| **RSI R3.1 受控晋升(2026-11-26)** | R3Promoter 接 rsi.validate：improved→probation、regression→retired、其余留 candidate；样本≥5/单维度/成本≤父节点+20% 硬门槛；协议追加 rsi.promoted，星图显示结果；**绝不直接 active** | RSI-PROMOTION-PLAN.md |
| **RSI R3.2 试用与批准(2026-11-26)** | TrialStore/Controller + SAMPLE_TRIAL 隔离 + tag scope 临时路由 + 人工批准/拒绝；smoke 中 temporal probation→trial→active；协议追加 trial/approval 消息；Python 294 tests / 前端 25 passed | RSI-PROMOTION-PLAN.md |
| **RSI R3.3 shadow/回滚(2026-11-26)** | 真实任务 trial 命中时后台隔离跑 parent 并落成对的 trial 证据；active 节点每次任务后做 30 天回归监控，命中自动 retired 回退父节点；星图可手动检查回滚；协议追加 rsi.rollback/rolled_back | RSI-PROMOTION-PLAN.md |
| **MCP 标准协议(2026-11-26)** | stdio + Streamable HTTP JSON-RPC 2.0 client（initialize/tools/list/tools/call/ping、JSON/SSE 响应、session/版本头、DELETE、GET SSE 订阅/续传）；servers.json 配置热更新；桌面「MCP」管理页；外部工具注册为 Core ToolSpec(source=mcp) 走权限审批；Python 306 tests / 前端 26 passed，**未做完整 OAuth/UI 安装市场** | MCP-SUPPORT.md |
| **Skill 基础层(2026-11-26)** | skills.json 配置热更新；skill_list/load/run/resource_read 四个元工具；脚本包（无 shell/白名单环境/超时）+ 资源包（声明路径隔离）+ enforce_tools 强制白名单；requirements.txt / requirements.lock.txt；技能市场（本地 + 远程 catalog/zip/sha256/Ed25519 签名）；安装后自动建 venv 装依赖；安装后自动入 RSI 候选；桌面「技能」管理页；**未做未登记 URL 下载** | SKILL-SUPPORT.md |
| **签名链/CT/R4 元递归(2026-11-26)** | 远程 Skill 支持 root→signer Ed25519 证书链与 append-only 透明日志；安装后自动建隔离 venv 装依赖并生成 RSI candidate；R4 元策略版本化（阈值/权重），提案需人工批准，active 元策略驱动 R3Promoter/RollbackMonitor；Python 320 tests | RSI-META-RECURSION.md / SKILL-SUPPORT.md |
| **R5 远端 CT 回执(2026-11-26)** | RemoteCtClient 验证 catalog 提供的 ct_public_key 签发的回执（Ed25519 + RFC6962 风格 Merkle proof）；安装远程包前强制复验，缺公钥/回执无效即拒绝；技能页可随时复验与显式 POST /anchor，回执入本地透明日志；协议 skill.ct_verify/anchor/result；**不自动向公网提交** | SKILL-SUPPORT.md |
| **runtime 接入修复(2026-11-25 上午)** | 修复 4 个真 bug：①start_task 漏 create_task（任务从未执行）②数据目录指错（旧会话不可见）③YAI_CORE_SRC 指向 src 致网关静默降级 ④空目录首次启动 KeyError；补单实例守卫；实测 task→161 事件→final→done，dist exe 重编 9.9MB；全量 241 passed | OLD-UI-MIGRATION.md 第七节 |
| **旧端UI搬迁+清理(2026-11-25)** | PySide6 端全部能力搬入 Tauri 新端（会话管理/侧栏卡片/通讯页/星球系/纸墨主题/错误可见/模型chip/证据落盘），随后旧端源码删除（src/yoai/desktop/ 16文件+cosmic 7文件+10个Qt测试+yoai.spec）；协议 v1 追加 snapshot/chat.*/archive.*；新增 yoai/bootstrap.py 承接 agent 组装；全量 **241 passed**、前端 8 passed、Rust 构建成功、dist/YoAi.exe+runtime 已更新；dist/YoAi-PySide6.exe 留作回退 | OLD-UI-MIGRATION.md |
| 进程/单实例 | QLocalSocket单实例守卫(进程死OS自动释放，无陈旧锁)；worker的requestInterruption真cancel asyncio任务，根治关窗后YoAi.exe残留 | src/yoai/desktop/single_instance.py |
| 权限3档 | 桌面用Core的AllowlistPolicy(auto档)：只读+记忆/目标内部写白名单自动过，文件写弹窗确认(默认拒绝/关窗一律拒绝)；Core默认CollectChannel.confirm永远True已替换；YOAI_PERMISSION_MODE=allow_all可切全放行(默认auto) | src/yoai/desktop/approval.py |
| 500题全量 | **已完成**（2026-11-23，免费额度最后一天） | — |
| 评测提速 | **已完成**：题内并发8路(3.8-6.7×)+judge并发8路(6×)，500题17h→2.5-4.5h，等价性验证通过 | BENCH-SPEED-OPTIMIZATION-PLAN.md |

## B. 技术状态

| 项 | 当前状态 | 备注 |
|---|---|---|
| 时间记忆层 | `temporal_memory.py`，生产默认启用（可关） | YoAi 内覆盖层，原 Core 零改动 |
| 记忆写入 | 生产 = 主对话顺带调 remember_event；单轮低温抽取已验证可行，未接生产 | SINGLE-TURN-MEMORY-FEASIBILITY.md |
| 生产温度 | 未改（单轮验证无需调温） | — |
| 截断 bug | 已修（`--max-chars 0` 设默认） | 根因级修复 |
| judge 环境 | env 回退 bug 已修（加 Core 目录回退） | score_longmemeval.py |
| 进化机制 | 接线完成，价值未证实，暂停 | EVOLUTION-WIRING.md |
| assistant 弱项 | 根因（截断）已修，专项 96.7%；剩余波动来自自记随机性 | — |
| 全量测试 | **240 passed**, 50 warnings | 2026-11-24 16:40 实跑 |
| Anthropic路径 | 多tool_result合并到一条user消息，根治HTTP400 tool_use无result(生产复现)；thinking块回传已由Core官方实现接管 | ANTHROPIC-TOOL-RESULT-400.md |
| **模型迁移(2026-11-24)** | 主对话 DeepSeek Anthropic 网关路径 → **Core 官方 AnthropicProvider**（YoAi 包装层保留异常降级+stall 重试）；peer 聊天仍走旧 adapter；prompt_cache 默认关；真实网关两轮工具循环验证无 400 | MODEL-MIGRATION-CORE-ANTHROPIC.md |
| Core thinking 分支 | d4a2204 已合并进 Core main 并 **push origin**（Gitee dd07fb4..d4a2204）；Core 相关测试 63 passed | MODEL-MIGRATION-CORE-ANTHROPIC.md |

## C. 工程与对外

| 项 | 当前状态 | 备注 |
|---|---|---|
| GitHub 仓库 | https://github.com/Gi-Tuu/YoAi（公开）；master=b74379a（本地，未 push；远端 0d0d28d）；**CI 已配**（GitHub Actions，push/PR 全量 pytest；本地全量 258 passed + 1 skipped） | .github/workflows/tests.yml |
| License | PolyForm Noncommercial 1.0（限制商用） | 同系列可平滑升级商用 |
| CLA | 版权转让型 | CLA.md + CONTRIBUTING.md |
| 云端资料库 | `ASSISTANT-ROOT-CAUSE-BREAKTHROUGH` doc 为更新目标 | 已同步区间结论 |
| README/门面 | 已做脱敏整改；UI 已重做为纸墨工作台（左侧导航＋中央对话＋可收起检查器） | 197 项测试＋自渲染截图 |
| Core 内核 | 基于它做产品，**可以改但要能跟 Core 更新**；目前改动都在 YoAi 侧（继承公开类/SPI/电池注入），原 Core 文件零改动 | 项目 MEMORY.md 约定（2026-11-24 修正） |
