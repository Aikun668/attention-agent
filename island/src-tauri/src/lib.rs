use serde::Serialize;
use std::fs;
use std::path::PathBuf;
use tauri::{Manager, PhysicalPosition, WebviewWindow};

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

/// Keep one fixed drawing surface. Resizing and re-centering a WebView in two
/// separate window calls produces a visible sideways jump during a morph.
fn position_top_center(window: &WebviewWindow) {
    let Ok(Some(monitor)) = window.current_monitor() else { return };
    let Ok(win_size) = window.outer_size() else { return };
    let mon_size = monitor.size();
    let mon_pos = monitor.position();
    let x = mon_pos.x + (mon_size.width as i32 - win_size.width as i32) / 2;
    let _ = window.set_position(PhysicalPosition::new(x, mon_pos.y));
}

/// Only the panel and its soft edge may catch clicks. On Windows, transparent
/// WebView pixels would otherwise block the desktop beneath the entire canvas.
#[tauri::command]
fn set_island_region(
    window: WebviewWindow, width: f64, height: f64, top: f64, bubble: Option<[f64; 4]>,
) -> Result<(), String> {
    #[cfg(windows)]
    {
        use windows_sys::Win32::Graphics::Gdi::{
            CombineRgn, CreateRoundRectRgn, DeleteObject, RGN_OR, SetWindowRgn,
        };
        let hwnd = window.hwnd().map_err(|e| e.to_string())?;
        let scale = window.scale_factor().map_err(|e| e.to_string())?;
        let center = window.inner_size().map_err(|e| e.to_string())?.width as i32 / 2;
        let px = |v: f64| (v * scale).ceil() as i32;
        let half = px(width / 2.0 + 10.0);
        let radius = if top > 0.0 { px(46.0) } else { 0 };
        // SAFETY: HWND belongs to this WebviewWindow. Windows takes ownership
        // of the new region only on success, and releases the previous one.
        unsafe {
            let region = CreateRoundRectRgn(
                center - half, px((top - 6.0).max(0.0)), center + half + 1,
                px(top + height + 14.0) + 1, radius, radius,
            );
            if region.is_null() {
                return Err("Cannot create island region".into());
            }
            if let Some([left, y, right, bottom]) = bubble {
                let extra = CreateRoundRectRgn(
                    center + px(left), px(y), center + px(right), px(bottom), px(32.0), px(32.0),
                );
                if extra.is_null() {
                    DeleteObject(region);
                    return Err("Cannot create speech region".into());
                }
                let combined = CombineRgn(region, region, extra, RGN_OR);
                DeleteObject(extra);
                if combined == 0 {
                    DeleteObject(region);
                    return Err("Cannot combine island regions".into());
                }
            }
            if SetWindowRgn(hwnd.0, region, 1) == 0 {
                DeleteObject(region);
                return Err("Cannot set island region".into());
            }
        }
    }
    Ok(())
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_opener::init())
        .invoke_handler(tauri::generate_handler![read_api_info, set_island_region])
        .setup(|app| {
            if let Some(window) = app.get_webview_window("main") {
                position_top_center(&window);
            }
            Ok(())
        })
        .run(tauri::generate_context!())
        .expect("error while running tauri application");
}
