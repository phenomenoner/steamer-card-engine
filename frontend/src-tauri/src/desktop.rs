//! Native host for a source checkout. Portable editions keep their offline-only service.
#![cfg_attr(target_os = "windows", windows_subsystem = "windows")]

use std::env;
use std::io::{BufRead, BufReader, Read};
use std::path::Path;
use std::process::{Child, ChildStdin, Command, ExitCode, Stdio};
use std::sync::{mpsc, Arc, Mutex, OnceLock};
use std::thread;
use std::time::Duration;
use tauri::{
    webview::{NewWindowResponse, PageLoadEvent},
    Manager, RunEvent, Url, WebviewUrl, WebviewWindowBuilder, WindowEvent,
};

/// The pipe is the ownership token. Closing it asks Uvicorn to drain and archive
/// its workers, including if the window process terminates unexpectedly.
struct Service {
    child: Child,
    owner: ChildStdin,
    ready: mpsc::Receiver<String>,
}

fn start(root: &Path) -> Result<Service, &'static str> {
    let python = root.join(".venv/Scripts/python.exe");
    let entry = root.join("tools/start_acceptance.py");
    if !python.is_file() || !entry.is_file() || !root.join("frontend/dist/index.html").is_file() {
        return Err("missing");
    }
    let mut command = Command::new(python);
    command
        .current_dir(root)
        .env("PYTHONUTF8", "1")
        .args(["-B", "-u"])
        .arg(entry)
        .arg("--desktop-service")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(0x08000000); // CREATE_NO_WINDOW
    }
    let mut child = command.spawn().map_err(|_| "failed")?;
    let owner = child.stdin.take().ok_or("failed")?;
    let stdout = child.stdout.take().ok_or("failed")?;
    let (sender, ready) = mpsc::sync_channel(1);
    thread::spawn(move || {
        let mut reader = BufReader::new(stdout);
        let mut line = String::new();
        if reader.by_ref().take(64).read_line(&mut line).is_ok() {
            let _ = sender.send(line);
        }
        // Keep draining any later messages without retaining SDK or account output.
        let _ = std::io::copy(&mut reader, &mut std::io::sink());
    });
    Ok(Service {
        child,
        owner,
        ready,
    })
}

fn destination(line: &str, acceptance: bool) -> Result<Url, &'static str> {
    if line.trim_end() == "STEAMER_BUSY" {
        return Err("busy");
    }
    let port = line
        .trim_end()
        .strip_prefix("STEAMER_READY ")
        .and_then(|v| v.parse::<u16>().ok())
        .filter(|port| *port > 0)
        .ok_or("failed")?;
    let page = if acceptance { "v3/acceptance" } else { "v3" };
    Url::parse(&format!("http://127.0.0.1:{port}/#{page}")).map_err(|_| "failed")
}

fn allows_navigation(url: &Url, owner: &Url) -> bool {
    url.scheme() == "http"
        && url.origin() == owner.origin()
        && url.username().is_empty()
        && url.password().is_none()
}

fn status_page(url: &Url) -> bool {
    matches!(url.scheme(), "http" | "https")
        && url.host_str() == Some("tauri.localhost")
        && url.port().is_none()
        && url.username().is_empty()
        && url.password().is_none()
        && matches!(url.path(), "/" | "/index.html")
}

enum Lifetime {
    Owned(ChildStdin),
    Closing,
    ErrorPage,
}

fn main() -> ExitCode {
    let acceptance = env::args_os().skip(1).any(|arg| arg == "--acceptance");
    // Resolve from the binary, never from an untrusted caller's working directory.
    let result = env::current_exe()
        .ok()
        .and_then(|exe| {
            let root = exe.ancestors().nth(5)?;
            Some(start(root))
        })
        .unwrap_or(Err("missing"));
    let (initial, lifetime, service) = match result {
        Ok(Service {
            child,
            owner,
            ready,
        }) => ("starting", Lifetime::Owned(owner), Some((child, ready))),
        Err(reason) => (reason, Lifetime::ErrorPage, None),
    };
    let lifetime = Arc::new(Mutex::new(lifetime));
    let origin = Arc::new(OnceLock::<Url>::new());
    let allowed = Arc::clone(&origin);
    let (loaded, status) = mpsc::sync_channel(1);
    let app = tauri::Builder::default()
        .setup(move |app| {
            let (width, height) = if initial == "starting" {
                (1380.0, 920.0)
            } else {
                (680.0, 450.0)
            };
            let url = WebviewUrl::App(format!("index.html#{initial}").into());
            WebviewWindowBuilder::new(app, "desktop", url)
                .title("Steamer · 策略工作台")
                .inner_size(width, height)
                .min_inner_size(480.0, 360.0)
                .center()
                .on_new_window(|_, _| NewWindowResponse::Deny)
                .on_navigation(move |url| match allowed.get() {
                    Some(page) => allows_navigation(url, page),
                    None => status_page(url),
                })
                .on_page_load(move |_, event| {
                    if event.event() == PageLoadEvent::Finished && status_page(event.url()) {
                        let _ = loaded.try_send(event.url().clone());
                    }
                })
                .build()?;
            Ok(())
        })
        .build(tauri::generate_context!("desktop/tauri.conf.json"));
    let Ok(app) = app else {
        return ExitCode::FAILURE;
    };
    if let Some((mut child, ready)) = service {
        let handle = app.handle().clone();
        let state = Arc::clone(&lifetime);
        thread::spawn(move || {
            // Show the bundled status page during a cold Python/catalog start.
            // Only the exact child may supply the endpoint on its private pipe.
            let page = status.recv_timeout(Duration::from_secs(30));
            let result = ready
                .recv_timeout(Duration::from_secs(90))
                .map_err(|_| "failed")
                .and_then(|line| destination(&line, acceptance));
            let mut failed = false;
            if matches!(*state.lock().unwrap(), Lifetime::Owned(_)) {
                let win = handle.get_webview_window("desktop");
                let navigation = result.and_then(|url| {
                    let window = win.as_ref().ok_or("failed")?;
                    origin.set(url.clone()).map_err(|_| "failed")?;
                    window.navigate(url).map_err(|_| "failed")
                });
                if let Err(reason) = navigation {
                    {
                        let mut guard = state.lock().unwrap();
                        if matches!(*guard, Lifetime::Owned(_)) {
                            *guard = Lifetime::ErrorPage;
                            failed = true;
                        }
                    }
                    if failed {
                        if let (Some(window), Ok(mut url)) = (win, page) {
                            url.set_fragment(Some(reason));
                            if window.navigate(url).is_err() {
                                handle.exit(1);
                            }
                        } else {
                            handle.exit(1);
                        }
                    }
                }
            }
            // Also covers "關閉服務" from the acceptance page.
            let clean = child.wait().is_ok_and(|status| status.success());
            if !failed {
                handle.exit(if clean { 0 } else { 1 });
            }
        });
    }
    app.run(move |handle, event| {
        if let RunEvent::WindowEvent {
            event: WindowEvent::CloseRequested { api, .. },
            ..
        } = event
        {
            // Do not wait for WebView2 teardown before notifying the service.
            // The child waiter requests exit after Uvicorn releases the database.
            let mut state = lifetime.lock().unwrap();
            match &*state {
                Lifetime::ErrorPage => {
                    api.prevent_close();
                    drop(state);
                    handle.exit(1);
                }
                Lifetime::Closing => api.prevent_close(),
                Lifetime::Owned(_) => {
                    api.prevent_close();
                    if let Lifetime::Owned(pipe) = std::mem::replace(&mut *state, Lifetime::Closing)
                    {
                        drop(pipe);
                    }
                    drop(state);
                    if let Some(win) = handle.get_webview_window("desktop") {
                        let _ = win.set_title("Steamer · 正在停止工作台並核對未完成項目");
                    }
                }
            }
        }
    });
    ExitCode::SUCCESS
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_private_ready_messages_select_the_workbench() {
        assert_eq!(destination("STEAMER_BUSY\n", false), Err("busy"));
        for bad in [
            "",
            "READY 8048",
            "STEAMER_READY 0",
            "STEAMER_READY 65536",
            "STEAMER_READY 8048/",
        ] {
            assert!(destination(bad, true).is_err());
        }
        assert_eq!(
            destination("STEAMER_READY 8048\r\n", true)
                .unwrap()
                .as_str(),
            "http://127.0.0.1:8048/#v3/acceptance"
        );
        assert!(status_page(
            &Url::parse("http://tauri.localhost/index.html#starting").unwrap()
        ));
        assert!(!status_page(
            &Url::parse("http://127.0.0.1:8048/#v3").unwrap()
        ));
    }

    #[test]
    fn navigation_is_limited_to_this_session() {
        let page = Url::parse("http://127.0.0.1:8048/#v3").unwrap();
        for value in [
            "http://127.0.0.1:8040/",
            "http://localhost:8048/",
            "https://127.0.0.1:8048/",
            "http://user@127.0.0.1:8048/",
            "http://127.0.0.1:8048@elsewhere.test/",
            "file:///C:/",
            "https://example.org/",
        ] {
            assert!(
                !allows_navigation(&Url::parse(value).unwrap(), &page),
                "{value}"
            );
        }
        assert!(allows_navigation(
            &page.join("#v3/acceptance").unwrap(),
            &page
        ));
    }
}
