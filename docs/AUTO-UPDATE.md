# 自动更新

YoAi 桌面端使用 Tauri 2 官方 updater 插件，从 GitHub Releases 检查并安装新版本。

## 工作方式

- 启动后约 2.5 秒静默检查一次 `https://github.com/Gi-Tuu/YoAi/releases/latest/download/latest.json`；发现新版在主界面显示更新横幅，不打断当前任务。
- 横幅提供「立即更新 / 稍后 / 跳过此版本」；跳过的版本不会在下次启动静默提示，手动「检查更新」仍可发现。
- 设置 → 关于：显示当前版本、手动「检查更新」、发现新版时一键「更新到 vX.Y.Z」、下载进度和错误原因；可关闭「启动时自动检查更新」（保存在本地 `localStorage`）。
- 更新包由 Tauri updater 的 minisign 公钥校验，且必须高于当前版本；校验失败不会安装。
- Windows 使用 NSIS 安装器：点击更新后下载安装包，以静默/被动模式安装，自动重启到新版本。用户数据目录不受影响。
- 这是独立的更新签名（免费），与安装包的 Authenticode 商业代码签名证书无关；未配置商业证书时 Windows 可能仍会对下载的安装包显示 SmartScreen 提示。

## 签名密钥

- 私钥默认位于 `%USERPROFILE%\.yoai\updater.key`（不进主仓库、不要提交），格式为单行 base64 包裹的 **空密码 rsign 私钥**（解码首行注释为 `rsign encrypted secret key`，密码为空字符串 `""`）。
- 已建立私有备份仓库 `Gi-Tuu/YoAi-secrets`：里面只保存加密文件 `keys/updater.key.enc`（AES-256-CBC + HMAC-SHA256，PBKDF2 600k 次），不含明文私钥。恢复口令保存在本机 `%USERPROFILE%\.yoai\secrets-backup-passphrase.txt`，请尽快转入密码管理器并保留离线副本，不要提交到任何仓库。
  - 注意：`secrets-backup-passphrase.txt` 是上述备份加密文件的 AES 恢复口令，**不是** minisign 私钥本身的密码；把它填给 `TAURI_SIGNING_PRIVATE_KEY_PASSWORD` 会报 `Wrong password for that key`（实测空密码 `""` 才是本机私钥的正确密码）。
- 恢复方法见该私有仓库的 `README.md`（克隆后运行 `.\secrets.ps1 unprotect -In .\keys\updater.key.enc -Out .\updater.key`）。
- **私钥丢失后旧版本将无法信任新更新**；请同时保留离线备份。
- 公钥写在 `apps/desktop-tauri/src-tauri/tauri.conf.json` 的 `plugins.updater.pubkey`。
- `build-release.ps1` 默认读取 `%USERPROFILE%\.yoai\updater.key` 的**文本内容**写入 `TAURI_SIGNING_PRIVATE_KEY`，并用 .NET API 显式写入空字符串 `TAURI_SIGNING_PRIVATE_KEY_PASSWORD=""`。
  - **为什么必须显式写 `""`**：Tauri 只在 `TAURI_SIGNING_PRIVATE_KEY_PASSWORD` 变量**存在**（含空串）时直接拿它解密；变量不存在时会走交互读取 stdin（日志出现 `expect a prompt for password`）。stdin 立即 EOF 时才碰巧按空密码成功；stdin 被 npm 管道挂住时（如 NSIS+MSI 双包后台构建）会**永久卡死**。
  - 切勿把 `TAURI_SIGNING_PRIVATE_KEY` 设为文件路径后跑后台/隐藏窗口构建。
  - 若将来主动换成带密码的加密私钥，请同时设置 `TAURI_SIGNING_PRIVATE_KEY_PASSWORD`（或 `TAURI_SIGNING_PRIVATE_KEY_PASSWORD_FILE` 指向只存口令的文件），脚本会自动加载；也可以显式覆盖 `TAURI_SIGNING_PRIVATE_KEY`。
  - 构建前会自动把当前 `src/yoai`（以及可定位到的 `yai_core` 源码）同步进安装包内置 Python 的 `site-packages`，避免安装版使用旧源码快照。

## 发布新版本

1. 升级版本号：

   ```powershell
   cd apps\desktop-tauri
   .\scripts\bump-version.ps1 -Version 0.1.2
   ```

2. 提交改动并确保工作区干净。
3. 构建并发布（会生成 NSIS/MSI、`.sig`、`latest.json`、`SHA256SUMS.txt`，创建 `v0.1.2` tag 和 GitHub Release）：

   ```powershell
   .\scripts\publish-release.ps1 -Notes "本次更新内容"
   ```

   `publish-release.ps1` 默认要求 `gh` 已登录，会先推送 `vX.Y.Z` tag，再上传资产，并把该版本设为 latest。`latest.json` 同时包含 `windows-x86_64`、`windows-x86_64-nsis`、`windows-x86_64-msi` 三个键。

## 更新失败自动回滚（update_guard）

新版本来不及自证健康就崩溃/白屏时，用户会被卡在打不开的版本上。桌面端内置「更新守卫」自动兜底：

- 前端点击更新、安装前调用 `update_guard_prepare`，在数据目录 `update_guard.json` 写入 `pending`（从哪个版本升到哪个版本、启动尝试次数）。下载/安装失败会调用 `update_guard_cancel` 撤销。
- 新版本启动后，Rust 侧起看门狗等待 Python runtime 通过 stdio 吐出 `{"type":"ready"}`（即新前端已完成 hello 握手）。默认 60 秒内就绪即视为健康：清掉 pending，`last_update.result=healthy`。可用 `YOAI_UPDATE_HEALTH_TIMEOUT_S` 调整等待秒数。
- 超时仍未就绪，或新版本连续启动超过 2 次都没有 ready（进程秒退也计入），自动回滚：
  1. 从 GitHub Release 下载旧版本 `YoAi_{from}_x64-setup.exe` 及同名 `.sig`；
  2. 用 `tauri.conf.json` 里 updater 的 minisign 公钥验签（与自动更新同一把信任根），验签不过拒绝安装；
  3. 以 `/P /UPDATE /R` 拉起旧版本 NSIS 安装器并退出当前进程，装完自动重启回旧版本。
- 回滚结果写入 `last_update`；下次启动 runtime 就绪后，用错误横幅提示一次（`type=error, stage=startup`：「上次自动更新到 vX 未能正常启动，已自动回滚到 vY」）。回滚本身失败也会明确提示原因。
- 仅 Windows NSIS 安装版支持自动回滚；便携版（`dist\YoAi.exe`）不会走安装器。`update_guard_state` 命令可只读查询当前状态，`update_guard.rs` 内含状态机单测（`cargo test update_guard`）。

## 本地验证

- 用上一版本运行应用，打开“设置 → 关于 → 检查更新”，应出现新版本横幅/按钮。
- 点击更新后观察下载进度、NSIS 安装进度和自动重启后的版本号。
- 回滚演练：安装新版前把 `YOAI_UPDATE_HEALTH_TIMEOUT_S` 设小（如 `5`）并在更新后人为让 runtime 起不来，确认自动降到旧版本并出现提示横幅。