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
# 注意：hkg（香港）已被 Fly 官方弃用无法新建机器，请用 sin（新加坡）等可用区域
flyctl launch --no-deploy --copy-config --name your-unique-yoai-relay --region sin
flyctl deploy --remote-only --ha=false  # 务必 --ha=false，避免默认起 2 台超 Free plan 配额
```

部署完成后公网地址为 `wss://<你的-app-名>.fly.dev/ws`。

## 当前已上线实例

- 地址：`wss://yoai-interop-relay.fly.dev/ws`（健康检查 `https://yoai-interop-relay.fly.dev/healthz`）
- 区域：`sin`（新加坡），1 台 `shared-cpu-1x · 256MB`，共享 IPv4（免费），无卷、无数据库。
- 已通过公网端到端真实链路测试：加密握手、设备 ID 核验、手机派任务→电脑待确认门控（`waiting_approval`）→本机 accept→执行→`task_result` 加密回传。

## 部署到任意自建服务器（不绑定 Fly）

本中继是普通 iohttp 服务，没有任何 Fly 专有依赖，任意 Linux/Windows VPS、NAS 或局域网电脑均可运行。服务端零存储、零密钥，换服务器只需客户端改中继地址（或重新扫码新中继地址生成的二维码）即可。

### 方式 A：直接跑（适合局域网或已有反代）

`ash
cd services/interop-relay
pip install -r requirements.txt
python server.py --host 0.0.0.0 --port 8080
`

局域网内两端直接填 ws://<这台机器的局域网IP>:8080/ws 就能通（加密由端到端 AES-256-GCM 保障，明文不过局域网）。

### 方式 B：Docker 一键

`ash
cd services/interop-relay
docker build -t yoai-relay .
docker run -d --restart unless-stopped --name yoai-relay -p 8080:8080 yoai-relay
`

### 方式 C：公网 VPS + Caddy 自动免费 HTTPS（推荐公网使用）

让 Caddy 监听你的域名并自动申请证书（此时客户端填 wss://你的域名/ws，中继自身仍跑明文 8080 在本机回环即可）：

`caddyfile
relay.example.com {
    reverse_proxy 127.0.0.1:8080
}
`

填好客户端地址后可用 curl http://127.0.0.1:8080/healthz 或浏览器访问 https://你的域名/healthz 验证返回 {"ok":true}。