use super::ReplayParameters;
use serde_json::{json, Value};
use std::io::{BufRead, BufReader, Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{mpsc, Mutex};
use std::thread;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

const MAX_PARAMETERS: usize = 4096;
const MAX_RESPONSE: u64 = 256 * 1024;
const WORKER_TIMEOUT: Duration = Duration::from_secs(10);
static NEXT_LAUNCH: AtomicU64 = AtomicU64::new(1);

#[derive(Default)]
pub(super) struct Engine {
    worker: Mutex<Option<Worker>>,
    closing: AtomicBool,
}

impl Engine {
    pub(super) fn replay(&self, parameters: ReplayParameters) -> Result<Value, String> {
        let mut slot = self.worker.try_lock().map_err(|_| "另一筆回放正在執行")?;
        if self.closing.load(Ordering::Acquire) {
            return Err("工作台正在關閉".into());
        }
        let bytes = serde_json::to_vec(&parameters).map_err(|e| e.to_string())?;
        if bytes.len() > MAX_PARAMETERS {
            return Err("參數超過回放引擎限制".into());
        }
        if let Some(worker) = slot.as_mut() {
            if worker
                .child
                .try_wait()
                .map_err(|e| e.to_string())?
                .is_some()
            {
                *slot = None;
            }
        }
        if slot.is_none() {
            *slot = Some(Worker::start()?);
        }
        let result = slot
            .as_mut()
            .expect("worker initialized")
            .request(parameters);
        let payload = result.inspect_err(|_| {
            // A broken pipe or timeout leaves this request's outcome uncertain.
            // Retire the worker. Only a later caller may submit another request.
            *slot = None;
        })?;
        if payload["status"] == "input_error" {
            return Err(payload["detail"]
                .as_str()
                .unwrap_or("引擎無法執行本次回放")
                .into());
        }
        Ok(payload)
    }

    pub(super) fn begin_close(&self) {
        self.closing.store(true, Ordering::Release);
    }

    pub(super) fn close(&self) {
        self.begin_close();
        // An outstanding request has a bounded response wait.
        self.worker.lock().unwrap_or_else(|e| e.into_inner()).take();
    }
}

struct Worker {
    child: Child,
    launch_id: String,
    requests: mpsc::SyncSender<Vec<u8>>,
    replies: mpsc::Receiver<Result<Value, String>>,
    next_id: u64,
}

#[cfg(all(windows, feature = "portable-python"))]
fn worker_root() -> Result<PathBuf, String> {
    std::env::current_exe()
        .map_err(|error| error.to_string())?
        .parent()
        .map(Path::to_path_buf)
        .ok_or_else(|| "找不到離線工作台安裝目錄".into())
}

#[cfg(not(all(windows, feature = "portable-python")))]
fn worker_root() -> Result<PathBuf, String> {
    Ok(Path::new(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .and_then(Path::parent)
        .expect("frontend/src-tauri")
        .to_path_buf())
}

#[cfg(all(windows, feature = "portable-python"))]
fn python_command(root: &Path) -> Result<Command, String> {
    use std::os::windows::process::CommandExt;
    let mut command = Command::new(root.join("python/python.exe"));
    command
        .env_remove("__PYVENV_LAUNCHER__")
        .creation_flags(0x08000000); // CREATE_NO_WINDOW
    Ok(command)
}

#[cfg(all(windows, not(feature = "portable-python")))]
use self::checkout_python_command as python_command;

#[cfg(all(windows, any(not(feature = "portable-python"), test)))]
fn checkout_python_command(root: &Path) -> Result<Command, String> {
    use std::os::windows::process::CommandExt;
    let venv = root.join(".venv");
    let config = std::fs::read_to_string(venv.join("pyvenv.cfg")).map_err(|e| e.to_string())?;
    let home = config
        .lines()
        .filter_map(|line| line.split_once('='))
        .find(|(key, _)| key.trim() == "home")
        .map(|(_, path)| Path::new(path.trim()))
        .filter(|path| path.is_absolute())
        .ok_or("找不到專案虛擬環境的 Python 安裝位置")?;
    // Launch the interpreter itself with CPython's venv launcher setting.
    // The owned child handle then belongs to the worker, not to a forwarding EXE.
    let mut command = Command::new(home.join("python.exe"));
    command.env("__PYVENV_LAUNCHER__", venv.join("Scripts/python.exe"));
    command.creation_flags(0x08000000); // CREATE_NO_WINDOW
    Ok(command)
}

#[cfg(not(windows))]
fn python_command(root: &Path) -> Result<Command, String> {
    Ok(Command::new(root.join(".venv/bin/python")))
}

fn read_frame(reader: &mut impl BufRead) -> Result<Value, String> {
    let mut bytes = Vec::new();
    reader
        .take(MAX_RESPONSE + 1)
        .read_until(b'\n', &mut bytes)
        .map_err(|e| e.to_string())?;
    if bytes.len() as u64 > MAX_RESPONSE || bytes.last() != Some(&b'\n') {
        return Err("引擎連線中斷或回覆超過限制".into());
    }
    serde_json::from_slice(&bytes).map_err(|_| "引擎回覆格式錯誤".into())
}

impl Worker {
    fn start() -> Result<Self, String> {
        let root = worker_root()?;
        let mut command = python_command(&root)?;
        command
            .args([
                "-I",
                "-B",
                "-u",
                "-m",
                "steamer_card_engine.demo_workbench",
                "--worker",
            ])
            .current_dir(root);
        Self::launch(&mut command)
    }

    fn launch(command: &mut Command) -> Result<Self, String> {
        // Correlates generations of our owned pipe. This identifier is not a credential.
        let now = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map_err(|e| e.to_string())?;
        let generation = NEXT_LAUNCH
            .fetch_update(Ordering::Relaxed, Ordering::Relaxed, |value| {
                value.checked_add(1)
            })
            .map_err(|_| "引擎啟動序號已用盡")?;
        let launch_id = format!(
            "{:x}-{:x}-{:x}",
            std::process::id(),
            now.as_nanos(),
            generation
        );
        let mut child = command
            .env("STEAMER_WORKER_LAUNCH_ID", &launch_id)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()
            .map_err(|e| format!("無法啟動專案的離線引擎 ({e})"))?;
        let mut stdin = child.stdin.take().expect("piped stdin");
        let mut stdout = BufReader::new(child.stdout.take().expect("piped stdout"));
        let (requests, incoming) = mpsc::sync_channel::<Vec<u8>>(1);
        let (outgoing, replies) = mpsc::sync_channel(1);
        let worker = Self {
            child,
            launch_id,
            requests,
            replies,
            next_id: 1,
        };
        thread::Builder::new()
            .name("steamer-paper-stdio".into())
            .spawn(move || {
                if outgoing.send(read_frame(&mut stdout)).is_err() {
                    return;
                }
                for bytes in incoming {
                    let result = stdin
                        .write_all(&bytes)
                        .and_then(|_| stdin.flush())
                        .map_err(|e| e.to_string())
                        .and_then(|_| read_frame(&mut stdout));
                    let failed = result.is_err();
                    if outgoing.send(result).is_err() || failed {
                        break;
                    }
                }
            })
            .map_err(|e| e.to_string())?;
        let ready = worker.receive()?;
        if ready
            != json!({
                "protocol": "steamer-desktop", "version": 2, "worker": "steamer_card_engine.demo_workbench",
                "capabilities": ["synthetic.offline_replay"], "pid": worker.child.id(),
                "launch_id": worker.launch_id
            })
        {
            return Err("離線引擎的身分、版本或能力與工作台不符".into());
        }
        Ok(worker)
    }

    fn receive(&self) -> Result<Value, String> {
        self.replies
            .recv_timeout(WORKER_TIMEOUT)
            .map_err(|_| "等候離線引擎回覆逾時或連線中斷".to_owned())?
    }

    fn request(&mut self, parameters: ReplayParameters) -> Result<Value, String> {
        let id = self.next_id;
        self.next_id = id.checked_add(1).ok_or("引擎請求序號已用盡")?;
        let mut bytes = serde_json::to_vec(
            &json!({"launch_id": self.launch_id, "id": id, "parameters": parameters}),
        )
        .map_err(|e| e.to_string())?;
        bytes.push(b'\n');
        self.requests
            .try_send(bytes)
            .map_err(|_| "無法送出離線引擎請求")?;
        let mut frame = self.receive()?;
        if frame["launch_id"].as_str() != Some(self.launch_id.as_str())
            || frame["id"].as_u64() != Some(id)
            || !matches!(
                frame["result"]["status"].as_str(),
                Some("ok" | "input_error")
            )
        {
            return Err("離線引擎回覆與本次請求不符".into());
        }
        Ok(frame["result"].take())
    }
}

impl Drop for Worker {
    fn drop(&mut self) {
        // Kill and reap the exact process handle. It owns no subprocesses.
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const PEER: &str = r#"
import json, os, sys
launch_id = os.environ['STEAMER_WORKER_LAUNCH_ID']
ready = dict(protocol='steamer-desktop', version=2, worker='steamer_card_engine.demo_workbench',
             capabilities=['synthetic.offline_replay'], pid=os.getpid(), launch_id=launch_id)
ready.update(json.loads(sys.argv[1]))
print(json.dumps(ready), flush=True)
for line in sys.stdin:
    request = json.loads(line)
    print(json.dumps({'id': request['id'], 'launch_id': sys.argv[2], 'result': {'status': 'ok'}}), flush=True)
"#;

    fn fixture_peer(override_fields: Value, prior_launch: &str) -> Result<Worker, String> {
        let root = Path::new(env!("CARGO_MANIFEST_DIR"))
            .parent()
            .unwrap()
            .parent()
            .unwrap();
        #[cfg(windows)]
        let mut command = checkout_python_command(root).unwrap();
        #[cfg(not(windows))]
        let mut command = python_command(root).unwrap();
        command.args([
            "-I",
            "-B",
            "-u",
            "-c",
            PEER,
            &override_fields.to_string(),
            prior_launch,
        ]);
        Worker::launch(&mut command)
    }

    #[test]
    fn new_child_must_match_identity_protocol_capabilities_and_current_generation() {
        #[cfg(all(windows, feature = "portable-python"))]
        let previous = fixture_peer(json!({}), "").unwrap();
        #[cfg(not(all(windows, feature = "portable-python")))]
        let previous = Worker::start().unwrap();
        let old_pid = previous.child.id();
        let old_launch = previous.launch_id.clone();
        drop(previous);

        for fields in [
            json!({"protocol": "other"}),
            json!({"version": 1}),
            json!({"worker": "other"}),
            json!({"pid": 0}),
            json!({"capabilities": []}),
            json!({"capabilities": ["synthetic.offline_replay", "extra"]}),
            json!({"pid": old_pid, "launch_id": old_launch}),
            json!({"launch_id": old_launch}),
        ] {
            assert_eq!(
                fixture_peer(fields.clone(), &old_launch).err().as_deref(),
                Some("離線引擎的身分、版本或能力與工作台不符"),
                "{fields}"
            );
        }
        // This new child legitimately passed readiness but returns an earlier launch's reply.
        let mut peer = fixture_peer(json!({}), &old_launch).unwrap();
        let result = peer.request(ReplayParameters {
            symbol: "DEMO_A".into(),
            take_profit: "105".into(),
            stop_loss: "97".into(),
            lots: 2,
        });
        assert_eq!(result.unwrap_err(), "離線引擎回覆與本次請求不符");
    }
}
