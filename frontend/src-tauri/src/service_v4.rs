use std::env;
use std::fs::{self, OpenOptions};
use std::io::{self, Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::thread;
use std::time::{Duration, Instant};

pub struct BundledService { python: PathBuf, entry: PathBuf }

fn address() -> SocketAddr { SocketAddr::from(([127, 0, 0, 1], 8040)) }

fn healthy(directory: &Path) -> bool {
    let Ok(mut stream) = TcpStream::connect_timeout(&address(), Duration::from_millis(300)) else { return false };
    let _ = stream.set_read_timeout(Some(Duration::from_millis(500)));
    if stream.write_all(b"GET /api/offline/workshop/v4/health HTTP/1.0\r\nHost: 127.0.0.1:8040\r\nConnection: close\r\n\r\n").is_err() { return false; }
    let mut response = String::new();
    if stream.take(16384).read_to_string(&mut response).is_err() { return false; }
    let Some((head, body)) = response.split_once("\r\n\r\n") else { return false };
    let Ok(body) = serde_json::from_str::<serde_json::Value>(body) else { return false };
    (head.starts_with("HTTP/1.0 200 ") || head.starts_with("HTTP/1.1 200 "))
        && body["service"] == "steamer-workshop-v4" && body["protocol"] == 4 && body["status"] == "ok"
        && matches!((body["data_directory"].as_str().and_then(|path| fs::canonicalize(path).ok()), fs::canonicalize(directory)), (Some(actual), Ok(expected)) if actual == expected)
}
impl BundledService {
    pub fn locate() -> Option<Self> {
        let executable = env::current_exe().ok()?;
        let directory = executable.parent()?;
        let python = directory.join("python").join("python.exe");
        let entry = directory.join("workshop_v4_portable_entry.py");
        (python.is_file() && entry.is_file()).then_some(Self { python, entry })
    }
    pub fn start(self) -> io::Result<()> {
        let directory = env::var_os("STEAMER_V4_DATA").map(PathBuf::from)
            .or_else(|| env::var_os("LOCALAPPDATA").map(|root| PathBuf::from(root).join("SteamerWorkbenchV4")))
            .ok_or_else(|| io::Error::other("找不到本機資料目錄"))?;
        fs::create_dir_all(&directory)?;
        if healthy(&directory) { return Ok(()); }
        if TcpStream::connect_timeout(&address(), Duration::from_millis(200)).is_ok() {
            return Err(io::Error::other("8040 服務身分或資料目錄不符"));
        }
        let log = OpenOptions::new().create(true).append(true).open(directory.join("service.log"))?;
        let mut command = Command::new(self.python);
        command.arg("-B").arg(&self.entry)
            .env("STEAMER_V4_DATA", &directory).env("STEAMER_V3_DATA", &directory)
            .env("STEAMER_WORKSHOP_V4", "1").env("STEAMER_WORKSHOP_DATABASE", directory.join("workshop.sqlite3"))
            .stdin(Stdio::null()).stdout(Stdio::from(log.try_clone()?)).stderr(Stdio::from(log));
        #[cfg(windows)]
        { use std::os::windows::process::CommandExt; command.creation_flags(0x08000000); }
        let mut child = command.spawn()?;
        let deadline = Instant::now() + Duration::from_secs(10);
        while Instant::now() < deadline {
            if healthy(&directory) { return Ok(()); }
            if let Some(status) = child.try_wait()? { return Err(io::Error::other(format!("工坊程序已結束：{status}"))); }
            thread::sleep(Duration::from_millis(100));
        }
        Err(io::Error::other("V4 工坊未通過健康檢查，請查看 service.log"))
    }
}
