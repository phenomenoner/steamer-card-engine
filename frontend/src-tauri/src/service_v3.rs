use std::env;
use std::fs::{self, OpenOptions};
use std::io;
use std::net::{SocketAddr, TcpStream};
use std::path::PathBuf;
use std::process::{Command, Stdio};
use std::time::Duration;

pub struct BundledService {
    python: PathBuf,
    entry: PathBuf,
}

impl BundledService {
    pub fn locate() -> Option<Self> {
        let executable = env::current_exe().ok()?;
        let directory = executable.parent()?;
        let python = directory.join("python").join("python.exe");
        let entry = directory.join("workshop_v3_portable_entry.py");
        (python.is_file() && entry.is_file()).then_some(Self { python, entry })
    }

    pub fn start(self) -> io::Result<()> {
        // There can be a separately-started service. Its process remains its owner's.
        let address = SocketAddr::from(([127, 0, 0, 1], 8000));
        if TcpStream::connect_timeout(&address, Duration::from_millis(200)).is_ok() {
            return Ok(());
        }
        let directory = env::var_os("STEAMER_V3_DATA")
            .map(PathBuf::from)
            .or_else(|| env::var_os("LOCALAPPDATA").map(|root| PathBuf::from(root).join("SteamerWorkbenchV3")))
            .ok_or_else(|| io::Error::other("找不到本機資料目錄"))?;
        fs::create_dir_all(&directory)?;
        let log = OpenOptions::new().create(true).append(true).open(directory.join("service.log"))?;
        let mut command = Command::new(self.python);
        command.arg("-B").arg(&self.entry)
            .env("STEAMER_V3_DATA", &directory)
            .env("STEAMER_WORKSHOP_DATABASE", directory.join("workshop.sqlite3"))
            .env("STEAMER_V3_PORT", "8000")
            .stdin(Stdio::null())
            .stdout(Stdio::from(log.try_clone()?))
            .stderr(Stdio::from(log));
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            command.creation_flags(0x08000000); // CREATE_NO_WINDOW
        }
        // The service owns its data lock and outlives each attached window.
        command.spawn()?;
        Ok(())
    }
}
