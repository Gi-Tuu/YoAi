//! 自动更新回滚守卫（生产级兜底）：
//!
//! 自动更新（Tauri updater + NSIS）把新版本装上后，如果新版本启动即崩溃、前端白屏或
//! Python runtime 起不来，用户会被卡在一个打不开的版本上。这里做**健康确认 + 自动回滚**：
//!
//! 1. 前端点击更新、真正安装前调用 [`update_guard_prepare`]：写 `pending`
//!    （from_version / to_version / started_at / attempts=0）到 `<数据目录>/update_guard.json`。
//! 2. 新版本启动时 [`on_startup`] 读取状态：有 pending 就 `attempts += 1`；
//!    - `attempts` 超过 `MAX_ATTEMPTS` → 认定连续启动失败，立即回滚；
//!    - 否则起看门狗线程，等 runtime 通过 stdio 吐出 `{"type":"ready",...}`
//!      （前端已经握手成功）→ [`mark_healthy`]。限定时间内没等到 → 自动回滚。
//!    注：只要 runtime 一直起不来（前端崩、协议不兼容、进程秒退），ready 就永远不出现；
//!    进程直接闪退则下次启动 attempts 继续累加，最终由上面的分支兜底。
//! 3. [`mark_healthy`] 在当前版本 == `to_version` 时清掉 pending、记 `last_update.result=healthy`；
//!    若当前版本还是旧的（安装没生效），只清 pending，不误报成功。
//! 4. 回滚（仅 Windows NSIS 安装版）：从 GitHub Release 下载旧版本安装包
//!    `YoAi_{from}_x64-setup.exe` 和同名 `.sig`，用 `tauri.conf.json` 里的 updater 公钥做
//!    minisign 签名校验（与自动更新同一把信任根），校验通过才以 `/P /UPDATE /R`
//!    拉起旧版安装器并退出本进程。结果写入 `last_update`；下次启动 runtime ready 后
//!    通过 `runtime://message`（type=error, stage=startup）提示用户一次。
//!
//! 纯状态迁移（[`plan_on_startup`]、[`rollback_urls`]、[`verify_installer`]）不碰 IO，可单测。

use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Mutex;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use serde::{Deserialize, Serialize};
use serde_json::json;
use tauri::Emitter;

/// 新版本启动后等待 runtime `ready` 的最长时间（秒）；环境变量可调（测试/慢机器用）。
pub const DEFAULT_HEALTH_TIMEOUT_S: u64 = 60;
/// 新版本连续启动仍未就绪的最大尝试次数：超过（第 MAX_ATTEMPTS+1 次启动）立即回滚。
pub const MAX_ATTEMPTS: u32 = 2;
/// GitHub Release 下载前缀（与发布流程 publish-release.ps1 的 tag/资产命名一致）。
pub const RELEASES_BASE: &str = "https://github.com/Gi-Tuu/YoAi/releases/download";

static STATE_LOCK: Mutex<()> = Mutex::new(());
static HEALTHY: AtomicBool = AtomicBool::new(false);
static ARRIVAL: Mutex<Option<String>> = Mutex::new(None);

fn arrival_matches(pending: &Pending, current: &str, already_ready: bool) -> bool {
    !already_ready && pending.to_version == current && pending.from_version != current
}

/// Only the process that actually reached ready on the target version may play it.
#[tauri::command]
pub fn take_update_arrival() -> Option<String> {
    ARRIVAL.lock().ok()?.take()
}

static STARTUP_NOTICE: Mutex<Option<String>> = Mutex::new(None);

#[derive(Debug, Clone, Serialize, Deserialize, Default, PartialEq)]
pub struct Pending {
    #[serde(default)]
    pub from_version: String,
    #[serde(default)]
    pub to_version: String,
    #[serde(default)]
    pub started_at: u64,
    #[serde(default)]
    pub attempts: u32,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default, PartialEq)]
pub struct LastUpdate {
    /// healthy / rolled_back / rollback_failed
    #[serde(default)]
    pub result: String,
    #[serde(default)]
    pub from: String,
    #[serde(default)]
    pub to: String,
    #[serde(default)]
    pub at: u64,
    #[serde(default)]
    pub message: String,
    #[serde(default)]
    pub notified: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default, PartialEq)]
pub struct GuardState {
    #[serde(default)]
    pub pending: Option<Pending>,
    #[serde(default)]
    pub last_update: Option<LastUpdate>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum StartupPlan {
    /// 没有待验证的更新。
    None,
    /// 有 pending：启动看门狗，等 runtime ready。
    Watch,
    /// 连续启动失败次数超限：立即回滚。
    RollbackNow,
}

fn now_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis() as u64)
        .unwrap_or(0)
}

fn health_timeout_s() -> u64 {
    std::env::var("YOAI_UPDATE_HEALTH_TIMEOUT_S")
        .ok()
        .and_then(|v| v.trim().parse::<u64>().ok())
        .filter(|v| *v >= 1)
        .unwrap_or(DEFAULT_HEALTH_TIMEOUT_S)
}

fn lock_state() -> std::sync::MutexGuard<'static, ()> {
    STATE_LOCK.lock().unwrap_or_else(|e| e.into_inner())
}

fn state_path(data_dir: &Path) -> PathBuf {
    data_dir.join("update_guard.json")
}

pub fn parse_state(text: &str) -> GuardState {
    serde_json::from_str(text).unwrap_or_default()
}

fn read_state(path: &Path) -> GuardState {
    std::fs::read_to_string(path)
        .map(|t| parse_state(&t))
        .unwrap_or_default()
}

fn write_state(path: &Path, state: &GuardState) {
    if let Some(parent) = path.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    if let Ok(text) = serde_json::to_string_pretty(state) {
        let tmp = path.with_extension("json.tmp");
        if std::fs::write(&tmp, text).is_ok() {
            let _ = std::fs::rename(&tmp, path);
        }
    }
}

/// 启动时的状态迁移（纯函数）：有待验证更新则累加 attempts，超限要求立即回滚。
pub fn plan_on_startup(state: &mut GuardState) -> StartupPlan {
    let Some(pending) = state.pending.as_mut() else {
        return StartupPlan::None;
    };
    pending.attempts = pending.attempts.saturating_add(1);
    if pending.attempts > MAX_ATTEMPTS {
        StartupPlan::RollbackNow
    } else {
        StartupPlan::Watch
    }
}

/// 版本号只允许数字和点（防 URL 注入/拼错）；允许 4 段。
pub fn is_valid_version(version: &str) -> bool {
    !version.is_empty()
        && version.len() <= 32
        && version.chars().all(|c| c.is_ascii_digit() || c == '.')
        && version.chars().any(|c| c.is_ascii_digit())
        && !version.starts_with('.')
        && !version.ends_with('.')
        && !version.contains("..")
}

/// 旧版本安装包与签名资产的下载地址（GitHub Release 固定命名，见 publish-release.ps1）。
pub fn rollback_urls(from_version: &str) -> Option<(String, String)> {
    if !is_valid_version(from_version) {
        return None;
    }
    let exe = format!("{RELEASES_BASE}/v{from_version}/YoAi_{from_version}_x64-setup.exe");
    let sig = format!("{exe}.sig");
    Some((exe, sig))
}

/// 用 minisign 公钥校验安装包签名（公钥与签名都是 tauri updater 那套 base64 文本）。
pub fn verify_installer(bytes: &[u8], signature_b64: &str, pubkey_b64: &str) -> Result<(), String> {
    use base64::Engine;
    let engine = base64::engine::general_purpose::STANDARD;
    let pubkey_decoded = engine
        .decode(pubkey_b64.trim())
        .map_err(|e| format!("公钥 base64 解码失败：{e}"))?;
    let pubkey_text = String::from_utf8(pubkey_decoded).map_err(|e| format!("公钥不是 UTF-8：{e}"))?;
    let public_key =
        minisign_verify::PublicKey::decode(&pubkey_text).map_err(|e| format!("公钥解析失败：{e}"))?;
    let sig_decoded = engine
        .decode(signature_b64.trim())
        .map_err(|e| format!("签名 base64 解码失败：{e}"))?;
    let sig_text = String::from_utf8(sig_decoded).map_err(|e| format!("签名不是 UTF-8：{e}"))?;
    let signature =
        minisign_verify::Signature::decode(&sig_text).map_err(|e| format!("签名解析失败：{e}"))?;
    public_key
        .verify(bytes, &signature, true)
        .map_err(|e| format!("安装包签名校验失败（拒绝安装）：{e}"))
}

fn updater_pubkey(app: &tauri::AppHandle) -> Option<String> {
    app.config()
        .plugins
        .0
        .get("updater")
        .and_then(|v| v.get("pubkey"))
        .and_then(|v| v.as_str())
        .map(str::to_string)
}

/// 取出上次回滚结果的一次性提示（若有），标记已提示并落盘。
fn take_notice(state: &mut GuardState, current_version: &str) -> Option<String> {
    let last = state.last_update.as_mut()?;
    if last.notified || last.result.is_empty() || last.result == "healthy" {
        return None;
    }
    last.notified = true;
    let msg = match last.result.as_str() {
        "rolled_back" => format!(
            "上次自动更新到 v{} 未能正常启动，已自动回滚到 v{}。",
            last.to, current_version
        ),
        "rollback_failed" => format!(
            "上次自动更新到 v{} 未能正常启动，自动回滚也失败了（{}）。当前仍在 v{}，请在 设置 → 关于 重新检查更新或手动重装。",
            last.to, last.message, current_version
        ),
        other => format!("上次自动更新结果：{}。", other),
    };
    Some(msg)
}

/// 应用启动时调用（setup 内、spawn_runtime 之前）。返回是否应继续启动 runtime。
pub fn on_startup(app: &tauri::AppHandle) -> bool {
    let data_dir = crate::resolve_data_dir(app);
    let path = state_path(&data_dir);
    let current_version = app.package_info().version.to_string();
    let (plan, notice) = {
        let _guard = lock_state();
        let mut state = read_state(&path);
        let notice = take_notice(&mut state, &current_version);
        let plan = plan_on_startup(&mut state);
        if plan != StartupPlan::None || notice.is_some() {
            write_state(&path, &state);
        }
        (plan, notice)
    };
    if let Some(msg) = notice {
        if let Ok(mut slot) = STARTUP_NOTICE.lock() {
            *slot = Some(msg);
        }
    }
    match plan {
        StartupPlan::None => true,
        StartupPlan::Watch => {
            let app = app.clone();
            let path = path.clone();
            std::thread::spawn(move || {
                let timeout = Duration::from_secs(health_timeout_s());
                let started = Instant::now();
                while started.elapsed() < timeout {
                    if HEALTHY.load(Ordering::SeqCst) {
                        return;
                    }
                    std::thread::sleep(Duration::from_millis(200));
                }
                if HEALTHY.load(Ordering::SeqCst) {
                    return;
                }
                let still_pending = {
                    let _guard = lock_state();
                    read_state(&path).pending.is_some()
                };
                if still_pending {
                    perform_rollback(&app, "新版本启动后未能在限定时间内就绪");
                }
            });
            true
        }
        StartupPlan::RollbackNow => {
            let app = app.clone();
            std::thread::spawn(move || {
                perform_rollback(&app, "更新后连续启动失败");
            });
            false
        }
    }
}

/// runtime 吐出 `{"type":"ready"}`（前端 hello 握手成功）时由 stdout 读线程调用。
pub fn mark_healthy(app: &tauri::AppHandle) -> bool {
    let data_dir = crate::resolve_data_dir(app);
    let path = state_path(&data_dir);
    let current_version = app.package_info().version.to_string();
    let was_healthy;
    {
        // 与 perform_rollback / finish_rollback 共用同一把锁：健康确认与回滚判定互斥，
        // 不会出现「runtime 刚就绪、回滚却已把安装器拉起来」的竞态。
        let _guard = lock_state();
        was_healthy = HEALTHY.swap(true, Ordering::SeqCst);
        let mut state = read_state(&path);
        if let Some(pending) = state.pending.clone() {
            state.pending = None;
            if pending.to_version == current_version {
                if arrival_matches(&pending, &current_version, was_healthy) {
                    if let Ok(mut arrival) = ARRIVAL.lock() {
                        *arrival = Some(current_version.clone());
                    }
                }
                state.last_update = Some(LastUpdate {
                    result: "healthy".into(),
                    from: pending.from_version,
                    to: pending.to_version,
                    at: now_ms(),
                    message: String::new(),
                    notified: true,
                });
            }
            write_state(&path, &state);
        }
    }
    if !was_healthy {
        if let Ok(mut slot) = STARTUP_NOTICE.lock() {
            if let Some(msg) = slot.take() {
                let _ = app.emit(
                    "runtime://message",
                    json!({"v": 1, "type": "error", "stage": "startup", "message": msg}),
                );
            }
        }
    }
    true
}

fn download_rollback_installer(
    app: &tauri::AppHandle,
    from_version: &str,
    data_dir: &Path,
) -> Result<PathBuf, String> {
    let (exe_url, sig_url) =
        rollback_urls(from_version).ok_or_else(|| format!("旧版本号不合法：{from_version}"))?;
    let pubkey = updater_pubkey(app).ok_or_else(|| "未找到 updater 公钥".to_string())?;
    let (exe_bytes, sig_text) = tauri::async_runtime::block_on(async move {
        // 与 tauri-plugin-updater 相同的 rustls 默认 provider 初始化方式。
        #[allow(deprecated)]
        if rustls::crypto::CryptoProvider::get_default().is_none() {
            let _ = rustls::crypto::ring::default_provider().install_default();
        }
        let client = reqwest::Client::builder()
            .user_agent("YoAi-update-guard")
            .timeout(Duration::from_secs(600))
            .build()?;
        let exe = client
            .get(&exe_url)
            .send()
            .await?
            .error_for_status()?
            .bytes()
            .await?;
        let sig = client
            .get(&sig_url)
            .send()
            .await?
            .error_for_status()?
            .text()
            .await?;
        Ok::<_, reqwest::Error>((exe, sig))
    })
    .map_err(|e| format!("下载旧版本安装包失败：{e}"))?;
    verify_installer(&exe_bytes, sig_text.trim(), &pubkey)?;
    let dir = data_dir.join("updates");
    std::fs::create_dir_all(&dir).map_err(|e| format!("创建目录失败：{e}"))?;
    let file = dir.join(format!("YoAi_{from_version}_x64-setup.exe"));
    std::fs::write(&file, &exe_bytes).map_err(|e| format!("写入安装包失败：{e}"))?;
    Ok(file)
}

fn finish_rollback(
    app: &tauri::AppHandle,
    pending: &Pending,
    result: Result<PathBuf, String>,
    reason: &str,
) -> Option<PathBuf> {
    let data_dir = crate::resolve_data_dir(app);
    let path = state_path(&data_dir);
    let _guard = lock_state();
    let mut state = read_state(&path);
    // 下载耗时可能很长：这期间 runtime 若已就绪（mark_healthy 抢到锁并清了 pending），放弃回滚。
    if HEALTHY.load(Ordering::SeqCst) || state.pending.is_none() {
        return None;
    }
    state.pending = None;
    let out = match result {
        Ok(installer) => {
            state.last_update = Some(LastUpdate {
                result: "rolled_back".into(),
                from: pending.from_version.clone(),
                to: pending.to_version.clone(),
                at: now_ms(),
                message: reason.to_string(),
                notified: false,
            });
            Some(installer)
        }
        Err(err) => {
            state.last_update = Some(LastUpdate {
                result: "rollback_failed".into(),
                from: pending.from_version.clone(),
                to: pending.to_version.clone(),
                at: now_ms(),
                message: err,
                notified: false,
            });
            None
        }
    };
    write_state(&path, &state);
    out
}

/// 下载 → 验签 → 拉起旧版本安装器（/P 被动进度 /UPDATE /R 装完重启）→ 退出本进程。
fn perform_rollback(app: &tauri::AppHandle, reason: &str) {
    let data_dir = crate::resolve_data_dir(app);
    let path = state_path(&data_dir);
    let pending = {
        let _guard = lock_state();
        if HEALTHY.load(Ordering::SeqCst) {
            return;
        }
        match read_state(&path).pending.clone() {
            Some(p) => p,
            None => return,
        }
    };

    #[cfg(not(windows))]
    {
        let _ = app;
        let _ = reason;
        let _ = finish_rollback(app, &pending, Err("自动回滚仅支持 Windows NSIS 安装版".into()), reason);
        return;
    }

    #[cfg(windows)]
    {
        if !is_valid_version(&pending.from_version) {
            let _ = finish_rollback(
                app,
                &pending,
                Err(format!("旧版本号不合法：{}", pending.from_version)),
                reason,
            );
            return;
        }
        let prepared = download_rollback_installer(app, &pending.from_version, &data_dir);
        // 下载期间若已健康，finish_rollback 会返回 None，不安装。
        let installer = match finish_rollback(app, &pending, prepared, reason) {
            Some(path) => path,
            None => return,
        };
        match std::process::Command::new(&installer)
            .args(["/P", "/UPDATE", "/R"])
            .spawn()
        {
            Ok(_) => {
                // 与 tauri-plugin-updater 一致：安装器接管后立即退出，让旧版本安装器替换文件。
                std::thread::sleep(Duration::from_millis(300));
                std::process::exit(0);
            }
            Err(err) => {
                // 安装器没能拉起：更新状态为回滚失败（保留已写好的 state 供下次启动提示）。
                let _guard = lock_state();
                let mut state = read_state(&path);
                state.last_update = Some(LastUpdate {
                    result: "rollback_failed".into(),
                    from: pending.from_version.clone(),
                    to: pending.to_version.clone(),
                    at: now_ms(),
                    message: format!("拉起旧版本安装器失败：{err}"),
                    notified: false,
                });
                write_state(&path, &state);
            }
        }
    }
}

// ---------------------------------------------------------------------------
// Tauri commands（前端 updater.ts 调用）
// ---------------------------------------------------------------------------

/// 更新安装前登记 pending（记录从哪个版本升到哪个版本）。
#[tauri::command]
pub fn update_guard_prepare(
    app: tauri::AppHandle,
    from_version: String,
    to_version: String,
) -> Result<(), String> {
    let _guard = lock_state();
    let path = state_path(&crate::resolve_data_dir(&app));
    let mut state = read_state(&path);
    state.pending = Some(Pending {
        from_version,
        to_version,
        started_at: now_ms(),
        attempts: 0,
    });
    write_state(&path, &state);
    Ok(())
}

/// 下载/安装失败时撤销 pending（更新并未发生）。
#[tauri::command]
pub fn update_guard_cancel(app: tauri::AppHandle) -> Result<(), String> {
    let _guard = lock_state();
    let path = state_path(&crate::resolve_data_dir(&app));
    let mut state = read_state(&path);
    if state.pending.take().is_some() {
        write_state(&path, &state);
    }
    Ok(())
}

/// 只读查询：给诊断/设置页展示当前更新守卫状态。
#[tauri::command]
pub fn update_guard_state(app: tauri::AppHandle) -> serde_json::Value {
    let _guard = lock_state();
    let state = read_state(&state_path(&crate::resolve_data_dir(&app)));
    serde_json::to_value(state).unwrap_or(serde_json::Value::Null)
}

#[cfg(test)]
mod tests {
    #[test]
    fn arrival_only_once_for_target_version() {
        let pending = Pending { from_version: "1.0".into(), to_version: "1.1".into(), ..Default::default() };
        assert!(!arrival_matches(&pending, "1.0", false));
        assert!(!arrival_matches(&pending, "1.1", true));
        assert!(arrival_matches(&pending, "1.1", false));
        *ARRIVAL.lock().unwrap() = Some("1.1".into());
        assert_eq!(take_update_arrival().as_deref(), Some("1.1"));
        assert_eq!(take_update_arrival(), None);
    }

    use super::*;

    #[test]
    fn state_roundtrip_and_tolerant_parse() {
        let state = GuardState {
            pending: Some(Pending {
                from_version: "0.2.3".into(),
                to_version: "0.2.4".into(),
                started_at: 1,
                attempts: 0,
            }),
            last_update: None,
        };
        let text = serde_json::to_string(&state).unwrap();
        assert_eq!(parse_state(&text), state);
        assert_eq!(parse_state("not json"), GuardState::default());
        assert_eq!(parse_state("{}"), GuardState::default());
    }

    #[test]
    fn plan_accumulates_attempts_then_rolls_back() {
        let mut state = GuardState::default();
        assert_eq!(plan_on_startup(&mut state), StartupPlan::None);
        let mut state = GuardState {
            pending: Some(Pending { from_version: "0.2.3".into(), to_version: "0.2.4".into(), started_at: 0, attempts: 0 }),
            last_update: None,
        };
        assert_eq!(plan_on_startup(&mut state), StartupPlan::Watch);
        assert_eq!(state.pending.as_ref().unwrap().attempts, 1);
        assert_eq!(plan_on_startup(&mut state), StartupPlan::Watch);
        assert_eq!(plan_on_startup(&mut state), StartupPlan::RollbackNow);
        assert_eq!(state.pending.as_ref().unwrap().attempts, 3);
    }

    #[test]
    fn rollback_urls_validate_version() {
        let (exe, sig) = rollback_urls("0.2.3").unwrap();
        assert_eq!(exe, "https://github.com/Gi-Tuu/YoAi/releases/download/v0.2.3/YoAi_0.2.3_x64-setup.exe");
        assert_eq!(sig, format!("{exe}.sig"));
        assert!(rollback_urls("../evil").is_none());
        assert!(rollback_urls("").is_none());
        assert!(rollback_urls("0.2.3?x=1").is_none());
        assert!(rollback_urls("v0.2.3").is_none());
    }

    #[test]
    fn verify_installer_rejects_garbage() {
        // tauri.conf.json 里的真实公钥（测试只验证解码/拒绝路径）
        let pubkey = "dW50cnVzdGVkIGNvbW1lbnQ6IG1pbmlzaWduIHB1YmxpYyBrZXk6IDVCNjA0MkI5NEU4OTU4QTYKUldTbVdJbE91VUpnVzU1VHVZVkNJWkpVSHFRWVphU1Z2MlNCaDRRM2Y1Y1FxeWtYR21YOGVzNkQK";
        assert!(verify_installer(b"not an installer", "not-base64!!!", pubkey).is_err());
        assert!(verify_installer(b"not an installer", "", pubkey).is_err());
        assert!(verify_installer(b"x", "AAAA", "!!!").is_err());
    }

    #[test]
    fn notice_is_shown_once() {
        let mut state = GuardState {
            pending: None,
            last_update: Some(LastUpdate {
                result: "rolled_back".into(),
                from: "0.2.3".into(),
                to: "0.2.4".into(),
                at: 0,
                message: String::new(),
                notified: false,
            }),
        };
        let msg = take_notice(&mut state, "0.2.3").unwrap();
        assert!(msg.contains("0.2.4") && msg.contains("已自动回滚到 v0.2.3"));
        assert!(state.last_update.as_ref().unwrap().notified);
        assert!(take_notice(&mut state, "0.2.3").is_none());
    }
}