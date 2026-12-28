//! 私人工作台原生适配：仅保留「微信便利贴」开关标志同步与关闭对应小窗。
//! 数据读写由主 Python runtime 的 WorkbenchStore 原生处理，不再启动独立桥进程与本地 HTTP 服务。

use std::path::PathBuf;

use tauri::{AppHandle, Manager};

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
