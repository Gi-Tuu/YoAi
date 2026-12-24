// 桌面入口：所有逻辑在 lib.rs，便于单测复用。
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

fn main() {
    // 在 WebView2 初始化前避开冷启动 GPU 栅格化长帧，保留 GPU 合成。
    #[cfg(target_os = "windows")]
    if std::env::var_os("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS").is_none()
        && std::env::var_os("YOAI_DEFAULT_RASTER").is_none()
    {
        std::env::set_var(
            "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS",
            "--disable-gpu-rasterization",
        );
    }
    yoai_desktop_tauri_lib::run()
}
