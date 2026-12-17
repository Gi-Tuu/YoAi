//! YoAi Desktop Tauri 桥：管理 Python runtime 子进程，转发命令与事件。
//! 不碰 Agent Core 语义——只是 JSONL 管道 + 生命周期管理。

mod panels;
mod workbench;

use std::io::{BufRead, BufReader, Write};
use std::path::PathBuf;
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Mutex;

#[cfg(windows)]
use std::os::windows::process::CommandExt;

/// Windows：隐藏 Python 子进程的控制台窗口（CREATE_NO_WINDOW = 0x08000000）。
#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x08000000;

use tauri::{Emitter, Manager, State};

pub struct RuntimeState {
    child: Mutex<Option<Child>>,
    stdin: Mutex<Option<ChildStdin>>,
}

impl RuntimeState {
    fn new() -> Self {
        Self { child: Mutex::new(None), stdin: Mutex::new(None) }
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
    let (bar_w, bar_h, gap) = (440.0_f64, 64.0_f64, 72.0_f64);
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

fn clean_display_path(p: PathBuf) -> PathBuf {
    let s = p.to_string_lossy().into_owned();
    match s.strip_prefix(r"\\?\") {
        Some(rest) => PathBuf::from(rest),
        None => p,
    }
}

/// runtime 数据目录：环境变量优先；便携版用 exe/resources 同级 output；安装版落用户 AppData。
fn resolve_data_dir(app: &tauri::AppHandle) -> PathBuf {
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
    cmd.env("YOAI_DATA_DIR", data_dir);
    cmd.stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    hide_console(&mut cmd);
    let mut child = cmd
        .spawn()
        .map_err(|e| format!("启动 Python runtime 失败（{}）：{}", python.display(), e))?;

    let stdin = child.stdin.take().ok_or("无法取得 runtime stdin")?;
    let stdout = child.stdout.take().ok_or("无法取得 runtime stdout")?;

    *state.stdin.lock().unwrap() = Some(stdin);
    *state.child.lock().unwrap() = Some(child);

    // stdout 读线程：每行 JSON → emit 到前端（后台接收与前台渲染分离）
    let emitter = app.clone();
    std::thread::spawn(move || {
        let reader = BufReader::new(stdout);
        for line in reader.lines() {
            match line {
                Ok(line) if line.trim().is_empty() => continue,
                Ok(line) => {
                    if let Ok(value) = serde_json::from_str::<serde_json::Value>(&line) {
                        let _ = emitter.emit("runtime://message", value);
                    } else {
                        let _ = emitter.emit("runtime://message", serde_json::json!({
                            "v": 1, "type": "error", "stage": "protocol",
                            "message": "runtime 输出非法 JSON（stdout 被污染？）"
                        }));
                    }
                }
                Err(e) => {
                    let _ = emitter.emit("runtime://message", serde_json::json!({
                        "v": 1, "type": "error", "stage": "runtime", "message": e.to_string()
                    }));
                    break;
                }
            }
        }
    });

    // stderr 读线程：只 logging，不进协议
    // （此处不 emit 到前端，避免污染事件流；打包版可写日志文件）
    Ok(())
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
const AUTOSTART_KEY: &str = r"HKCU\Software\Microsoft\Windows\CurrentVersion\Run";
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
        let out = Command::new("reg")
            .args(["query", AUTOSTART_KEY, "/v", AUTOSTART_VALUE])
            .creation_flags(CREATE_NO_WINDOW)
            .output()
            .map_err(|e| format!("查询开机自启失败：{e}"))?;
        if !out.status.success() {
            return Ok(false);
        }
        let text = String::from_utf8_lossy(&out.stdout);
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
        if enabled {
            let exe = std::env::current_exe().map_err(|e| format!("无法定位 YoAi 程序：{e}"))?;
            let command = format!("\"{}\" --autostart", exe.display());
            let out = Command::new("reg")
                .args(["add", AUTOSTART_KEY, "/v", AUTOSTART_VALUE, "/t", "REG_SZ",
                       "/d", &command, "/f"])
                .creation_flags(CREATE_NO_WINDOW)
                .output()
                .map_err(|e| format!("写入开机自启失败：{e}"))?;
            if !out.status.success() {
                return Err(format!("写入开机自启失败：{}", String::from_utf8_lossy(&out.stderr).trim()));
            }
        } else {
            let out = Command::new("reg")
                .args(["delete", AUTOSTART_KEY, "/v", AUTOSTART_VALUE, "/f"])
                .creation_flags(CREATE_NO_WINDOW)
                .output()
                .map_err(|e| format!("关闭开机自启失败：{e}"))?;
            // 本来就没有登记时 reg delete 返回非零，视为关闭成功。
            if !out.status.success() && get_autostart()? {
                return Err(format!("关闭开机自启失败：{}", String::from_utf8_lossy(&out.stderr).trim()));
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
fn shutdown_runtime(state: &RuntimeState) {
    if let Some(mut stdin) = state.stdin.lock().unwrap().take() {
        let _ = writeln!(stdin, "{}", r#"{"v":1,"type":"shutdown"}"#);
        let _ = stdin.flush();
    }
    if let Some(mut child) = state.child.lock().unwrap().take() {
        let _ = child.kill();
        let _ = child.wait();
    }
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

/// 从托盘/单实例唤回主窗：先取消最小化再显示并聚焦，隐藏到后台后可正常恢复。
fn show_main_window(app: &tauri::AppHandle) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.unminimize();
        let _ = window.show();
        let _ = window.set_focus();
    }
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_opener::init())
        .plugin(tauri_plugin_dialog::init())
        // 单实例守卫（对齐旧端 QLocalSocket 语义）：第二实例把已运行的窗口唤到前台
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| {
            show_main_window(app);
        }))
        .manage(RuntimeState::new())
        .manage(workbench::WorkbenchState::new())
        .setup(|app| {
            app.manage(load_prefs(app.handle()));
            let state = app.state::<RuntimeState>();
            if let Err(e) = spawn_runtime(app.handle(), &state) {
                let _ = app.handle().emit("runtime://message", serde_json::json!({
                    "v": 1, "type": "error", "stage": "startup", "message": e
                }));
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
                                "quit" => {
                                    QUITTING.store(true, Ordering::SeqCst);
                                    shutdown_runtime(&app.state::<RuntimeState>());
                                    app.exit(0);
                                }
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
            // 开机自启传入 --autostart：保持隐藏驻留托盘；正常启动才显示主窗。
            if !std::env::args().any(|arg| arg == "--autostart") {
                show_main_window(app.handle());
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
                    if close_to_tray {
                        let _ = window.hide();
                    } else {
                        QUITTING.store(true, Ordering::SeqCst);
                        if let Some(state) = window.try_state::<RuntimeState>() {
                            shutdown_runtime(&state);
                        }
                        window.app_handle().exit(0);
                    }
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
            panels::panel_open,
            panels::panel_move,
            panels::panel_return,
            workbench::workbench_url,
            ipc_send,
            runtime_status,
            get_autostart,
            set_autostart,
            get_close_behavior,
            set_close_behavior,
            data_directory,
            open_data_directory,
            overlay_read_state,
            overlay_control,
            overlay_set_interactive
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
