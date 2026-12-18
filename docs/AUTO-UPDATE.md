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

- 私钥默认位于 `%USERPROFILE%\.yoai\updater.key`（不进主仓库、不要提交）。
- 已建立私有备份仓库 `Gi-Tuu/YoAi-secrets`：里面只保存加密文件 `keys/updater.key.enc`（AES-256-CBC + HMAC-SHA256，PBKDF2 600k 次），不含明文私钥。恢复口令保存在本机 `%USERPROFILE%\.yoai\secrets-backup-passphrase.txt`，请尽快转入密码管理器并保留离线副本，不要提交到任何仓库。
- 恢复方法见该私有仓库的 `README.md`（克隆后运行 `.\secrets.ps1 unprotect -In .\keys\updater.key.enc -Out .\updater.key`）。
- **私钥丢失后旧版本将无法信任新更新**；请同时保留离线备份。
- 公钥写在 `apps/desktop-tauri/src-tauri/tauri.conf.json` 的 `plugins.updater.pubkey`。
- `build-release.ps1` 默认读取 `%USERPROFILE%\.yoai\updater.key`；也可以显式设置 `TAURI_SIGNING_PRIVATE_KEY`（路径或密钥内容）和可选的 `TAURI_SIGNING_PRIVATE_KEY_PASSWORD`。构建前会自动把当前 `src/yoai`（以及可定位到的 `yai_core` 源码）同步进安装包内置 Python 的 `site-packages`，避免安装版使用旧源码快照。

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

## 本地验证

- 用上一版本运行应用，打开“设置 → 关于 → 检查更新”，应出现新版本横幅/按钮。
- 点击更新后观察下载进度、NSIS 安装进度和自动重启后的版本号。