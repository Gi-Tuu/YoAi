# YoAi 手机与电脑互联 · 第一期（MVP）设计与协议规范

> 状态：方案已于 2026-12-25 经用户批准。本文档是桌面端（YoAi）、手机端（YoAi-Mobile）与公网中继三方共同遵循的协议基准。
> 核心原则：**默认独立、主动扫码配对后才互通；服务器零信任（只转密文）；高危动作本机审批；流量克制（护住 $5 预算）。**

## 1. 端侧与仓库边界

- **手机端（仓库 `YoAi-Mobile`，独立 Android App）**：Jetpack Compose UI，网络用 OkHttp WebSocket（Kotlin），加密用 Android 系统 JCA 原生实现（`javax.crypto` 的 AES-GCM 与 `Mac HmacSHA256`），**不往 Chaquopy 塞 `cryptography` 原生包**（避免 APK 体积膨胀与交叉编译风险）。默认独立运行，不开启互联时不与桌面端有任何后台配对/同步行为。
- **桌面端（仓库 `YoAi`）**：协议与客户端代码在 `src/yoai/interop/`（按需懒加载 `cryptography` 与 `websockets`，未启用互联时零导入开销、不影响原有零重依赖启动）。打包时 `prepare-python.ps1` 将 `cryptography`、`websockets` 一并装入内嵌 Python。
- **公网中继服务**：代码在 `YoAi` 仓库 `services/interop-relay/`（基于 `aiohttp` 的独立小程序，不 import 任何 `yoai` 业务包，可独立 Docker 部署到 Fly.io 或任意支持 WebSocket 的服务器）。

## 2. 通道分层与流量策略

1. **局域网优先**：双方在同一 Wi-Fi 下时，手机直连桌面端局域网 WebSocket 地址（`ws://<局域网IP>:<port>/interop/ws`），延迟最低、传大文件不走公网。
2. **异地公网中继**：不在同一局域网时，双方主动出站连接中继 `wss://<fly-app>.fly.dev/ws`（出站连接绕开家庭宽带/校园网 CGNAT）。所有业务消息走端到端加密信封。
3. **产物大小红线（第一期）**：
   - 小产物（原始字节 ≤ 40 KB，base64 后连同信封控制在 64 KB 单帧限制内）可通过公网中继内联传输。
   - 大文件（> 40 KB）公网中继**只传元信息（文件名/大小/SHA-256）**，提示用户在手机与电脑处于同一 Wi-Fi 时通过局域网拉取，或后续第二期 P2P 直传。严禁拿公网中继当大文件下载站（防烧穿 $5 额度）。

## 3. 配对与端到端加密（字节级规范）

### 3.1 配对信息（二维码载荷）

桌面端生成配对信息，格式为 JSON（编码为 UTF-8 后放入二维码）：

```json
{
  "v": 1,
  "pid": "3f9a1c2e8b0d4f61",
  "secret": "<base64url 编码的 32 字节随机数，无 padding 或保留 padding 均可，解码前去掉空白>",
  "device_id": "desktop-xxxx",
  "device_name": "子轩的电脑",
  "ws": "wss://your-app.fly.dev/ws",
  "lan": "ws://192.168.1.8:8765/ws"
}
```

- `pid`：16 位小写十六进制字符串（`secrets.token_hex(8)`），作为公开房间标识（不含机密性，可见于中继路由层）。
- `secret`：`secrets.token_bytes(32)`（256-bit 主密钥），**只通过当面扫码或本地安全信道传递，绝不经公网中继明文传输**。二维码展示时可配合 4 位确认码供用户人工核对设备名。
- 手机端扫码后把 `pid / secret / 对端 device_id / device_name` 存入本地私有存储（`secret` 存 Android Keystore 保护的 EncryptedSharedPreferences 或私有文件）。此后异地换网络直接重连即可，无需重新扫码。

### 3.2 会话密钥派生（HKDF-SHA256）

每次 WebSocket 连接建立后，外层先走明文握手交换随机数（外层消息见第 4 节）：

- 连接发起方（client hello）提供 `c_nonce`：16 字节随机数的 base64url 字符串。
- 接收方/对方（welcome/hello_ack）提供 `s_nonce`：16 字节随机数的 base64url 字符串。
- 双方各自计算（RFC 5869 HKDF-SHA256）：
  - `IKM = base64url_decode(secret)`（32 字节）
  - `salt = base64url_decode(c_nonce) || base64url_decode(s_nonce)`（32 字节拼接）
  - `info = b"yoai-interop-v1-aes256"`（精确 ASCII 字节）
  - `session_key = HKDF-SHA256(IKM, salt, info, L=32)`（32 字节）

重连即重新交换 nonce 生成全新会话密钥；旧会话密钥用后即弃。

### 3.3 AES-256-GCM 加密信封（两端 JCA / OpenSSL 天然字节一致）

- 明文 `plaintext`：UTF-8 编码的紧凑 JSON 业务帧（第 5 节）。
- `nonce`：每次加密新生成的 **12 字节随机数**（`secrets.token_bytes(12)` / Android `SecureRandom`）。
- `aad`：`pid` 的 ASCII 字节（把房间号绑进认证标签，防止把 A 房间的密文搬到 B 房间重放）。
- 密文输出：`AES-256-GCM(key=session_key, nonce=nonce, aad=aad)` 的标准输出 = **`ciphertext || 16-byte tag`**。
  - Python `cryptography.hazmat.primitives.ciphers.aead.AESGCM.encrypt(nonce, plaintext, aad)` 返回值即此格式。
  - Android `Cipher.getInstance("AES/GCM/NoPadding")`，`init(ENCRYPT_MODE, SecretKeySpec(key, "AES"), GCMParameterSpec(128, nonce))` 并 `updateAAD(aad)`，`doFinal(plaintext)` 返回值也是 `ciphertext || 16-byte tag`。
- WebSocket 上传输的 JSON 文本信封：

```json
{
  "v": 1,
  "type": "enc",
  "pid": "3f9a1c2e8b0d4f61",
  "n": "<base64url(nonce)>",
  "d": "<base64url(ciphertext || tag)>"
}
```

解密失败（GCM tag 校验不过）必须丢弃并计一次错误，绝不把异常栈或未解密文本交给模型；同一连接连续 5 次解密失败直接断开连接（防恶意刷错消耗 CPU）。

## 4. 外层信令（中继可见但不加密的路由/连接管理帧）

仅包含连接管理必需的最小字段，禁止在外层放用户文本、文件名、任务标题或工具参数：

- 客户端连入后首帧发送：
  `{"v":1,"type":"join","pid":"<16hex>","role":"desktop"|"mobile","client_id":"<本连接唯一随机串>","c_nonce":"<16B base64url>"}`
- 服务器收到后：
  - 校验 `pid`（`^[0-9a-f]{16}$`）、`role`、`client_id`、`c_nonce` 合法，且同一 `pid` 下同 `role` 最多保留 1 个最新连接（后连入者顶替旧连接并给旧连接发 `peer_left`）。
  - 给该客户端回 `{"v":1,"type":"joined","client_id":"...","peers":[{"role":"...","client_id":"...","c_nonce":"..."}]}`，并向房间内另一角色转发 `{"v":1,"type":"peer_joined","role":"...","client_id":"...","c_nonce":"..."}`。
  - **会话密钥 nonce 顺序无歧义规则**：`c_nonce` 固定取 `role=="mobile"` 一方连接的 nonce，`s_nonce` 固定取 `role=="desktop"` 一方连接的 nonce（角色固定，双端直接按角色取值，无需协商）。
- 心跳：WebSocket 协议层 ping/pong 由库自动处理；服务器每 25s 发一次 ping，60s 无 pong 断开。应用层在线状态靠 `task_progress`/`presence` 或收发心跳时间戳维护。
- 离开/断开：服务器向剩余 peer 广播 `{"v":1,"type":"peer_left","role":"...","client_id":"..."}`。
- 健康检查：HTTP `GET /healthz` 返回 `200 {"ok":true}`（供 Fly.io 健康检查）。

## 5. 加密内层业务帧（plaintext JSON，`type` 字段区分）

所有业务帧都可带可选 `msg_id`（幂等去重，UUID）和 `ts`（Unix 秒，float/int）。首期支持：

1. `presence`：`{"type":"presence","device_id":"...","device_name":"...","device_kind":"desktop|mobile","state":"online"}` —— 解密握手成功后双方互发一次，校验对方 `device_id` 是否匹配本地已配对的 `device_id`，不匹配立即关闭会话（防串号）。
2. `task_offer`（派任务）：
   `{"type":"task_offer","task_id":"uuid","title":"...","goal":"...","context":"...","deadline_ts":null,"attachments":[{"name":"...","mime":"...","size":123,"sha256":"hex","inline_b64":null}],"ts":...}`
3. `task_response`（接单/拒绝回执）：
   `{"type":"task_response","task_id":"uuid","action":"accept"|"reject","reason":"...","ts":...}`
4. `task_progress`（进度与状态上报）：
   `{"type":"task_progress","task_id":"uuid","status":"queued|running|waiting_approval|done|failed|cancelled","step":"当前简短步骤说明","percent":null,"ts":...}`
5. `task_result`（完成结果与小产物）：
   `{"type":"task_result","task_id":"uuid","ok":true,"summary":"...","artifacts":[{"name":"报告.md","mime":"text/markdown","size":1200,"sha256":"hex","inline_b64":"<仅小文件非空>"}],"ts":...}`
6. `chat`（轻量消息）：`{"type":"chat","text":"..."}`

## 6. 桌面端安全与权限红线

- **默认需本机确认**：收到 `task_offer` 后默认只登记为「待确认远程任务」并在界面/通知提醒，由用户点击「接受」后才交给 YoAi 执行；执行过程走桌面端标准 `PermissionPolicy`（危险工具弹审批窗）。绝不做「收到远程消息直接开 shell」。
- 后续可选开关「信任此设备的小风险任务免确认」也只对白名单只读工具生效，写文件、Shell、电脑操控、删除类操作永远要本机审批。
- `secret` 与派生会话密钥不落日志、不进审计明文（遵循 `security.sanitize_for_audit` 脱敏规则）；对外层与内层帧都做长度和类型校验。

## 7. Fly.io 部署与 $5 预算护栏

- 部署目录 `services/interop-relay/`：`server.py` + `requirements.txt`（仅 `aiohttp>=3.9`）+ `Dockerfile` + `fly.toml`。
- `fly.toml` 固定规格：`size = "shared-cpu-1x"`、`memory = "256mb"`，`count = 1`，不设 volume，不开 Postgres，`auto_stop_machines = "off"`（保长连接），`min_machines_running = 1`。月运行成本约 $2.19（加少量流量远低于 $5）。
- 服务端反滥用硬限制（写死在配置默认值里，可用环境变量微调）：
  - 全局最大并发连接 `500`、单 IP 最大并发 `20`；
  - 单帧最大字节 `65536`（超过直接关闭该连接）；
  - 单连接令牌桶限速：每秒 `15` 帧、突发 `30`（正常任务进度和消息远低于此，异常刷流即断连）；
  - 握手超时：连上后 `20s` 内必须发合法 `join`，否则断开；同房间最多 2 个活跃角色连接；
  - 空房间状态即时清理，不在内存或磁盘持久化任何消息内容或日志正文（日志只记连接数、pid 前缀哈希与关闭原因码，不记密文内容）。
- 用户侧提醒（写进部署 README）：Fly Free plan 超 $5 会整月按标准价全额计费，务必在 Dashboard → Billing 设置 $4 Spend Alert；不要给此 app 绑定独立 IPv4 或附加 Managed Postgres。
