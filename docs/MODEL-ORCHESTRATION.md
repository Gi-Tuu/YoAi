# 多模型编排与自动故障转移

> 版本：v0.2.0 之后的首批能力（未单独升版本号）
> 目标：把"一个模型/一家供应商扛所有事"升级为「角色分工 + 主对话自动回退链 + 熔断冷却 + 健康统计」。

## 1. 能力总览

- **角色分工**：主对话（`main`）、上下文压缩（`compaction`）、子代理（`subagent`）、视觉（`vision`）各自可指定供应商。
  - 未指定时：压缩/子代理**跟随主对话**；视觉留空表示**关闭视觉通道**。
  - 指定了其他供应商时，该角色按「该供应商 → 主对话回退链」依次尝试。
- **主对话自动回退链**：当前生效供应商始终第一个；后面按界面里排好的顺序依次兜底。
- **自动故障转移**：401/402/403/404/429、5xx、超时、断连、空响应、流式中断都会触发切换，单轮请求上下文不中断。
- **熔断冷却**：连续失败的供应商进入冷却，冷却期内跳过；全部都在冷却时，只探测最早恢复的那一个，避免整体锁死。
  - 默认冷却 60 秒（`YOAI_FAILOVER_COOLDOWN` 可调），最长 900 秒。
  - 402 冷却 `max(base×10, 300)` 秒；401/403/404 冷却 `max(base×5, 300)` 秒；其他失败指数退避。
  - 任一请求成功即清除该供应商的熔断状态。
- **回退演练（v0.2.1）**：模型编排页「演练回退链」按钮。
  - 强制主供应商模拟 HTTP 402（不真实请求主供应商），验证能否切到备用并收到响应。
  - 有真实备用供应商时：按回退链真实调用备用一次（只发一条极小请求）。
  - 没有备用供应商时：切到内置模拟备用（不联网、不耗 token），先验证编排链路。
  - 演练使用临时熔断器/内存健康记录，不污染真实健康统计、熔断状态与切换通知。
- **健康统计**：每次尝试写 `runs/model_health.jsonl`（只记录供应商 id/名称/模型/角色/成败/状态/耗时/脱敏错误，不写 key），界面聚合近 7 天成功率、平均耗时、最后状态、冷却剩余秒数。
- **可观测**：
  - 状态点：模型页供应商列表名字旁的小圆点（正常/波动/冷却/未知）。
  - 对话内提示：触发切换时在当前回复上方显示「↪ 主对话：A 调用失败，已自动切到 B（原因）」。
  - 过程面板：事件 `model_failover` 映射为「模型切换 A → B」。
  - 审计：写 `audit/security.jsonl` 的 `model_failover` 事件（不含 API Key）。

## 2. 配置结构

`<data_dir>/model_config.json` 在既有多供应商格式上新增两个顶层字段：

```json
{
  "providers": [ ... ],
  "active_id": "default",
  "roles": {
    "main": "default",
    "compaction": "",
    "subagent": "",
    "vision": ""
  },
  "fallback_ids": ["备用供应商 id"]
}
```

- `roles.main` 始终等于 `active_id`。
- `fallback_ids` 只能包含真实存在、且不是当前 `active_id` 的 provider id；删除供应商时会自动清理对应角色与回退引用。
- 旧配置文件（没有 `roles` / `fallback_ids`）读取时自动补齐默认值，保存一次后固化。

## 3. 代码位置

| 模块 | 说明 |
|---|---|
| `src/yoai/model_config.py` | 角色常量、`save_routing()`、`routing()`、`route_for_role()`；`apply_to_env()` 增加 `YOAI_VISION_*` 注入并清理相反后端残留环境变量 |
| `src/yoai/model_failover.py` | 新增：`CircuitBreaker`、`ModelHealthStore`、`RoleBoundModelProvider`、`ModelRouterProvider`、`build_router_from_config()` |
| `src/yoai/models/openai_compat_adapter.py` / `responses_adapter.py` | 支持 `provider_config` 绑定独立 base/key/model/headers，不共享 `os.environ` |
| `src/yoai/models/gateway_provider.py` | 记录 `last_error`，把失败归类为 `http_<n>` / `transport` / `empty` / `error`（脱敏、截断） |
| `src/yoai/models/expert_provider.py` | 新增 `for_role(role)`，返回共享同一 router / 进化档案 / 用量的角色代理 |
| `src/yoai/bootstrap.py` | `build_orchestrated_model(data_dir, model_id=...)`；无可用路由时回退旧 `build_main_model` |
| `src/yoai/agent.py` | `model_for_role(role)`；上下文压缩走 `compaction` 角色；drain `model_failover` 通知 |
| `src/yoai/subagent.py` | 子代理走 `subagent` 角色 |
| `apps/desktop-tauri/runtime/yoai_runtime.py` | `model.routing_set` 命令；`model_router` 生命周期；配置返回合并健康与熔断视图 |
| `apps/desktop-tauri/src/components/ModelConfigPage.tsx` | 模型编排 UI（角色分工、回退链勾选/排序、健康列表、保存编排） |

## 4. IPC

前端 → runtime：`model.routing_set`

```json
{
  "v": 1,
  "type": "model.routing_set",
  "roles": { "main": "default", "compaction": "p-b", "subagent": "", "vision": "" },
  "fallback_ids": ["p-c", "p-b"]
}
```

runtime 回复 `model.config_ack`，其中 `config` 为脱敏配置，包含 `roles`、`fallback_ids`、`health`（providerId → 近 7 天健康摘要 + 当前熔断快照）。`model.config_get` / `model.config_set` 的 ack 同样带上这些字段。

回退演练命令：`model.drill_failover`（`role` 可选，默认 `main`）

```json
{ "v": 1, "type": "model.drill_failover", "role": "main" }
```

runtime 回复 `model.config_ack`，额外带 `drill` 字段：`ok`、`mode`（`real_fallback` | `builtin_mock`）、`steps`（每步供应商、是否模拟故障/内置模拟、状态、耗时、错误摘要）、`message` 等。

## 5. 测试

- `tests/test_model_failover.py`（12 项）：角色路由与回退顺序、删除清理、视觉环境变量、熔断冷却/恢复/402、自动切换/健康/审计/冷却跳过、全失败探测、流式 outbox drain、runtime `model.routing_set` 集成、回退演练（真实备用/内置模拟/全失败/runtime 命令）。
- `apps/desktop-tauri/tests/model-config-page.test.tsx`（9 项）：包含编排 UI 的回填、勾选/排序、保存 command、健康展示、回退演练结果展示。
- 相关回归：`test_build_main_model_selection.py`、`test_context_compaction.py`、`test_subagent.py`、`test_tauri_runtime.py`。

## 6. 已知边界

- 当前真实数据目录只有一个 TokenRouter 供应商，所以界面里回退链暂时为空——新增并配置第二个供应商后即可加入回退链；这是数据状态而非功能故障。
- 自动切换只处理"请求级"失败；流式已经输出一半后失败会在下一次重试/回退时重放，已输出的半截内容仍会保留在界面（模型重试成功后会继续给完整回答）。
- 角色指定了某供应商但该供应商熔断时，仍会按回退链回退，不会直接报错。
- 健康日志默认保留全量 JSONL（每次尝试一行），后续可加轮转；当前按最近扫描 `MAX_SCAN_LINES` 行聚合 7 天数据。