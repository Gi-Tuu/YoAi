//! YoAi Desktop Tauri 桥：管理 Python runtime 子进程，转发命令与事件。
//! 不碰 Agent Core 语义——只是 JSONL 管道 + 生命周期管理。

mod child_guard;
mod panels;
mod update_guard;
mod updater_net;
mod workbench;

use std::io::{BufRead, BufReader, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::atomic::{AtomicBool, AtomicU32, Ordering};
use std::sync::Mutex;
use std::time::{SystemTime, UNIX_EPOCH};

#[cfg(windows)]
use std::os::windows::process::CommandExt;

/// Windows：隐藏 Python 子进程的控制台窗口（CREATE_NO_WINDOW = 0x08000000）。
#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x08000000;

use tauri::{Emitter, Manager, State};

pub struct RuntimeState {
    child: Mutex<Option<Child>>,
    stdin: Mutex<Option<ChildStdin>>,
    guard: Mutex<Option<child_guard::ChildGuard>>,
}

impl RuntimeState {
    fn new() -> Self {
        Self {
            child: Mutex::new(None),
            stdin: Mutex::new(None),
            guard: Mutex::new(None),
        }
    }
}

/// 在 Tauri 资源目录中查找随包文件。
/// NSIS/MSI 安装后资源通常在 `<安装目录>/resources/...`，而开发态 `dist/` 直接在根，
/// 两种布局都要兼容。
pub(crate) fn find_resource(app: &tauri::AppHandle, parts: &[&str]) -> Option<PathBuf> {
    let dir = app.path().resource_dir().ok()?;
    for base in [dir.clone(), dir.join("resources")] {
        let mut candidate = base;
        for part in parts {
            candidate = candidate.join(part);
        }
        if candidate.exists() {
            return Some(candidate);
        }
    }
    None
}

/// 定位 Python runtime 脚本与解释器。
/// 开发模式：用配置/环境变量指定的 Python；打包模式：随包附带的嵌入式 Python。
fn runtime_paths(app: &tauri::AppHandle) -> (PathBuf, PathBuf) {
    let script = find_resource(app, &["runtime", "yoai_runtime.py"])
        .unwrap_or_else(|| dev_root().join("runtime").join("yoai_runtime.py"));
    let python = find_resource(app, &["python", "python.exe"])
        .or_else(|| std::env::var("YOAI_PYTHON").ok().map(PathBuf::from))
        .unwrap_or_else(|| PathBuf::from("python"));
    (python, script)
}

/// 开发模式：src-tauri/target/... → 工程根
fn dev_root() -> PathBuf {
    let here = std::env::current_dir().unwrap_or_default();
    for ancestor in here.ancestors() {
        if ancestor.join("runtime").join("yoai_runtime.py").exists() {
            return ancestor.to_path_buf();
        }
    }
    here
}

/// 叠加层目录（与 Python computer_agent._overlay_dir 约定一致）：
/// ① YOAI_DATA_DIR/overlay；② 打包态 resource/output/overlay；③ 源码态 仓库根/output/overlay。
fn resolve_overlay_dir(app: &tauri::AppHandle) -> PathBuf {
    if let Ok(env) = std::env::var("YOAI_DATA_DIR") {
        let trimmed = env.trim();
        if !trimmed.is_empty() {
            return PathBuf::from(trimmed).join("overlay");
        }
    }
    if let Some(out) = find_resource(app, &["output"]) {
        if out.is_dir() {
            return out.join("overlay");
        }
    }
    let dev = dev_root();
    if let Some(repo) = dev.parent().and_then(|p| p.parent()) {
        return repo.join("output").join("overlay");
    }
    dev.join("output").join("overlay")
}

/// 创建两个透明置顶叠加层窗：
/// - overlay-highlight：覆盖主屏、完全鼠标穿透，只画目标高亮环；
/// - overlay-bar：底部居中的任务状态条（含暂停/继续/停止按钮）。
/// 二者初始隐藏，由前端轮询 overlay_state.json 决定显隐。
fn create_overlay_windows(app: &tauri::AppHandle) {
    use tauri::{PhysicalPosition, PhysicalSize, Position, Size, WebviewUrl, WebviewWindowBuilder};

    let monitor = app.primary_monitor().ok().flatten();
    let (scale, mx, my, mw, mh) = match &monitor {
        Some(m) => {
            let s = m.size();
            let p = m.position();
            (m.scale_factor(), p.x as f64, p.y as f64, s.width as f64, s.height as f64)
        }
        None => (1.0, 0.0, 0.0, 1920.0, 1080.0),
    };

    // 高亮层：先按逻辑尺寸建窗，再用物理像素精确铺满主屏
    if let Ok(w) = WebviewWindowBuilder::new(
        app,
        "overlay-highlight",
        WebviewUrl::App("index.html?overlay=highlight".into()),
    )
    .title("YoAi Overlay Highlight")
    .inner_size(100.0, 100.0)
    .transparent(true)
    .decorations(false)
    .always_on_top(true)
    .skip_taskbar(true)
    .shadow(false)
    .resizable(false)
    .focused(false)
    .build()
    {
        let _ = w.set_position(Position::Physical(PhysicalPosition::new(mx as i32, my as i32)));
        let _ = w.set_size(Size::Physical(PhysicalSize::new(mw as u32, mh as u32)));
        let _ = w.set_ignore_cursor_events(true);
    }

    // 控制条：底部居中，440×64 逻辑像素
    let (bar_w, bar_h, gap) = (580.0_f64, 122.0_f64, 68.0_f64);
    let bx = (mw - bar_w * scale) / 2.0;
    let by = mh - (bar_h + gap) * scale;
    // 控制条常驻透明窗（无任务时页面为空，且鼠标穿透），避免 show() 抢焦点
    if let Ok(w) = WebviewWindowBuilder::new(
        app,
        "overlay-bar",
        WebviewUrl::App("index.html?overlay=bar".into()),
    )
    .title("YoAi Overlay Bar")
    .inner_size(bar_w, bar_h)
    .position(bx / scale + mx / scale, by / scale + my / scale)
    .transparent(true)
    .decorations(false)
    .always_on_top(true)
    .skip_taskbar(true)
    .shadow(false)
    .resizable(false)
    .focused(false)
    .build()
    {
        let _ = w.set_ignore_cursor_events(true);
    }
}

/// 任务进行中才让状态条接收鼠标（可点按钮）；空闲时恢复穿透，不挡桌面点击。
#[tauri::command]
fn overlay_set_interactive(interactive: bool, app: tauri::AppHandle) {
    if let Some(w) = app.get_webview_window("overlay-bar") {
        let _ = w.set_ignore_cursor_events(!interactive);
    }
}

#[tauri::command]
fn overlay_read_state(app: tauri::AppHandle) -> Option<serde_json::Value> {
    let path = resolve_overlay_dir(&app).join("overlay_state.json");
    let text = std::fs::read_to_string(path).ok()?;
    serde_json::from_str(&text).ok()
}

#[tauri::command]
fn overlay_control(action: String, app: tauri::AppHandle) -> Result<(), String> {
    let action = action.trim().to_lowercase();
    if !matches!(action.as_str(), "pause" | "resume" | "stop") {
        return Err(format!("未知叠加层控制指令：{}", action));
    }
    let dir = resolve_overlay_dir(&app);
    std::fs::create_dir_all(&dir).map_err(|e| e.to_string())?;
    let payload = serde_json::json!({ "action": action });
    let tmp = dir.join("overlay_control.json.tmp");
    std::fs::write(&tmp, payload.to_string()).map_err(|e| e.to_string())?;
    std::fs::rename(&tmp, dir.join("overlay_control.json")).map_err(|e| e.to_string())
}

/// 追加一条用户插话指令到 overlay_steer.jsonl 队列（不覆盖用户连续发送的多条插话）。
#[tauri::command]
fn overlay_steer(text: String, app: tauri::AppHandle) -> Result<(), String> {
    use std::io::Write;
    let trimmed = text.trim();
    if trimmed.is_empty() {
        return Err("插话内容不能为空".into());
    }
    let clipped: String = trimmed.chars().take(500).collect();
    let dir = resolve_overlay_dir(&app);
    std::fs::create_dir_all(&dir).map_err(|e| e.to_string())?;
    let payload = serde_json::json!({
        "ts": std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_secs_f64())
            .unwrap_or(0.0),
        "text": clipped,
    });
    let mut line = serde_json::to_string(&payload).map_err(|e| e.to_string())?;
    line.push('\n');
    let path = dir.join("overlay_steer.jsonl");
    let mut f = std::fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(path)
        .map_err(|e| e.to_string())?;
    f.write_all(line.as_bytes()).map_err(|e| e.to_string())
}

/// 语音快捷键回退：触发 Windows 自带语音听写（Win+H），识别文字由系统直接打进当前聚焦输入框。
#[cfg(target_os = "windows")]
#[tauri::command]
fn trigger_system_dictation() -> Result<(), String> {
    use windows_sys::Win32::UI::Input::KeyboardAndMouse::{
        SendInput, INPUT, INPUT_0, INPUT_KEYBOARD, KEYBDINPUT, KEYEVENTF_KEYUP, VK_LWIN,
    };
    let vk_h: u16 = 0x48; // 'H'
    let mk = |vk: u16, up: bool| -> INPUT {
        INPUT {
            r#type: INPUT_KEYBOARD,
            Anonymous: INPUT_0 {
                ki: KEYBDINPUT {
                    wVk: vk,
                    wScan: 0,
                    dwFlags: if up { KEYEVENTF_KEYUP } else { 0 },
                    time: 0,
                    dwExtraInfo: 0,
                },
            },
        }
    };
    let mut inputs = [
        mk(VK_LWIN as u16, false),
        mk(vk_h, false),
        mk(vk_h, true),
        mk(VK_LWIN as u16, true),
    ];
    let sent = unsafe {
        SendInput(
            inputs.len() as u32,
            inputs.as_mut_ptr(),
            std::mem::size_of::<INPUT>() as i32,
        )
    };
    if sent == inputs.len() as u32 {
        Ok(())
    } else {
        Err("触发系统语音听写失败".into())
    }
}

#[cfg(not(target_os = "windows"))]
#[tauri::command]
fn trigger_system_dictation() -> Result<(), String> {
    Err("当前平台仅支持 Windows 系统语音听写".into())
}

fn clean_display_path(p: PathBuf) -> PathBuf {
    let s = p.to_string_lossy().into_owned();
    match s.strip_prefix(r"\\?\") {
        Some(rest) => PathBuf::from(rest),
        None => p,
    }
}

/// runtime 数据目录：环境变量优先；便携版用 exe/resources 同级 output；安装版落用户 AppData。
pub(crate) fn resolve_data_dir(app: &tauri::AppHandle) -> PathBuf {
    if let Ok(env) = std::env::var("YOAI_DATA_DIR") {
        let trimmed = env.trim();
        if !trimmed.is_empty() {
            return clean_display_path(PathBuf::from(trimmed));
        }
    }
    if let Some(out) = find_resource(app, &["output"]) {
        if out.is_dir() {
            return clean_display_path(out);
        }
    }
    if let Ok(dir) = app.path().app_data_dir() {
        return clean_display_path(dir.join("data"));
    }
    PathBuf::from("output")
}

fn spawn_runtime(app: &tauri::AppHandle, state: &RuntimeState) -> Result<(), String> {
    let (python, script) = runtime_paths(app);
    // Windows 隐藏 Python 子进程控制台；非 Windows 用空函数 no-op。
    #[cfg(windows)]
    fn hide_console(cmd: &mut Command) { cmd.creation_flags(CREATE_NO_WINDOW); }
    #[cfg(not(windows))]
    fn hide_console(_cmd: &mut Command) {}

    let overlay_dir = resolve_overlay_dir(app);
    let _ = std::fs::create_dir_all(&overlay_dir);
    let mut cmd = Command::new(&python);
    cmd.arg(&script)
        .current_dir(script.parent().unwrap_or(std::path::Path::new(".")))
        .env("PYTHONUNBUFFERED", "1")
        .env("YOAI_OVERLAY_DIR", overlay_dir);
    // 便携版（dist/runtime 同级有 output）继续用旧数据目录；
    // 正式安装版资源目录可能只读，数据改存用户 AppData，保证会话/记忆可写且升级不丢。
    let data_dir = resolve_data_dir(app);
    let _ = std::fs::create_dir_all(&data_dir);
    cmd.env("YOAI_DATA_DIR", &data_dir);
    cmd.stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    hide_console(&mut cmd);
    let mut child = cmd
        .spawn()
        .map_err(|e| format!("启动 Python runtime 失败（{}）：{}", python.display(), e))?;
    let job_guard = child_guard::ChildGuard::attach(&child);

    let stdin = child.stdin.take().ok_or("无法取得 runtime stdin")?;
    let stdout = child.stdout.take().ok_or("无法取得 runtime stdout")?;
    let stderr = child.stderr.take();

    *state.stdin.lock().unwrap() = Some(stdin);
    *state.guard.lock().unwrap() = Some(job_guard);
    *state.child.lock().unwrap() = Some(child);

    // stderr 读线程：追加到 <data>/logs/runtime.log（>2MB 轮转一份 .1），
    // 既避免管道写满阻塞子进程，也给崩溃诊断包留下现场。
    if let Some(stderr) = stderr {
        let log_dir = data_dir.join("logs");
        let _ = std::fs::create_dir_all(&log_dir);
        let log_path = log_dir.join("runtime.log");
        std::thread::spawn(move || {
            let reader = BufReader::new(stderr);
            for line in reader.lines() {
                let Ok(line) = line else { break };
                if let Ok(meta) = std::fs::metadata(&log_path) {
                    if meta.len() > 2 * 1024 * 1024 {
                        let rotated = log_dir.join("runtime.log.1");
                        let _ = std::fs::remove_file(&rotated);
                        let _ = std::fs::rename(&log_path, &rotated);
                    }
                }
                if let Ok(mut fh) = std::fs::OpenOptions::new()
                    .create(true).append(true).open(&log_path)
                {
                    let _ = writeln!(fh, "{line}");
                }
            }
        });
    }

    // stdout 读线程：管道逐行读取与 IPC 发送解耦，12ms 窗口或满 64 条微批合并 emit，减少突发 delta 的 IPC 开销。
    // 单条消息仍走原 runtime://message 通道，多条打包走 runtime://message-batch，前端按序解包入队，协议字段不变。
    let emitter = app.clone();
    let guard_app = app.clone();
    std::thread::spawn(move || {
        use std::sync::mpsc;
        use std::time::{Duration, Instant};

        let (tx, rx) = mpsc::channel::<std::io::Result<String>>();
        std::thread::spawn(move || {
            let reader = BufReader::new(stdout);
            for line in reader.lines() {
                let is_err = line.is_err();
                if tx.send(line).is_err() || is_err {
                    break;
                }
            }
        });

        let mut batch: Vec<serde_json::Value> = Vec::with_capacity(64);
        let mut deadline: Option<Instant> = None;
        loop {
            let item = match deadline {
                Some(dl) => {
                    let now = Instant::now();
                    if now >= dl {
                        flush_runtime_batch(&emitter, &mut batch);
                        deadline = None;
                        continue;
                    }
                    match rx.recv_timeout(dl - now) {
                        Ok(m) => m,
                        Err(mpsc::RecvTimeoutError::Timeout) => {
                            flush_runtime_batch(&emitter, &mut batch);
                            deadline = None;
                            continue;
                        }
                        Err(mpsc::RecvTimeoutError::Disconnected) => {
                            flush_runtime_batch(&emitter, &mut batch);
                            break;
                        }
                    }
                }
                None => match rx.recv() {
                    Ok(m) => m,
                    Err(_) => break,
                },
            };
            if !handle_stdout_line(item, &emitter, &guard_app, &mut batch) {
                break;
            }
            if batch.len() >= 64 {
                flush_runtime_batch(&emitter, &mut batch);
                deadline = None;
            } else if deadline.is_none() && !batch.is_empty() {
                deadline = Some(Instant::now() + Duration::from_millis(12));
            }
        }
    });

    // stderr 读线程：只 logging，不进协议
    // （此处不 emit 到前端，避免污染事件流；打包版可写日志文件）
    Ok(())
}

fn flush_runtime_batch(emitter: &tauri::AppHandle, batch: &mut Vec<serde_json::Value>) {
    if batch.is_empty() {
        return;
    }
    if batch.len() == 1 {
        if let Some(value) = batch.pop() {
            let _ = emitter.emit("runtime://message", value);
        }
    } else {
        let items = std::mem::take(batch);
        let _ = emitter.emit("runtime://message-batch", items);
    }
}

/// 处理一行 stdout；返回 false 表示底层管道读取错误、主循环应结束。
fn handle_stdout_line(
    item: std::io::Result<String>,
    emitter: &tauri::AppHandle,
    guard_app: &tauri::AppHandle,
    batch: &mut Vec<serde_json::Value>,
) -> bool {
    match item {
        Ok(line) if line.trim().is_empty() => true,
        Ok(line) => {
            if let Ok(value) = serde_json::from_str::<serde_json::Value>(&line) {
                // runtime 吐出 ready = 前端 hello 握手成功 = 新版本启动健康；先冲刷前序批次再放行守卫，保证顺序。
                if value.get("type").and_then(|v| v.as_str()) == Some("ready") {
                    flush_runtime_batch(emitter, batch);
                    update_guard::mark_healthy(guard_app);
                }
                batch.push(value);
            } else {
                batch.push(serde_json::json!({
                    "v": 1, "type": "error", "stage": "protocol",
                    "message": "runtime 输出非法 JSON（stdout 被污染？）"
                }));
            }
            true
        }
        Err(e) => {
            flush_runtime_batch(emitter, batch);
            let _ = emitter.emit("runtime://message", serde_json::json!({
                "v": 1, "type": "error", "stage": "runtime", "message": e.to_string()
            }));
            false
        }
    }
}

#[tauri::command]
fn ipc_send(json: String, state: State<'_, RuntimeState>) -> Result<(), String> {
    let mut guard = state.stdin.lock().map_err(|e| e.to_string())?;
    let stdin = guard.as_mut().ok_or("Python runtime 未启动")?;
    writeln!(stdin, "{}", json).map_err(|e| format!("写入 runtime 失败：{}", e))?;
    stdin.flush().map_err(|e| e.to_string())
}

#[tauri::command]
fn runtime_status(state: State<'_, RuntimeState>) -> bool {
    state.child.lock().map(|g| g.as_ref().is_some_and(|c| c.id() > 0)).unwrap_or(false)
}

#[cfg(windows)]
const AUTOSTART_SUBKEY: &str = r"Software\Microsoft\Windows\CurrentVersion\Run";
#[cfg(windows)]
const AUTOSTART_VALUE: &str = "YoAi";

/// 查询当前用户开机自启是否已登记（HKCU Run，无需管理员权限）。
#[tauri::command]
fn get_autostart() -> Result<bool, String> {
    #[cfg(not(windows))]
    {
        return Ok(false);
    }
    #[cfg(windows)]
    {
        let hkcu = winreg::RegKey::predef(winreg::enums::HKEY_CURRENT_USER);
        let key = match hkcu.open_subkey(AUTOSTART_SUBKEY) {
            Ok(k) => k,
            Err(_) => return Ok(false),
        };
        let text: String = match key.get_value(AUTOSTART_VALUE) {
            Ok(v) => v,
            Err(_) => return Ok(false),
        };
        Ok(text.contains("--autostart"))
    }
}

/// 开启/关闭开机自启：写当前用户的 HKCU Run，带 --autostart 参数静默进托盘。
#[tauri::command]
fn set_autostart(enabled: bool) -> Result<bool, String> {
    #[cfg(not(windows))]
    {
        let _ = enabled;
        return Err("开机自启目前仅支持 Windows".into());
    }
    #[cfg(windows)]
    {
        use winreg::enums::HKEY_CURRENT_USER;
        use winreg::RegKey;
        let hkcu = RegKey::predef(HKEY_CURRENT_USER);
        if enabled {
            let exe = std::env::current_exe().map_err(|e| format!("无法定位 YoAi 程序：{e}"))?;
            let command = format!("\"{}\" --autostart", exe.display());
            let (key, _) = hkcu.create_subkey(AUTOSTART_SUBKEY)
                .map_err(|e| format!("写入开机自启失败：{e}"))?;
            key.set_value(AUTOSTART_VALUE, &command)
                .map_err(|e| format!("写入开机自启失败：{e}"))?;
        } else {
            // 本来就没有登记时视为关闭成功；若删除失败且仍能查到登记才报错（与原 reg.exe 语义一致）。
            if let Ok(key) = hkcu.open_subkey(AUTOSTART_SUBKEY) {
                let _ = key.delete_value(AUTOSTART_VALUE);
            }
            if get_autostart()? {
                return Err("关闭开机自启失败：注册表项删除未生效".into());
            }
        }
        Ok(enabled)
    }
}

/// 桌面偏好（跨启动持久化）：目前只有关闭主窗口时的行为。
pub struct DesktopPrefs {
    close_to_tray: AtomicBool,
}

impl DesktopPrefs {
    fn new(close_to_tray: bool) -> Self {
        Self { close_to_tray: AtomicBool::new(close_to_tray) }
    }
}

fn prefs_path(app: &tauri::AppHandle) -> Option<PathBuf> {
    app.path().app_data_dir().ok().map(|dir| dir.join("ui-prefs.json"))
}

fn load_prefs(app: &tauri::AppHandle) -> DesktopPrefs {
    let close_to_tray = prefs_path(app)
        .and_then(|path| std::fs::read_to_string(path).ok())
        .and_then(|text| serde_json::from_str::<serde_json::Value>(&text).ok())
        .and_then(|json| json.get("close_to_tray").and_then(|v| v.as_bool()))
        .unwrap_or(true);
    DesktopPrefs::new(close_to_tray)
}

fn save_prefs(app: &tauri::AppHandle, prefs: &DesktopPrefs) -> Result<(), String> {
    let dir = app.path().app_data_dir().map_err(|e| format!("无法定位应用数据目录：{e}"))?;
    std::fs::create_dir_all(&dir).map_err(|e| format!("创建应用数据目录失败：{e}"))?;
    let payload = serde_json::json!({
        "close_to_tray": prefs.close_to_tray.load(Ordering::SeqCst)
    });
    std::fs::write(dir.join("ui-prefs.json"), payload.to_string())
        .map_err(|e| format!("保存桌面偏好失败：{e}"))
}

/// 仅托盘“退出 YoAi”或系统真正退出时置位；关闭主窗只是隐藏到托盘。
static QUITTING: AtomicBool = AtomicBool::new(false);

/// 优雅停止 Python runtime：先 shutdown 让其收尾，再兜底 kill，避免残留进程。
pub(crate) fn shutdown_runtime(state: &RuntimeState) {
    if let Some(mut stdin) = state.stdin.lock().unwrap().take() {
        let _ = writeln!(stdin, "{}", r#"{"v":1,"type":"shutdown"}"#);
        let _ = stdin.flush();
        // 关闭 stdin 让读线程触发 EOF，配合 shutdown 命令加速优雅退出
        drop(stdin);
    }
    if let Some(mut child) = state.child.lock().unwrap().take() {
        // 先给 Python 最多 1.5s 自行完成收尾（取消任务落盘 inflight/trace/usage、关闭 MCP 与桥接），超时再强杀兜底
        let deadline = std::time::Instant::now() + std::time::Duration::from_millis(1500);
        let mut exited = false;
        while std::time::Instant::now() < deadline {
            match child.try_wait() {
                Ok(Some(_)) => { exited = true; break; }
                Ok(None) => std::thread::sleep(std::time::Duration::from_millis(25)),
                Err(_) => break,
            }
        }
        if !exited {
            let _ = child.kill();
        }
        let _ = child.wait();
    }
    if let Some(guard) = state.guard.lock().unwrap().take() {
        guard.terminate();
    }
}

/// 自动更新安装前释放所有会占用安装目录的子进程（主 runtime）。
/// 除了正常退出事件外，安装器会直接结束当前进程，所以这里必须在 install 前显式清理。
pub(crate) fn shutdown_children_for_update(app: &tauri::AppHandle) {
    if let Some(state) = app.try_state::<RuntimeState>() {
        shutdown_runtime(&state);
    }
    // 给 Windows 一点时间彻底释放子进程持有的文件句柄，避免安装器立刻覆盖失败。
    std::thread::sleep(std::time::Duration::from_millis(180));
}

#[tauri::command]
fn get_close_behavior(prefs: State<'_, DesktopPrefs>) -> bool {
    prefs.close_to_tray.load(Ordering::SeqCst)
}

#[tauri::command]
fn data_directory(app: tauri::AppHandle) -> Result<String, String> {
    let dir = resolve_data_dir(&app);
    std::fs::create_dir_all(&dir).map_err(|e| format!("无法创建数据目录：{e}"))?;
    Ok(dir.to_string_lossy().into_owned())
}

#[tauri::command]
fn open_data_directory(app: tauri::AppHandle) -> Result<(), String> {
    let dir = resolve_data_dir(&app);
    std::fs::create_dir_all(&dir).map_err(|e| format!("无法创建数据目录：{e}"))?;
    #[cfg(windows)]
    {
        Command::new("explorer")
            .arg(&dir)
            .creation_flags(CREATE_NO_WINDOW)
            .spawn()
            .map_err(|e| format!("打开数据目录失败：{e}"))?;
        return Ok(());
    }
    #[cfg(not(windows))]
    {
        let res = if cfg!(target_os = "macos") {
            Command::new("open").arg(&dir).spawn()
        } else {
            Command::new("xdg-open").arg(&dir).spawn()
        };
        res.map_err(|e| format!("打开数据目录失败：{e}"))?;
        Ok(())
    }
}

#[tauri::command]
fn set_close_behavior(app: tauri::AppHandle, prefs: State<'_, DesktopPrefs>, close_to_tray: bool) -> Result<bool, String> {
    prefs.close_to_tray.store(close_to_tray, Ordering::SeqCst);
    save_prefs(&app, &prefs)?;
    Ok(close_to_tray)
}

// ---- 数据备份 / 恢复 / schema 迁移 / 诊断包 ----

fn now_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis() as u64)
        .unwrap_or(0)
}

fn backups_dir(app: &tauri::AppHandle) -> PathBuf {
    let data = resolve_data_dir(app);
    data.parent()
        .map(|p| p.join("backups"))
        .unwrap_or_else(|| data.join("backups"))
}

fn sanitize_label(label: &str) -> String {
    let clean: String = label
        .chars()
        .filter(|c| c.is_ascii_alphanumeric() || *c == '-' || *c == '_')
        .take(28)
        .collect();
    if clean.is_empty() { "manual".to_string() } else { clean }
}

fn copy_tree(src: &Path, dst: &Path, skip_root_manifest: bool) -> Result<(u64, u64), String> {
    std::fs::create_dir_all(dst).map_err(|e| format!("创建目录失败（{}）：{e}", dst.display()))?;
    let mut files = 0u64;
    let mut bytes = 0u64;
    let entries = std::fs::read_dir(src).map_err(|e| format!("读取目录失败（{}）：{e}", src.display()))?;
    for entry in entries {
        let entry = entry.map_err(|e| format!("遍历目录失败：{e}"))?;
        let name = entry.file_name();
        if skip_root_manifest && name == "manifest.json" {
            continue;
        }
        let path = entry.path();
        let meta = std::fs::symlink_metadata(&path).map_err(|e| format!("读取文件信息失败：{e}"))?;
        let target = dst.join(&name);
        if meta.is_dir() {
            let (f, b) = copy_tree(&path, &target, false)?;
            files += f;
            bytes += b;
        } else if meta.is_file() {
            if let Some(parent) = target.parent() {
                std::fs::create_dir_all(parent).map_err(|e| format!("创建父目录失败：{e}"))?;
            }
            std::fs::copy(&path, &target)
                .map_err(|e| format!("复制失败（{}）：{e}", path.display()))?;
            files += 1;
            bytes += meta.len();
        }
    }
    Ok((files, bytes))
}

fn clear_dir_contents(dir: &Path) -> Result<(), String> {
    for entry in std::fs::read_dir(dir).map_err(|e| format!("读取数据目录失败：{e}"))? {
        let entry = entry.map_err(|e| format!("遍历数据目录失败：{e}"))?;
        let path = entry.path();
        let meta = std::fs::symlink_metadata(&path).map_err(|e| format!("读取条目失败：{e}"))?;
        let res = if meta.is_dir() {
            std::fs::remove_dir_all(&path)
        } else {
            std::fs::remove_file(&path)
        };
        res.map_err(|e| format!("清理旧数据失败（{}）：{e}；请先退出占用文件的程序后重试", path.display()))?;
    }
    Ok(())
}

fn backup_data_inner(app: &tauri::AppHandle, label: &str) -> Result<serde_json::Value, String> {
    let data = resolve_data_dir(app);
    std::fs::create_dir_all(&data).map_err(|e| format!("无法创建数据目录：{e}"))?;
    let base = backups_dir(app);
    std::fs::create_dir_all(&base).map_err(|e| format!("无法创建备份目录：{e}"))?;
    let clean = sanitize_label(label);
    let mut stamp = now_ms();
    let mut name = format!("{clean}-{stamp}");
    let mut dest = base.join(&name);
    let mut tries = 0;
    while dest.exists() && tries < 20 {
        stamp += 1;
        name = format!("{clean}-{stamp}");
        dest = base.join(&name);
        tries += 1;
    }
    let (files, bytes) = copy_tree(&data, &dest, false)?;
    let manifest = serde_json::json!({
        "name": name,
        "kind": clean,
        "created_at": stamp,
        "files": files,
        "bytes": bytes,
        "app_version": env!("CARGO_PKG_VERSION"),
        "schema": 1,
    });
    std::fs::write(dest.join("manifest.json"), manifest.to_string())
        .map_err(|e| format!("写入备份清单失败：{e}"))?;
    Ok(manifest)
}

#[tauri::command]
fn backup_data(app: tauri::AppHandle, label: Option<String>) -> Result<serde_json::Value, String> {
    backup_data_inner(&app, label.as_deref().unwrap_or("manual"))
}

fn list_backups_inner(app: &tauri::AppHandle) -> Vec<serde_json::Value> {
    let base = backups_dir(app);
    let mut items: Vec<serde_json::Value> = Vec::new();
    let Ok(entries) = std::fs::read_dir(&base) else { return items };
    for entry in entries.flatten() {
        let path = entry.path();
        if !path.is_dir() { continue; }
        let manifest = path.join("manifest.json");
        let mut value = std::fs::read_to_string(&manifest)
            .ok()
            .and_then(|s| serde_json::from_str::<serde_json::Value>(&s).ok())
            .unwrap_or_else(|| {
                let name = path.file_name().and_then(|n| n.to_str()).unwrap_or("").to_string();
                serde_json::json!({ "name": name, "kind": "manual", "created_at": 0, "files": 0, "bytes": 0 })
            });
        if let Some(obj) = value.as_object_mut() {
            obj.insert("path".to_string(), serde_json::Value::String(path.to_string_lossy().into_owned()));
        }
        items.push(value);
    }
    items.sort_by(|a, b| {
        let ta = a.get("created_at").and_then(|v| v.as_u64()).unwrap_or(0);
        let tb = b.get("created_at").and_then(|v| v.as_u64()).unwrap_or(0);
        tb.cmp(&ta)
    });
    items
}

#[tauri::command]
fn list_backups(app: tauri::AppHandle) -> Vec<serde_json::Value> {
    list_backups_inner(&app)
}

fn restore_backup_inner(app: &tauri::AppHandle, name: &str) -> Result<String, String> {
    if name.is_empty() || name.contains('/') || name.contains('\\') || name.contains("..") {
        return Err("备份名称不合法".to_string());
    }
    let base = backups_dir(app);
    let src = base.join(name);
    if !src.is_dir() || !src.join("manifest.json").is_file() {
        return Err(format!("找不到有效备份：{name}"));
    }
    // 恢复前自动把当前数据再备份一份，误点也能回滚
    backup_data_inner(app, "pre-restore")?;
    let data = resolve_data_dir(app);
    std::fs::create_dir_all(&data).map_err(|e| format!("无法创建数据目录：{e}"))?;
    clear_dir_contents(&data)?;
    copy_tree(&src, &data, true)?;
    Ok(name.to_string())
}

#[tauri::command]
fn restore_backup(
    app: tauri::AppHandle,
    state: State<'_, RuntimeState>,
    name: String,
) -> Result<String, String> {
    // 先停 runtime 释放文件，再恢复并从恢复后的数据目录重启
    shutdown_runtime(state.inner());
    let result = restore_backup_inner(&app, &name);
    let restart = spawn_runtime(&app, state.inner());
    match result {
        Ok(done) => {
            restart?;
            Ok(done)
        }
        Err(err) => {
            let _ = restart;
            Err(err)
        }
    }
}

fn read_schema_version(dir: &Path) -> u64 {
    let path = dir.join("schema.json");
    std::fs::read_to_string(path)
        .ok()
        .and_then(|s| serde_json::from_str::<serde_json::Value>(&s).ok())
        .and_then(|v| v.get("schema").and_then(|n| n.as_u64()))
        .unwrap_or(0)
}

/// 数据目录 schema 版本：首次启用或从旧版升级时先自动备份再写版本标记。
fn ensure_data_schema(app: &tauri::AppHandle) -> Result<u64, String> {
    const CURRENT_SCHEMA: u64 = 1;
    let data = resolve_data_dir(app);
    std::fs::create_dir_all(&data).map_err(|e| format!("无法创建数据目录：{e}"))?;
    let existing = read_schema_version(&data);
    if existing == CURRENT_SCHEMA {
        return Ok(existing);
    }
    let has_old_data = std::fs::read_dir(&data)
        .map(|mut it| it.next().is_some())
        .unwrap_or(false);
    if has_old_data {
        let _ = backup_data_inner(app, &format!("pre-migration-v{}", existing));
    }
    let marker = serde_json::json!({
        "schema": CURRENT_SCHEMA,
        "previous": existing,
        "updated_at": now_ms(),
    });
    std::fs::write(data.join("schema.json"), marker.to_string())
        .map_err(|e| format!("写入 schema 标记失败：{e}"))?;
    let log_dir = data.join("logs");
    let _ = std::fs::create_dir_all(&log_dir);
    if let Ok(mut fh) = std::fs::OpenOptions::new()
        .create(true).append(true).open(log_dir.join("migrations.log"))
    {
        let _ = writeln!(fh, "{{{} schema: {} -> {}}}", now_ms(), existing, CURRENT_SCHEMA);
    }
    Ok(CURRENT_SCHEMA)
}

fn count_tree(dir: &Path) -> (u64, u64) {
    let mut files = 0u64;
    let mut bytes = 0u64;
    let Ok(entries) = std::fs::read_dir(dir) else { return (0, 0) };
    for entry in entries.flatten() {
        let path = entry.path();
        let Ok(meta) = std::fs::symlink_metadata(&path) else { continue };
        if meta.is_dir() {
            let (f, b) = count_tree(&path);
            files += f;
            bytes += b;
        } else if meta.is_file() {
            files += 1;
            bytes += meta.len();
        }
    }
    (files, bytes)
}

#[tauri::command]
fn app_version() -> String {
    env!("CARGO_PKG_VERSION").to_string()
}

#[tauri::command]
fn export_diagnostics(
    app: tauri::AppHandle,
    state: State<'_, RuntimeState>,
) -> Result<String, String> {
    let data = resolve_data_dir(&app);
    let (files, bytes) = count_tree(&data);
    let backups = list_backups_inner(&app);
    let latest_backup = backups.first().cloned().unwrap_or(serde_json::Value::Null);
    let log_path = data.join("logs").join("runtime.log");
    let log_tail = std::fs::read(&log_path)
        .ok()
        .map(|b| {
            let text = String::from_utf8_lossy(&b);
            let tail: String = text.chars().rev().take(8000).collect::<Vec<_>>()
                .into_iter().rev().collect();
            tail
        })
        .unwrap_or_default();
    let running = state
        .child
        .lock()
        .map(|g| g.as_ref().is_some_and(|c| c.id() > 0))
        .unwrap_or(false);
    let report = serde_json::json!({
        "schema": 1,
        "generated_at": now_ms(),
        "app_version": env!("CARGO_PKG_VERSION"),
        "os": std::env::consts::OS,
        "arch": std::env::consts::ARCH,
        "data_dir": data.to_string_lossy(),
        "schema_version": read_schema_version(&data),
        "data_files": files,
        "data_bytes": bytes,
        "runtime_running": running,
        "backup_count": backups.len(),
        "latest_backup": latest_backup,
        "env": {
            "task_timeout_s": std::env::var("YOAI_TASK_TIMEOUT_S").ok(),
            "task_budget_tokens": std::env::var("YOAI_TASK_BUDGET_TOKENS").ok(),
            "model_retries": std::env::var("YOAI_MODEL_RETRIES").ok(),
        },
        "runtime_log_tail": log_tail,
    });
    let dir = data.join("diagnostics");
    std::fs::create_dir_all(&dir).map_err(|e| format!("无法创建诊断目录：{e}"))?;
    let path = dir.join(format!("yoai-diagnostics-{}.json", now_ms()));
    std::fs::write(&path, serde_json::to_string_pretty(&report).unwrap_or_else(|_| report.to_string()))
        .map_err(|e| format!("写入诊断包失败：{e}"))?;
    Ok(path.to_string_lossy().into_owned())
}

// Only acknowledge a pending OS/tray request. A stalled webview must never block exit.
static CLOSE_SERIAL: AtomicU32 = AtomicU32::new(1);
static PENDING_CLOSE: AtomicU32 = AtomicU32::new(0);

fn complete_close(app: &tauri::AppHandle, ticket: u32) {
    if ticket == 0 || PENDING_CLOSE.compare_exchange(ticket, 0, Ordering::SeqCst, Ordering::SeqCst).is_err() {
        return;
    }
    if ticket & 1 == 1 {
        QUITTING.store(true, Ordering::SeqCst);
        shutdown_runtime(&app.state::<RuntimeState>());
        app.exit(0);
    } else if let Some(window) = app.get_webview_window("main") {
        let _ = window.hide();
    }
}

#[tauri::command]
fn finish_window_motion(window: tauri::WebviewWindow, ticket: u32) {
    if window.label() == "main" {
        complete_close(window.app_handle(), ticket);
    }
}

fn request_close(app: &tauri::AppHandle, quit: bool) {
    let ticket = (CLOSE_SERIAL.fetch_add(1, Ordering::SeqCst) << 1) | u32::from(quit);
    // An explicit tray quit can supersede a pending hide.
    if quit {
        PENDING_CLOSE.store(ticket, Ordering::SeqCst);
    } else if PENDING_CLOSE.compare_exchange(0, ticket, Ordering::SeqCst, Ordering::SeqCst).is_err() {
        return;
    }
    let visible = app.get_webview_window("main").is_some_and(|w|
        w.is_visible().unwrap_or(false) && !w.is_minimized().unwrap_or(true));
    if !visible || app.emit_to("main", "window://gather", ticket).is_err() {
        complete_close(app, ticket);
        return;
    }
    let handle = app.clone();
    std::thread::spawn(move || {
        std::thread::sleep(std::time::Duration::from_millis(1250));
        complete_close(&handle, ticket);
    });
}

/// --autostart 启动后短暂保持主窗隐藏：压掉 Windows transparent WebView2 ready 时的框架层强制显示，
/// 一旦用户主动唤出（show_main_window）立即解除，不干预正常使用。
static AUTOSTART_HOLD_HIDDEN: AtomicBool = AtomicBool::new(false);

#[cfg(windows)]
fn set_main_noactivate(window: &tauri::WebviewWindow, noactivate: bool) {
    use std::ffi::c_void;
    #[link(name = "user32")]
    extern "system" {
        fn FindWindowW(lpClassName: *const u16, lpWindowName: *const u16) -> *mut c_void;
        fn GetWindowLongPtrW(hwnd: *mut c_void, nIndex: i32) -> isize;
        fn SetWindowLongPtrW(hwnd: *mut c_void, nIndex: i32, dwNewLong: isize) -> isize;
    }
    const GWL_EXSTYLE: i32 = -20;
    const WS_EX_NOACTIVATE: isize = 0x08000000;
    if let Ok(title) = window.title() {
        let wide: Vec<u16> = title.encode_utf16().chain(std::iter::once(0)).collect();
        unsafe {
            let hwnd = FindWindowW(std::ptr::null(), wide.as_ptr());
            if hwnd.is_null() {
                return;
            }
            let style = GetWindowLongPtrW(hwnd, GWL_EXSTYLE);
            let next = if noactivate { style | WS_EX_NOACTIVATE } else { style & !WS_EX_NOACTIVATE };
            SetWindowLongPtrW(hwnd, GWL_EXSTYLE, next);
        }
    }
}

#[cfg(not(windows))]
fn set_main_noactivate(_window: &tauri::WebviewWindow, _noactivate: bool) {}

/// 从托盘/单实例唤回主窗：先取消最小化再显示并聚焦，隐藏到后台后可正常恢复。
fn show_main_window(app: &tauri::AppHandle) {
    AUTOSTART_HOLD_HIDDEN.store(false, Ordering::SeqCst);
    if let Some(w) = app.get_webview_window("main") {
        set_main_noactivate(&w, false);
    }
    if let Some(window) = app.get_webview_window("main") {
        if !window.is_visible().unwrap_or(true) {
            let _ = window.emit_to("main", "window://awaken", ());
        }
        let _ = window.unminimize();
        let _ = window.show();
        let _ = window.set_focus();
    }
}

// Only the native save picker supplies a destination. Never accept a path from the webview.
#[tauri::command]
async fn save_folio(app: tauri::AppHandle, request: tauri::ipc::Request<'_>) -> Result<Option<String>, String> {
    use tauri_plugin_dialog::DialogExt;
    let ext = match request.headers().get("x-folio-format").and_then(|v| v.to_str().ok()) {
        Some("png") => "png",
        Some("pdf") => "pdf",
        Some("html") => "html",
        Some("md") => "md",
        _ => return Err("不支持的导出格式".into()),
    };
    let tauri::ipc::InvokeBody::Raw(data) = request.body() else {
        return Err("未收到文件内容".into());
    };
    let Some(file) = app.dialog().file()
        .add_filter(ext.to_uppercase(), &[ext])
        .set_file_name(format!("YoAi-conversation.{ext}"))
        .blocking_save_file() else { return Ok(None) };
    let path = file.into_path().map_err(|e| e.to_string())?;
    if !path.extension().and_then(|s| s.to_str()).is_some_and(|s| s.eq_ignore_ascii_case(ext)) {
        return Err(format!("请使用 .{ext} 文件名"));
    }
    std::fs::write(&path, data).map_err(|e| e.to_string())?;
    Ok(Some(path.to_string_lossy().into_owned()))
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_opener::init())
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_updater::Builder::new().build())
        .plugin(tauri_plugin_process::init())
        // 单实例守卫（对齐旧端 QLocalSocket 语义）：非自启的第二实例把已运行的窗口唤到前台；
        // 开机自启重复拉起时不弹窗、不抢当前前台。
        .plugin(tauri_plugin_single_instance::init(|app, args, _cwd| {
            if !args.iter().any(|a| a == "--autostart") {
                show_main_window(app);
            }
        }))
        .manage(RuntimeState::new())
        .manage(updater_net::UpdaterSession::new())
        .setup(|app| {
            // 开机自启 --autostart：在 setup 最开头就给主窗挂 WS_EX_NOACTIVATE 并隐藏，
            // 压掉 WebView2 ready 时框架层的激活/显示，绝不在冷启动抢一次前台焦点。
            if std::env::args().any(|arg| arg == "--autostart") {
                AUTOSTART_HOLD_HIDDEN.store(true, Ordering::SeqCst);
                if let Some(w) = app.get_webview_window("main") {
                    set_main_noactivate(&w, true);
                    let _ = w.hide();
                }
            }
            app.manage(load_prefs(app.handle()));
            if let Err(e) = ensure_data_schema(app.handle()) {
                eprintln!("[data] schema migration failed: {e}");
            }
            let state = app.state::<RuntimeState>();
            // 自动更新回滚守卫：有新版本待健康确认就起看门狗 / 连续失败则立即回滚（此时不再拉起 runtime）。
            let start_runtime = update_guard::on_startup(app.handle());
            if start_runtime {
                if let Err(e) = spawn_runtime(app.handle(), &state) {
                    let _ = app.handle().emit("runtime://message", serde_json::json!({
                        "v": 1, "type": "error", "stage": "startup", "message": e
                    }));
                }
            }
            create_overlay_windows(app.handle());
            // 托盘图标：必须显式设置图标并持有 TrayIcon 句柄（TrayIcon 是引用计数的，
            // 构建后立刻丢弃会导致图标被立即移除；没有图标的托盘在 Windows 上不可见）。
            use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder};
            use tauri::menu::{Menu, MenuItem};
            match (
                MenuItem::with_id(app, "show", "显示主窗口", true, None::<&str>),
                MenuItem::with_id(app, "quit", "退出 YoAi", true, None::<&str>),
            ) {
                (Ok(show), Ok(quit)) => match Menu::with_items(app, &[&show, &quit]) {
                    Ok(menu) => {
                        let mut builder = TrayIconBuilder::new()
                            .tooltip("YoAi")
                            .menu(&menu)
                            .show_menu_on_left_click(false)
                            .on_menu_event(|app, event| match event.id().as_ref() {
                                "quit" => request_close(app, true),
                                "show" => show_main_window(app),
                                _ => {}
                            })
                            .on_tray_icon_event(|tray, event| {
                                if let tauri::tray::TrayIconEvent::Click {
                                    button: MouseButton::Left,
                                    button_state: MouseButtonState::Up,
                                    ..
                                } = event
                                {
                                    show_main_window(tray.app_handle());
                                }
                            });
                        if let Ok(icon) = tauri::image::Image::from_bytes(include_bytes!("../icons/tray.png")) {
                            builder = builder.icon(icon);
                        } else if let Some(icon) = app.default_window_icon() {
                            builder = builder.icon(icon.clone());
                        }
                        match builder.build(app) {
                            Ok(tray) => {
                                // 交给 Tauri 状态管理持有，进程存活期间托盘图标一直存在。
                                app.manage(tray);
                            }
                            Err(err) => eprintln!("[tray] 初始化失败: {err}"),
                        }
                    }
                    Err(err) => eprintln!("[tray] 菜单创建失败: {err}"),
                },
                _ => eprintln!("[tray] 菜单项创建失败"),
            }
            // 开机自启传入 --autostart：保持隐藏驻留托盘（开头已挂 NOACTIVATE 并启动保持线程）；正常启动才显示主窗。
            if !std::env::args().any(|arg| arg == "--autostart") {
                show_main_window(app.handle());
            } else {
                let handle = app.handle().clone();
                std::thread::spawn(move || {
                    for _ in 0..2000 {
                        if !AUTOSTART_HOLD_HIDDEN.load(Ordering::SeqCst) {
                            break;
                        }
                        if let Some(w) = handle.get_webview_window("main") {
                            if w.is_visible().unwrap_or(false) {
                                let _ = w.hide();
                            }
                        }
                        std::thread::sleep(std::time::Duration::from_millis(15));
                    }
                    if let Some(w) = handle.get_webview_window("main") {
                        set_main_noactivate(&w, false);
                        if AUTOSTART_HOLD_HIDDEN.load(Ordering::SeqCst) || !w.is_visible().unwrap_or(false) {
                            let _ = w.hide();
                        }
                    }
                });
            }
            Ok(())
        })
        .on_window_event(|window, event| {
            match event {
                // 点关闭按钮 = 收进托盘继续跑：不中断进行中的对话、定时任务和事件监听。
                tauri::WindowEvent::CloseRequested { api, .. }
                    if window.label() == "main" && !QUITTING.load(Ordering::SeqCst) =>
                {
                    api.prevent_close();
                    let close_to_tray = window
                        .try_state::<DesktopPrefs>()
                        .map(|prefs| prefs.close_to_tray.load(Ordering::SeqCst))
                        .unwrap_or(true);
                    request_close(window.app_handle(), !close_to_tray);
                }
                tauri::WindowEvent::Destroyed => {
                    if let Some(id) = window.label().strip_prefix("panel-") {
                        let _ = window.emit_to("main", "workspace://closed", id);
                    }
                    if window.label() != "main" { return; }
                    if let Some(state) = window.try_state::<RuntimeState>() {
                        shutdown_runtime(&state);
                    }
                }
                _ => {}
            }
        })
        .invoke_handler(tauri::generate_handler![
            save_folio,
            panels::panel_open,
            panels::panel_move,
            panels::panel_return,
            workbench::notes_extension,
            ipc_send,
            runtime_status,
            get_autostart,
            set_autostart,
            finish_window_motion,
            get_close_behavior,
            set_close_behavior,
            data_directory,
            app_version,
            open_data_directory,
            backup_data,
            list_backups,
            restore_backup,
            export_diagnostics,
            overlay_read_state,
            overlay_control,
            overlay_steer,
            trigger_system_dictation,
            overlay_set_interactive,
            update_guard::update_guard_prepare,
            update_guard::update_guard_cancel,
            update_guard::update_guard_state,
            update_guard::take_update_arrival,
            updater_net::updater_scene_done,
            updater_net::updater_check,
            updater_net::updater_download_and_install
        ])
        .build(tauri::generate_context!())
        .expect("YoAi Tauri 启动失败")
        .run(|app, event| {
            if let tauri::RunEvent::Exit = event {
                if let Some(state) = app.try_state::<RuntimeState>() {
                    shutdown_runtime(&state);
                }
            }
        });
}
