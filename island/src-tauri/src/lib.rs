use serde::Serialize;
use std::fs;
use std::path::PathBuf;
use tauri::{LogicalSize, Manager, PhysicalPosition, WebviewWindow};

/// `ATTN_HOME`, else `%LOCALAPPDATA%\AttentionAgent` — mirrors `attn.paths.attn_home()`.
fn attn_home() -> PathBuf {
    if let Ok(env) = std::env::var("ATTN_HOME") {
        if !env.is_empty() {
            return PathBuf::from(env);
        }
    }
    let base = std::env::var("LOCALAPPDATA").unwrap_or_else(|_| {
        format!("{}\\AppData\\Local", std::env::var("USERPROFILE").unwrap_or_default())
    });
    PathBuf::from(base).join("AttentionAgent")
}

#[derive(Serialize, serde::Deserialize, Clone)]
struct ApiInfo {
    port: u16,
    pid: u32,
    api_version: u32,
    url: String,
}

/// Reads `<ATTN_HOME>/api.json`; `None` when attnd isn't running yet or the file is stale/missing.
#[tauri::command]
fn read_api_info() -> Option<ApiInfo> {
    let text = fs::read_to_string(attn_home().join("api.json")).ok()?;
    serde_json::from_str(&text).ok()
}

/// Places the island window top-center on its current monitor, Atoll-style.
fn position_top_center(window: &WebviewWindow) {
    const TOP_MARGIN_LOGICAL: f64 = 10.0;
    let Ok(Some(monitor)) = window.current_monitor() else { return };
    let Ok(win_size) = window.outer_size() else { return };
    let mon_size = monitor.size();
    let mon_pos = monitor.position();
    let margin = (TOP_MARGIN_LOGICAL * monitor.scale_factor()) as i32;
    let x = mon_pos.x + (mon_size.width as i32 - win_size.width as i32) / 2;
    let y = mon_pos.y + margin;
    let _ = window.set_position(PhysicalPosition::new(x, y));
}

/// Resizes the island window to `width`x`height` (logical px) and re-centers it
/// horizontally at a fixed top margin, so both the collapsed capsule and the
/// expanded card stay anchored top-center. Collapsed, the window IS the capsule's
/// bounding box, so there is nothing outside it left to click through — no global
/// cursor hook needed.
#[tauri::command]
fn set_island_bounds(window: WebviewWindow, width: f64, height: f64) -> Result<(), String> {
    window.set_size(LogicalSize::new(width, height)).map_err(|e| e.to_string())?;
    position_top_center(&window);
    Ok(())
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_opener::init())
        .invoke_handler(tauri::generate_handler![read_api_info, set_island_bounds])
        .setup(|app| {
            if let Some(window) = app.get_webview_window("main") {
                position_top_center(&window);
            }
            Ok(())
        })
        .run(tauri::generate_context!())
        .expect("error while running tauri application");
}
