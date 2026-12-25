# YoAi 互联公网中继（零信任 WebSocket 转发）

只转发端到端加密的信封（`v/type/pid/n/d`），服务端没有 `pair_secret`，无法读取任何聊天或任务内容。

## 本地运行

```bash
pip install -r requirements.txt
python server.py --port 8080
# 健康检查：curl http://127.0.0.1:8080/healthz
```

## 部署到 Fly.io

> 成本与安全前提（Fly Free plan 超 $5 会整月全额扣费，不是只扣超出部分！）：
> 1. 先在 Fly Dashboard → **Billing → Spend alerts** 设置 **$4** 邮件告警（只提醒、不会自动停机，需自己留意）。
> 2. 本配置只开 **1 台** `shared-cpu-1x`（256MB，约 $2.19/月），**不要**额外建 Machine、**不要**开 Managed Postgres、**不要**分配 Dedicated IPv4（$2/月）、**不要**挂持久卷。
> 3. 正常只转发指令和 <40KB 小产物时，月出站流量通常几 MB 到几十 MB，远低于 $5。

```bash
flyctl auth login
cd services/interop-relay
flyctl launch --no-deploy --copy-config --name your-unique-yoai-relay --region hkg
# 如果提示 app 名或区域冲突，改 fly.toml 里的 app 名和 primary_region（如 sin）
flyctl deploy
```

部署完成后公网地址为 `wss://<你的-app-名>.fly.dev/ws`。
