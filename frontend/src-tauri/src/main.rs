#![cfg_attr(target_os = "windows", windows_subsystem = "windows")]

mod worker;
#[cfg(not(feature = "portable-v4"))]
mod service_v3;
#[cfg(feature = "portable-v4")]
mod service_v4;

use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::fs::{self, File, OpenOptions};
use std::io;
use std::path::Path;
use std::process::ExitCode;
use std::sync::Arc;
use tauri::menu::{CheckMenuItem, Menu, MenuItem, Submenu};
use tauri::Manager;

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct ReplayParameters {
    symbol: String,
    take_profit: String,
    stop_loss: String,
    lots: u32,
}

#[tauri::command]
async fn offline_replay(
    parameters: ReplayParameters,
    engine: tauri::State<'_, Arc<worker::Engine>>,
) -> Result<Value, String> {
    let engine = Arc::clone(engine.inner());
    tauri::async_runtime::spawn_blocking(move || engine.replay(parameters))
        .await
        .map_err(|e| e.to_string())?
}

fn claim_instance(directory: &Path) -> io::Result<File> {
    fs::create_dir_all(directory)?;
    let mut options = OpenOptions::new();
    options.read(true).write(true).create(true).truncate(false);
    #[cfg(windows)]
    {
        use std::os::windows::fs::OpenOptionsExt;
        // Allow competing opens to observe the lock, but prevent renaming or deleting it.
        options.share_mode(0x1 | 0x2); // FILE_SHARE_READ | FILE_SHARE_WRITE
    }
    let file = options.open(directory.join("desktop.instance.lock"))?;
    file.try_lock()?;
    Ok(file)
}

fn lifecycle_menu(app: &tauri::AppHandle) -> tauri::Result<Menu<tauri::Wry>> {
    let keep_open = CheckMenuItem::new(
        app,
        "本次關窗時最小化並保留離線引擎",
        true,
        false,
        None::<&str>,
    )?;
    let quit = MenuItem::with_id(
        app,
        "stop_workbench",
        "結束視窗與單卡回放",
        true,
        None::<&str>,
    )?;
    let submenu = Submenu::with_items(app, "工作台", true, &[&keep_open, &quit])?;
    #[cfg(target_os = "macos")]
    let menu = Menu::default(app)?;
    #[cfg(not(target_os = "macos"))]
    let menu = Menu::new(app)?;
    menu.append(&submenu)?;
    app.manage(keep_open);
    Ok(menu)
}

fn main() -> ExitCode {
    #[cfg(not(feature = "portable-v4"))]
    let bundled_service = service_v3::BundledService::locate();
    #[cfg(feature = "portable-v4")]
    let bundled_service = service_v4::BundledService::locate();
    #[cfg(feature = "portable-v4")]
    if bundled_service.is_none() {
        eprintln!("找不到 V4 工坊執行環境");
        return ExitCode::FAILURE;
    }
    let packaged_v3 = bundled_service.is_some();
    let app = tauri::Builder::default()
        .manage(Arc::new(worker::Engine::default()))
        .menu(lifecycle_menu)
        .on_page_load(move |window, load| {
            if packaged_v3 && window.label() == "main" && load.event() == tauri::webview::PageLoadEvent::Finished {
                #[cfg(not(feature = "portable-v4"))]
                let _ = window.eval("if (!window.location.hash) window.location.hash = '#v3';");
                #[cfg(feature = "portable-v4")]
                let _ = window.eval("if (!window.location.hash) window.location.hash = '#v3';");
            }
        })
        .on_menu_event(|app, event| {
            if event.id() == "stop_workbench" {
                app.state::<Arc<worker::Engine>>().begin_close();
                app.exit(0);
            }
        })
        .on_window_event(|window, event| {
            if let tauri::WindowEvent::CloseRequested { api, .. } = event {
                if window.label() == "main"
                    && window
                        .state::<CheckMenuItem<tauri::Wry>>()
                        .is_checked()
                        .unwrap_or(false)
                    && matches!(window.is_minimized(), Ok(false))
                    && window.minimize().is_ok()
                {
                    api.prevent_close();
                }
            }
        })
        .invoke_handler(tauri::generate_handler![offline_replay])
        .build(tauri::generate_context!())
        .expect("build workbench");
    // The run loop creates the configured WebView. Claim ownership first.
    let _instance = match app
        .path()
        .app_local_data_dir()
        .map_err(io::Error::other)
        .and_then(|dir| {
            #[cfg(feature = "portable-v4")]
            let dir = dir.join("v4");
            claim_instance(&dir)
        })
    {
        Ok(file) => file,
        Err(error) if error.kind() == io::ErrorKind::WouldBlock => {
            eprintln!("本機工作台已開啟");
            return ExitCode::from(2);
        }
        Err(error) => {
            eprintln!("無法取得工作台的本機執行權 ({error})");
            return ExitCode::FAILURE;
        }
    };
    if let Some(service) = bundled_service {
        if let Err(error) = service.start() {
            eprintln!("工坊服務啟動失敗：{error}");
            #[cfg(feature = "portable-v4")]
            return ExitCode::FAILURE;
        }
    }
    app.run(|app, event| {
        if matches!(event, tauri::RunEvent::Exit) {
            app.state::<Arc<worker::Engine>>().close();
        }
    });
    ExitCode::SUCCESS
}
