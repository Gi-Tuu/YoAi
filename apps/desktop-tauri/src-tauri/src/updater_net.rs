//! 生产级自动更新网络策略：
//! GitHub 更新服务器在部分网络下只能走代理、在另一部分网络下代理反而抖动。
//! 这里在系统代理与直连之间自动回退，同时保留 tauri-plugin-updater 的
//! manifest 校验、minisign 签名校验与安装流程，避免另起一套不受信的下载实现。

use std::sync::Mutex;
use std::time::Duration;

use serde::Serialize;
use tauri::{AppHandle, Emitter, State};
use tauri_plugin_updater::{Update, UpdaterExt};

const CHECK_TIMEOUT_MS: u64 = 8_000;
const CHECK_ROUNDS: u32 = 2;
const DOWNLOAD_TIMEOUT_MS: u64 = 900_000;
const PROGRESS_EVENT: &str = "updater://progress";

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Strategy {
    System,
    Direct,
}

impl Strategy {
    fn label(self) -> &'static str {
        match self {
            Self::System => "系统代理",
            Self::Direct => "直连",
        }
    }

    fn opposite(self) -> Self {
        match self {
            Self::System => Self::Direct,
            Self::Direct => Self::System,
        }
    }
}

struct StoredUpdate {
    update: Update,
    strategy: Strategy,
}

pub struct UpdaterSession(Mutex<Option<StoredUpdate>>);

impl UpdaterSession {
    pub fn new() -> Self {
        Self(Mutex::new(None))
    }
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct UpdateMetadata {
    current_version: String,
    version: String,
    date_unix: Option<i64>,
    body: Option<String>,
}

#[derive(Debug, Clone, Serialize)]
struct ProgressPayload {
    phase: &'static str,
    percent: Option<u32>,
    received: Option<u64>,
    total: Option<u64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    ticket: Option<u32>,
}

fn emit_progress(
    app: &AppHandle,
    phase: &'static str,
    percent: Option<u32>,
    received: Option<u64>,
    total: Option<u64>,
) {
    let _ = app.emit(
        PROGRESS_EVENT,
        ProgressPayload {
            phase,
            percent,
            received,
            total,
            ticket: None,
        },
    );
}

// Never block the webview thread or make installation depend on a renderer.
static FINALE: Mutex<Option<(u32, std::sync::mpsc::Sender<()>)>> = Mutex::new(None);

#[tauri::command]
pub fn updater_scene_done(ticket: u32) {
    if let Ok(mut slot) = FINALE.lock() {
        if slot.as_ref().map(|(id, _)| *id) == Some(ticket) {
            if let Some((_, sender)) = slot.take() {
                let _ = sender.send(());
            }
        }
    }
}

async fn verified_finale(app: &AppHandle) {
    use std::sync::atomic::{AtomicU32, Ordering};
    static NEXT: AtomicU32 = AtomicU32::new(1);
    let ticket = NEXT.fetch_add(1, Ordering::Relaxed);
    let (tx, rx) = std::sync::mpsc::channel();
    if let Ok(mut slot) = FINALE.lock() {
        *slot = Some((ticket, tx));
    }
    if app.emit(PROGRESS_EVENT, ProgressPayload {
        phase: "installing", percent: Some(100), received: None, total: None,
        ticket: Some(ticket),
    }).is_ok() {
        let _ = tauri::async_runtime::spawn_blocking(move || {
            let _ = rx.recv_timeout(Duration::from_millis(2400));
        }).await;
    }
    updater_scene_done(ticket);
}

fn strategy_order(preferred: Option<Strategy>) -> [Strategy; 2] {
    let primary = preferred.unwrap_or(Strategy::System);
    [primary, primary.opposite()]
}

async fn check_once(
    app: &AppHandle,
    strategy: Strategy,
    timeout_ms: u64,
) -> Result<Option<Update>, String> {
    let mut builder = app
        .updater_builder()
        .timeout(Duration::from_millis(timeout_ms));
    if strategy == Strategy::Direct {
        builder = builder.no_proxy();
    }
    let updater = builder.build().map_err(|err| err.to_string())?;
    updater.check().await.map_err(|err| err.to_string())
}

/// 依次尝试系统代理与直连；任一条链路返回有效结果就结束。
/// `Ok(None)` 表示服务器明确告知当前已是最新版本。
async fn find_update(
    app: &AppHandle,
    timeout_ms: u64,
    preferred: Option<Strategy>,
) -> Result<Option<(Update, Strategy)>, String> {
    let order = strategy_order(preferred);
    let mut errors = Vec::new();

    for round in 1..=CHECK_ROUNDS {
        for strategy in order {
            match check_once(app, strategy, timeout_ms).await {
                Ok(Some(update)) => return Ok(Some((update, strategy))),
                Ok(None) => return Ok(None),
                Err(err) => errors.push(format!("第 {round} 轮 {}：{err}", strategy.label())),
            }
        }
    }

    Err(format!(
        "更新服务器连接失败（已自动尝试系统代理与直连）：{}",
        errors.join("；")
    ))
}

#[tauri::command]
pub async fn updater_check(
    app: AppHandle,
    timeout_ms: Option<u64>,
    state: State<'_, UpdaterSession>,
) -> Result<Option<UpdateMetadata>, String> {
    let timeout = timeout_ms
        .unwrap_or(CHECK_TIMEOUT_MS)
        .clamp(3_000, 20_000);

    let found = find_update(&app, timeout, None).await?;
    let mut guard = state
        .0
        .lock()
        .map_err(|_| "更新会话状态异常".to_string())?;
    match found {
        Some((update, strategy)) => {
            let meta = UpdateMetadata {
                current_version: update.current_version.clone(),
                version: update.version.clone(),
                date_unix: update.date.map(|date| date.unix_timestamp()),
                body: update.body.clone(),
            };
            *guard = Some(StoredUpdate { update, strategy });
            Ok(Some(meta))
        }
        None => {
            *guard = None;
            Ok(None)
        }
    }
}

async fn download_and_install_with(
    app: &AppHandle,
    update: &Update,
) -> Result<(), String> {
    let mut candidate = update.clone();
    candidate.timeout = Some(Duration::from_millis(DOWNLOAD_TIMEOUT_MS));
    candidate = candidate.restart_after_install(true);

    let mut started = false;
    let mut total: Option<u64> = None;
    let mut received: u64 = 0;
    let progress_app = app.clone();

    let bytes = candidate
        .download(
            move |chunk_len, content_length| {
                if !started {
                    started = true;
                    total = content_length;
                    emit_progress(&progress_app, "downloading", Some(0), Some(0), total);
                }
                received = received.saturating_add(chunk_len as u64);
                let percent = total.map(|size| {
                    if size == 0 {
                        0
                    } else {
                        // 留 1% 给验签和启动安装器
                        ((received.min(size) as f64 / size as f64) * 99.0).round() as u32
                    }
                });
                emit_progress(
                    &progress_app,
                    "downloading",
                    percent,
                    Some(received),
                    total,
                );
            },
            || {},
        )
        .await
        .map_err(|err| format!("下载或验签失败：{err}"))?;

    verified_finale(app).await;

    // 安装器会覆盖安装目录下的随包 Python。先停掉 runtime / 私人工作台并关闭
    // Job Object，确保没有子进程还锁着资源文件，再交给插件安装并退出当前进程。
    crate::shutdown_children_for_update(app);

    candidate
        .install(bytes)
        .map_err(|err| format!("启动安装器失败：{err}"))
}

/// 下载并安装最近一次 check 命中的更新；若当前链路下载失败，自动重新检查并换链路重试。
#[tauri::command]
pub async fn updater_download_and_install(
    app: AppHandle,
    state: State<'_, UpdaterSession>,
) -> Result<(), String> {
    let stored = state
        .0
        .lock()
        .map_err(|_| "更新会话状态异常".to_string())?
        .take();

    let (first_update, first_strategy) = match stored {
        Some(stored) => (stored.update, stored.strategy),
        None => match find_update(&app, CHECK_TIMEOUT_MS, None).await? {
            Some(found) => found,
            None => return Err("当前已经是最新版本".to_string()),
        },
    };

    let mut errors = Vec::new();
    match download_and_install_with(&app, &first_update).await {
        Ok(()) => return Ok(()),
        Err(err) => errors.push(format!("{}链路：{err}", first_strategy.label())),
    }

    // 当前链路下载失败：重新获取 manifest，并优先走另一条链路。
    let mut preferred = first_strategy.opposite();
    for attempt in 1..=2 {
        let found = match find_update(&app, CHECK_TIMEOUT_MS, Some(preferred)).await {
            Ok(Some(found)) => found,
            Ok(None) => return Err("当前已经是最新版本".to_string()),
            Err(err) => {
                errors.push(format!("第 {attempt} 次切换链路检查失败：{err}"));
                preferred = preferred.opposite();
                continue;
            }
        };
        let (update, strategy) = found;
        match download_and_install_with(&app, &update).await {
            Ok(()) => return Ok(()),
            Err(err) => {
                errors.push(format!(
                    "第 {attempt} 次切换{}链路下载失败：{err}",
                    strategy.label()
                ));
                preferred = strategy.opposite();
            }
        }
    }

    Err(format!(
        "更新下载失败（已自动切换系统代理与直连）：{}",
        errors.join("；")
    ))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn default_strategy_order_prefers_system_then_direct() {
        assert_eq!(
            strategy_order(None),
            [Strategy::System, Strategy::Direct]
        );
    }

    #[test]
    fn preferred_strategy_swaps_fallback_first() {
        assert_eq!(
            strategy_order(Some(Strategy::Direct)),
            [Strategy::Direct, Strategy::System]
        );
        assert_eq!(
            strategy_order(Some(Strategy::System)),
            [Strategy::System, Strategy::Direct]
        );
    }

    #[test]
    fn opposite_strategy_is_symmetric() {
        assert_eq!(Strategy::System.opposite(), Strategy::Direct);
        assert_eq!(Strategy::Direct.opposite(), Strategy::System);
    }
}
#[cfg(test)]
mod scene_tests {
    use super::*;

    #[test]
    fn only_current_ticket_releases_the_installer() {
        let (tx, rx) = std::sync::mpsc::channel();
        *FINALE.lock().unwrap() = Some((17, tx));
        updater_scene_done(16);
        assert!(rx.try_recv().is_err());
        updater_scene_done(17);
        assert!(rx.try_recv().is_ok());
        updater_scene_done(17);
        assert!(FINALE.lock().unwrap().is_none());
    }
}
