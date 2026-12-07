//! LiveTrans for Windows (and Linux): live speech, subtitles, translation.
//!
//! The windows are web pages in `ui/` shown by Tauri (WebView2 on Windows, which Windows 10 and 11
//! already have), so the app itself stays small. This file connects them to the `Engine`.

#![cfg_attr(all(not(debug_assertions), windows), windows_subsystem = "windows")]

mod appearance;
mod audio_input;
mod engine;
mod keys;
mod servers;

use std::sync::Arc;

use engine::Engine;
use livetrans_core::layout::{merge_short_rows, SubtitleRow};
use livetrans_core::models;
use livetrans_core::settings::{COLORS, FONT_SIZES, OPACITIES, OPENAI_THINKING, SOURCE_LANGUAGES, TARGET_LANGUAGES};
use livetrans_core::translation::EFFORT_LEVELS;
use serde_json::{json, Value};
use tauri::window::{Effect, EffectsBuilder};
use tauri::{AppHandle, Emitter, Manager, PhysicalPosition, PhysicalSize, RunEvent, State, WebviewWindowBuilder, WindowEvent};
use uuid::Uuid;

type EngineState<'a> = State<'a, Arc<Engine>>;

const MAIN: &str = "main";
const OVERLAY: &str = "overlay";
const SETTINGS: &str = "settings";

#[tauri::command]
fn snapshot(engine: EngineState) -> Value {
    engine.snapshot()
}

#[tauri::command]
fn strings() -> Value {
    json!({"english": livetrans_core::i18n::is_english(), "strings": livetrans_core::i18n::ui_strings()})
}

#[tauri::command]
fn options() -> Value {
    let pairs = |list: &[(&str, &str)]| list.iter().map(|(label, value)| json!({"label": label, "value": value})).collect::<Vec<_>>();
    json!({
        "sourceLanguages": pairs(SOURCE_LANGUAGES),
        "targetLanguages": pairs(TARGET_LANGUAGES),
        "asrModels": models::ASR_MODELS.iter().map(|m| json!({"id": m.id, "name": m.name, "bytes": m.model.size + m.mmproj.size, "memoryGb": m.memory_gb})).collect::<Vec<_>>(),
        "translationPresets": models::TRANSLATION_PRESETS.iter().map(|p| json!({"id": p.id, "name": p.name, "bytes": p.file.size, "memoryGb": p.memory_gb, "repo": p.file.repo, "file": p.file.file})).collect::<Vec<_>>(),
        "efforts": EFFORT_LEVELS,
        "openaiThinking": OPENAI_THINKING,
        "fontSizes": FONT_SIZES,
        "colors": COLORS,
        "opacities": OPACITIES,
    })
}

#[tauri::command]
fn appearance() -> Value {
    appearance::appearance()
}

/// Problems in the web pages, such as a script error or a command that failed, go to the log, so
/// that they can be found after the fact.
#[tauri::command]
fn ui_log(engine: EngineState, window: tauri::WebviewWindow, level: String, message: String) {
    engine.log_ui(window.label(), &level, &message);
}

/// Shows the main window, from the floating subtitles.
#[tauri::command]
fn show_main(app: AppHandle) {
    show_main_window(&app);
}

/// The Settings window, with tabs, as on the Mac. Made when first asked for, and brought forward
/// at `page` after that. Async, since making a window in a command that runs on the main thread
/// would wait for that thread forever on Windows.
#[tauri::command]
async fn open_settings(app: AppHandle, page: Option<String>) -> Result<(), String> {
    if let Some(window) = app.get_webview_window(SETTINGS) {
        let _ = window.unminimize();
        let _ = window.show();
        let _ = window.set_focus();
        if let Some(page) = page {
            let _ = app.emit_to(SETTINGS, "settings-page", page);
        }
        return Ok(());
    }
    let page: String = page.unwrap_or_default().chars().filter(char::is_ascii_alphabetic).collect();
    let url = tauri::WebviewUrl::App(format!("settings.html?page={page}").into());
    #[allow(unused_mut)]
    let mut builder = WebviewWindowBuilder::new(&app, SETTINGS, url)
        .title(livetrans_core::i18n::tr("设置"))
        .inner_size(600.0, 580.0)
        .min_inner_size(480.0, 360.0)
        .center()
        .focused(true)
        .theme(
            app.get_webview_window(MAIN)
                .and_then(|w| w.theme().ok())
                .filter(|_| cfg!(debug_assertions) && std::env::var("LIVETRANS_THEME").is_ok()),
        );
    #[cfg(all(debug_assertions, windows))]
    if let Some(args) = devtools_arguments() {
        builder = builder.additional_browser_args(&args);
    }
    builder.build().map(|_| ()).map_err(|e| e.to_string())
}

/// Debug builds can open WebView2's DevTools port, for driving the pages in tests. Every window
/// must ask for the same arguments, since they share one browser process.
#[cfg(all(debug_assertions, windows))]
fn devtools_arguments() -> Option<String> {
    let port = std::env::var("LIVETRANS_DEVTOOLS_PORT").ok()?;
    Some(format!("--remote-debugging-port={port} --disable-features=msWebOOUI,msPdfOOUI,msSmartScreenProtection"))
}

/// Asks the main window to confirm the first download before listening, as the Mac app does.
#[tauri::command]
fn confirm_start(app: AppHandle) {
    show_main_window(&app);
    let _ = app.emit_to(MAIN, "confirm-start", ());
}

/// The floating subtitles never take the focus, so that the video being watched keeps it. A menu
/// of Windows' own, though, closes at once in a window that is not in front, so the subtitles
/// take the focus while their right-click menu is open, and give it up again after.
#[tauri::command]
fn focus_overlay(app: AppHandle, focus: bool) {
    if let Some(window) = app.get_webview_window(OVERLAY) {
        let _ = window.set_focusable(focus);
        if focus {
            let _ = window.set_focus();
        }
    }
}

#[tauri::command]
fn quit(app: AppHandle) {
    app.exit(0);
}

/// The clipboard from Rust, since the floating subtitles never have the focus that the web
/// page's own clipboard needs.
#[tauri::command]
fn copy_text(text: String) -> Result<(), String> {
    arboard::Clipboard::new().and_then(|mut clipboard| clipboard.set_text(text)).map_err(|e| e.to_string())
}

#[tauri::command]
fn copy_session(engine: EngineState, id: Uuid) -> Result<(), String> {
    copy_text(engine.session_text(id))
}

#[tauri::command]
async fn devices() -> Vec<String> {
    tauri::async_runtime::spawn_blocking(audio_input::input_devices).await.unwrap_or_default()
}

#[tauri::command]
async fn toggle_listening(engine: EngineState<'_>) -> Result<(), ()> {
    engine.toggle_listening().await;
    Ok(())
}

#[tauri::command]
async fn set_translate(engine: EngineState<'_>, on: bool) -> Result<(), ()> {
    engine.set_translate(on).await;
    Ok(())
}

#[tauri::command]
async fn new_session(engine: EngineState<'_>) -> Result<(), ()> {
    engine.new_session().await;
    Ok(())
}

#[tauri::command]
async fn open_session(engine: EngineState<'_>, id: Uuid) -> Result<(), ()> {
    engine.open_session(id).await;
    Ok(())
}

#[tauri::command]
async fn delete_session(engine: EngineState<'_>, id: Uuid) -> Result<(), ()> {
    engine.delete_session(id).await;
    Ok(())
}

#[tauri::command]
fn rename_session(engine: EngineState, id: Uuid, title: String) {
    engine.rename_session(id, &title);
}

#[tauri::command]
fn session_text(engine: EngineState, id: Uuid) -> String {
    engine.session_text(id)
}

#[tauri::command]
async fn update_settings(engine: EngineState<'_>, patch: Value) -> Result<(), String> {
    engine.update_settings(patch).await
}

#[tauri::command]
async fn set_api_key(engine: EngineState<'_>, name: String, key: String) -> Result<(), String> {
    engine.set_api_key(&name, &key).await
}

#[tauri::command]
async fn list_models(engine: EngineState<'_>) -> Result<Value, String> {
    engine.list_models().await.map(|models| serde_json::to_value(models).unwrap_or_default())
}

#[tauri::command]
async fn test_service(engine: EngineState<'_>) -> Result<(), ()> {
    engine.test_service().await;
    Ok(())
}

#[tauri::command]
async fn prepare_local_model(engine: EngineState<'_>) -> Result<(), String> {
    engine.prepare_local_model().await
}

#[tauri::command]
fn model_status(engine: EngineState) -> Value {
    engine.model_status()
}

#[tauri::command]
fn dismiss_notice(engine: EngineState) {
    engine.set_notice(None);
}

/// Short sentences share a line in the floating subtitles. `limit` is in columns.
#[tauri::command]
fn layout_rows(rows: Vec<SubtitleRow>, limit: usize, translating: bool, show_source: bool) -> Vec<SubtitleRow> {
    merge_short_rows(&rows, limit, translating, show_source)
}

/// Opens a folder or a system settings page, such as `ms-settings:privacy-microphone`.
#[tauri::command]
fn open_path(target: String) -> Result<(), String> {
    if !target.starts_with("ms-settings:") {
        let _ = std::fs::create_dir_all(&target);
        if !std::path::Path::new(&target).is_dir() {
            return Err(format!("not a folder: {target}"));
        }
    }
    #[cfg(windows)]
    let mut command = std::process::Command::new("explorer");
    #[cfg(target_os = "macos")]
    let mut command = std::process::Command::new("open");
    #[cfg(all(unix, not(target_os = "macos")))]
    let mut command = std::process::Command::new("xdg-open");
    command.arg(&target).spawn().map(|_| ()).map_err(|e| e.to_string())
}

fn show_main_window(app: &AppHandle) {
    if let Some(window) = app.get_webview_window(MAIN) {
        let _ = window.show();
        let _ = window.unminimize();
        let _ = window.set_focus();
    }
}

/// Shows or hides the floating subtitles. With the main window closed as well, nothing of the app
/// would be left on screen, so it comes back.
pub fn show_overlay(app: &AppHandle, visible: bool) {
    if let Some(window) = app.get_webview_window(OVERLAY) {
        let _ = if visible { window.show() } else { window.hide() };
    }
    let main_hidden = app.get_webview_window(MAIN).is_some_and(|w| !w.is_visible().unwrap_or(true));
    if !visible && main_hidden {
        show_main_window(app);
    }
}

/// The windows are made here rather than by Tauri before `setup`, so that the engine they ask for
/// as soon as their pages load is already there. (Made earlier, a page could load first, find no
/// engine, and stay empty: the cause of settings that did nothing.)
fn create_windows(app: &tauri::App) -> tauri::Result<()> {
    let configs = app.config().app.windows.clone();
    for config in &configs {
        #[allow(unused_mut)]
        let mut builder = WebviewWindowBuilder::from_config(app.handle(), config)?;
        #[cfg(all(debug_assertions, windows))]
        if let Some(args) = devtools_arguments() {
            builder = builder.additional_browser_args(&args);
        }
        let window = builder.build()?;
        if config.label == MAIN && appearance::backdrop_supported() {
            let _ = window.set_effects(EffectsBuilder::new().effect(Effect::Mica).build());
        }
    }
    Ok(())
}

/// Where the floating subtitles were, or a wide strip near the bottom of the screen.
fn place_overlay(app: &AppHandle, frame: Option<[f64; 4]>) {
    let Some(window) = app.get_webview_window(OVERLAY) else { return };
    let monitors = window.available_monitors().unwrap_or_default();
    // Only where it is still on a screen, in case a monitor has gone since.
    let on_screen = |f: &[f64; 4]| {
        monitors.iter().any(|m| {
            let (p, s) = (m.position(), m.size());
            f[0] + 40.0 >= p.x as f64
                && f[1] >= p.y as f64
                && f[0] + 40.0 <= (p.x + s.width as i32) as f64
                && f[1] + 20.0 <= (p.y + s.height as i32) as f64
        })
    };
    if let Some(frame) = frame.filter(on_screen) {
        let _ = window.set_position(PhysicalPosition::new(frame[0] as i32, frame[1] as i32));
        let _ = window.set_size(PhysicalSize::new(frame[2] as u32, frame[3] as u32));
        return;
    }
    if let Ok(Some(monitor)) = window.primary_monitor() {
        let (position, size, scale) = (monitor.position(), monitor.size(), monitor.scale_factor());
        let width = (size.width as f64 * 0.6).min(1000.0 * scale);
        let height = 230.0 * scale;
        let x = position.x as f64 + (size.width as f64 - width) / 2.0;
        let y = position.y as f64 + size.height as f64 - height - 90.0 * scale;
        let _ = window.set_size(PhysicalSize::new(width as u32, height as u32));
        let _ = window.set_position(PhysicalPosition::new(x as i32, y as i32));
    }
}

#[tauri::command]
fn reset_overlay(app: AppHandle) {
    place_overlay(&app, None);
}

fn remember_overlay_frame(app: &AppHandle) {
    let (Some(window), Some(engine)) = (app.get_webview_window(OVERLAY), app.try_state::<Arc<Engine>>()) else { return };
    if let (Ok(position), Ok(size)) = (window.outer_position(), window.outer_size()) {
        engine.set_overlay_frame([position.x as f64, position.y as f64, size.width as f64, size.height as f64]);
    }
}

fn main() {
    let app = tauri::Builder::default()
        .invoke_handler(tauri::generate_handler![
            snapshot,
            strings,
            options,
            appearance,
            ui_log,
            show_main,
            open_settings,
            confirm_start,
            focus_overlay,
            quit,
            copy_text,
            copy_session,
            devices,
            toggle_listening,
            set_translate,
            new_session,
            open_session,
            delete_session,
            rename_session,
            session_text,
            update_settings,
            set_api_key,
            list_models,
            test_service,
            prepare_local_model,
            model_status,
            dismiss_notice,
            layout_rows,
            open_path,
            reset_overlay,
        ])
        .setup(|app| {
            let engine = Engine::new(app.handle().clone());
            app.manage(engine.clone());
            create_windows(app)?;
            // Debug builds can be shown in light or dark whatever the system uses, for screenshots.
            #[cfg(debug_assertions)]
            if let Ok(theme) = std::env::var("LIVETRANS_THEME") {
                app.set_theme(match theme.as_str() {
                    "dark" => Some(tauri::Theme::Dark),
                    "light" => Some(tauri::Theme::Light),
                    _ => None,
                });
            }
            let settings = engine.settings();
            place_overlay(app.handle(), settings.overlay.frame);
            show_overlay(app.handle(), settings.overlay.visible);
            // Sessions and settings are saved a second after they change.
            let saver = engine.clone();
            tauri::async_runtime::spawn(async move {
                loop {
                    tokio::time::sleep(std::time::Duration::from_secs(1)).await;
                    saver.save_now();
                }
            });
            Ok(())
        })
        .on_window_event(|window, event| match (window.label(), event) {
            // Closing the main window leaves the floating subtitles, as on the Mac; their menu
            // opens it again or quits. Without them, closing it quits.
            (MAIN, WindowEvent::CloseRequested { api, .. }) => {
                let overlay_shown = window.app_handle().get_webview_window(OVERLAY).is_some_and(|w| w.is_visible().unwrap_or(false));
                if overlay_shown {
                    api.prevent_close();
                    let _ = window.hide();
                } else {
                    window.app_handle().exit(0);
                }
            }
            (OVERLAY, WindowEvent::Moved(_) | WindowEvent::Resized(_)) => remember_overlay_frame(window.app_handle()),
            _ => {}
        })
        .build(tauri::generate_context!())
        .expect("LiveTrans could not start");

    app.run(|handle, event| {
        if let RunEvent::Exit = event {
            // Stop the llama-servers and save what is unsaved.
            if let Some(engine) = handle.try_state::<Arc<Engine>>() {
                let engine = engine.inner().clone();
                tauri::async_runtime::block_on(engine.shutdown());
            }
        }
    });
}
