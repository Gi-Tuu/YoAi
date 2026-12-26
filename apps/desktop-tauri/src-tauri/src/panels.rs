use tauri::{
    Emitter, Listener, Manager, PhysicalPosition, PhysicalSize, WebviewUrl, WebviewWindow, WebviewWindowBuilder,
};

fn title(id: &str) -> Result<&'static str, String> {
    match id {
        "today-1" | "today-2" | "today-3" | "today-4" | "today-5" | "today-6" | "today-7" | "today-8" => Ok("今日概览"),
        "reader" => Ok("文件预览"),
        "delivery" => Ok("产物与改动"),
        "comm-rooms" => Ok("会话"),
        "comm-agents" => Ok("智能体"),
        "queue" => Ok("待发送队列"),
        "facts" => Ok("个人事实"),
        "goals" => Ok("长期目标"),
        "memory" => Ok("本轮记忆"),
        "browser" => Ok("浏览器"),
        "terminal" => Ok("终端"),
        "files" => Ok("查看文件"),
        "tools" => Ok("工具"),
        "wb-traffic" => Ok("流量"),
        "wb-notes" => Ok("便利贴"),
        "wb-keys" => Ok("钥匙"),
        "wb-memos" => Ok("备忘"),
        _ => Err("未知工具窗口".into()),
    }
}

#[tauri::command]
pub async fn panel_open(
    window: WebviewWindow,
    id: String,
    width: f64,
    height: f64,
    saved: Option<[i32; 2]>,
    grab: Option<[f64; 2]>,
) -> Result<(), String> {
    if window.label() != "main" {
        return Err("只能从工作台打开".into());
    }
    let name = title(&id)?;
    let app = window.app_handle();
    let label = format!("panel-{id}");
    if let Some(existing) = app.get_webview_window(&label) {
        let _ = existing.unminimize();
        return existing.set_focus().map_err(|e| e.to_string());
    }
    let cursor = window.cursor_position().map_err(|e| e.to_string())?;
    let mut point = saved.unwrap_or([cursor.x as i32, cursor.y as i32]);
    let mut monitor = window
        .monitor_from_point(point[0] as f64, point[1] as f64)
        .ok()
        .flatten();
    if monitor.is_none() {
        monitor = window.current_monitor().ok().flatten();
        point = [cursor.x as i32, cursor.y as i32];
    }
    let monitor = monitor.ok_or("无法定位显示器")?;
    let area = monitor.work_area();
    let scale = monitor.scale_factor();
    let w = ((width.clamp(320., 2200.) * scale) as u32).min(area.size.width);
    let h = ((height.clamp(220., 1600.) * scale) as u32).min(area.size.height);
    if saved.is_none() {
        let anchor = grab.unwrap_or([width / 2., 20.]);
        point[0] -= (anchor[0].clamp(0., width.max(1.)) * scale).round() as i32;
        point[1] -= (anchor[1].clamp(0., height.max(1.)) * scale).round() as i32;
    }
    let x = point[0].clamp(
        area.position.x,
        area.position.x + (area.size.width - w) as i32,
    );
    let y = point[1].clamp(
        area.position.y,
        area.position.y + (area.size.height - h) as i32,
    );
    // No parent/owner: minimizing the workbench must not minimize these windows.
    // Wait off the UI thread until React mounts the destination before showing it.
    let (tx, rx) = std::sync::mpsc::channel();
    let listener = app.once(format!("workspace://mounted-{id}"), move |_| {
        let _ = tx.send(());
    });
    let panel = WebviewWindowBuilder::new(
        app,
        label,
        WebviewUrl::App(format!("index.html?panel={id}").into()),
    )
    .title(format!("YoAi · {name}"))
    .inner_size(420., 360.)
    .min_inner_size(320., 220.)
    .decorations(false)
    .resizable(true)
    .disable_drag_drop_handler()
    .visible(false)
    .build()
    .map_err(|e| {
        app.unlisten(listener);
        e.to_string()
    })?;
    let result = panel
        .set_position(PhysicalPosition::new(x, y))
        .and_then(|_| panel.set_size(PhysicalSize::new(w, h)));
    if result.is_ok() {
        let _ = tauri::async_runtime::spawn_blocking(move || {
            rx.recv_timeout(std::time::Duration::from_secs(3))
        }).await;
    }
    app.unlisten(listener);
    let result = result.and_then(|_| panel.show());
    if let Err(e) = result {
        let _ = panel.destroy();
        return Err(e.to_string());
    }
    let _ = panel.set_focus();
    Ok(())
}

// Pointer capture lives on the webview header. Work in physical screen coordinates
// to keep the cursor attached when crossing monitors with different DPI.
#[tauri::command]
pub fn panel_move(window: WebviewWindow, offset: [f64; 2]) -> Result<bool, String> {
    if !window.label().starts_with("panel-") {
        return Err("不是独立窗口".into());
    }
    let point = window.cursor_position().map_err(|e| e.to_string())?;
    let scale = window.scale_factor().map_err(|e| e.to_string())?;
    window
        .set_position(PhysicalPosition::new(
            (point.x - offset[0] * scale).round() as i32,
            (point.y - offset[1] * scale).round() as i32,
        ))
        .map_err(|e| e.to_string())?;
    let Some(main) = window.app_handle().get_webview_window("main") else {
        return Ok(false);
    };
    if !main.is_visible().unwrap_or(false) || main.is_minimized().unwrap_or(true) {
        return Ok(false);
    }
    let pos = main.inner_position().map_err(|e| e.to_string())?;
    let size = main.inner_size().map_err(|e| e.to_string())?;
    let pad = 18. * main.scale_factor().unwrap_or(1.);
    let x = point.x - pos.x as f64;
    let y = point.y - pos.y as f64;
    Ok(size.width as f64 > pad * 20.
        && x >= pad
        && y >= pad
        && x < size.width as f64 - pad
        && y < size.height as f64 - pad)
}

#[tauri::command]
pub fn panel_return(window: WebviewWindow) -> Result<(), String> {
    if !window.label().starts_with("panel-") {
        return Err("不是独立窗口".into());
    }
    // Send client bounds in the main WebView's CSS pixels, including mixed-DPI monitors.
    if let Some(main) = window.app_handle().get_webview_window("main") {
        if let (Ok(pos), Ok(size), Ok(origin), Ok(k), Ok(pointer)) = (
            window.inner_position(), window.inner_size(), main.inner_position(),
            main.scale_factor(), window.cursor_position(),
        ) {
            let id = window.label().trim_start_matches("panel-");
            let bounds = [
                (pos.x as f64 - origin.x as f64) / k,
                (pos.y as f64 - origin.y as f64) / k,
                size.width as f64 / k, size.height as f64 / k,
                (pointer.y - origin.y as f64) / k,
            ];
            let _ = window.emit_to("main", "workspace://docking", (id, bounds));
        }
    }
    super::show_main_window(window.app_handle());
    window.close().map_err(|e| e.to_string())
}
