//! 私人工作台桥接：懒启动 runtime/workbench_bridge.py，提供本地 HTTP 地址给前端 iframe。

use std::io::{BufRead, BufReader};
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::Mutex;

use tauri::{AppHandle, Manager, State};

use crate::child_guard::ChildGuard;

#[cfg(windows)]
use std::os::windows::process::CommandExt;

#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x08000000;

struct WorkbenchChild {
    child: Child,
    url: String,
    guard: ChildGuard,
}

pub struct WorkbenchState {
    inner: Mutex<Option<WorkbenchChild>>,
}

impl WorkbenchState {
    pub fn new() -> Self {
        Self { inner: Mutex::new(None) }
    }

    pub fn shutdown(&self) {
        if let Ok(mut guard) = self.inner.lock() {
            if let Some(mut entry) = guard.take() {
                let _ = entry.child.kill();
                let _ = entry.child.wait();
                entry.guard.terminate();
            }
        }
    }
}

impl Drop for WorkbenchState {
    fn drop(&mut self) {
        self.shutdown();
    }
}

/// 自动更新安装前结束私人工作台子进程，释放随包 Python 文件句柄。
pub fn shutdown(state: &WorkbenchState) {
    state.shutdown();
}

fn find_script(app: &AppHandle) -> Option<PathBuf> {
    if let Some(candidate) = crate::find_resource(app, &["runtime", "workbench_bridge.py"]) {
        return Some(candidate);
    }
    let here = std::env::current_dir().ok()?;
    for ancestor in here.ancestors() {
        let candidate = ancestor.join("runtime").join("workbench_bridge.py");
        if candidate.exists() {
            return Some(candidate);
        }
    }
    None
}

fn find_python(app: &AppHandle) -> String {
    if let Some(embedded) = crate::find_resource(app, &["python", "python.exe"]) {
        return embedded.to_string_lossy().into_owned();
    }
    std::env::var("YOAI_PYTHON").unwrap_or_else(|_| "python".into())
}

fn notes_flag(app: &AppHandle) -> Result<PathBuf, String> {
    app.path().app_local_data_dir().map(|p| p.join("notes.enabled"))
        .map_err(|e| e.to_string())
}

#[tauri::command]
pub fn notes_extension(window: tauri::WebviewWindow, enabled: bool) -> Result<(), String> {
    if window.label() != "main" {
        return Err("请在主窗口设置应用扩展".into());
    }
    let app = window.app_handle();
    let path = notes_flag(app)?;
    if enabled {
        if let Some(parent) = path.parent() {
            std::fs::create_dir_all(parent).map_err(|e| e.to_string())?;
        }
        std::fs::write(path, b"on").map_err(|e| e.to_string())?;
    } else {
        if let Some(notes) = app.get_webview_window("panel-wb-notes") {
            notes.close().map_err(|e| e.to_string())?;
        }
        match std::fs::remove_file(path) {
            Ok(()) => (),
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => (),
            Err(e) => return Err(e.to_string()),
        }
    }
    Ok(())
}

fn ensure_bridge(app: &AppHandle, state: &WorkbenchState) -> Result<String, String> {
    let mut guard = state.inner.lock().map_err(|_| "工作台状态锁失败".to_string())?;
    if let Some(entry) = guard.as_mut() {
        if matches!(entry.child.try_wait(), Ok(None)) {
            return Ok(entry.url.clone());
        }
    }
    let script = find_script(app).ok_or_else(|| "找不到 workbench_bridge.py".to_string())?;
    let python = find_python(app);
    let mut cmd = Command::new(&python);
    cmd.arg(&script)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .env("YOAI_NOTES_FLAG", notes_flag(app)?)
        .env("PYTHONUNBUFFERED", "1");
    #[cfg(windows)]
    cmd.creation_flags(CREATE_NO_WINDOW);
    let mut child = cmd.spawn().map_err(|e| format!("启动私人工作台失败（{python}）：{e}"))?;
    let job_guard = ChildGuard::attach(&child);
    let stdout = child.stdout.take().ok_or_else(|| "无法读取私人工作台输出".to_string())?;
    let mut reader = BufReader::new(stdout);
    let mut line = String::new();
    reader.read_line(&mut line).map_err(|e| format!("读取私人工作台地址失败：{e}"))?;
    let url = line.trim().to_string();
    if !url.starts_with("http://127.0.0.1:") {
        let _ = child.kill();
        let _ = child.wait();
        job_guard.terminate();
        return Err("私人工作台未返回本地地址（请确认工作台目录存在）".into());
    }
    *guard = Some(WorkbenchChild {
        child,
        url: url.clone(),
        guard: job_guard,
    });
    Ok(url)
}

/// 应用启动后在后台预热工作台桥接进程，首次点开工具页时不再等待 Python 冷启动。
pub fn prewarm(app: AppHandle) {
    std::thread::spawn(move || {
        std::thread::sleep(std::time::Duration::from_millis(800));
        let state = app.state::<WorkbenchState>();
        if let Err(err) = ensure_bridge(&app, &state) {
            eprintln!("[workbench] prewarm failed: {err}");
        }
    });
}

#[tauri::command]
pub fn workbench_url(app: AppHandle, state: State<'_, WorkbenchState>) -> Result<String, String> {
    ensure_bridge(&app, &state)
}