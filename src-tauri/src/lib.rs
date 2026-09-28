use std::{
    ffi::OsString,
    fs,
    io::{BufReader, Read, Write},
    net::{SocketAddr, TcpStream},
    path::{Path, PathBuf},
    process::{Child, ChildStdout, Command, Stdio},
    sync::{Mutex, mpsc},
    thread,
    time::{Duration, Instant},
};

use serde::{Deserialize, Serialize};
use tauri::{AppHandle, Manager, State};
use tauri_plugin_dialog::DialogExt;

const SIDECAR_READY_TIMEOUT: Duration = Duration::from_secs(8);
const SIDECAR_STOP_TIMEOUT: Duration = Duration::from_secs(15);
const SIDECAR_HEALTH_TIMEOUT: Duration = Duration::from_secs(2);
const MAX_READY_LINE_BYTES: usize = 4096;
const TAURI_ORIGIN: &str = "tauri://localhost";
const VITE_ORIGIN: &str = "http://localhost:1420";
const REPORT_ARTIFACT_FILENAMES: [&str; 2] = ["metrics.json", "analysis-metadata.json"];

#[derive(Clone, Serialize)]
#[serde(rename_all = "camelCase")]
struct DesktopSession {
    base_url: String,
    session_token: String,
}

#[derive(Deserialize)]
struct SidecarReady {
    event: String,
    host: String,
    port: u16,
    session_token: String,
}

struct SidecarProcess {
    child: Child,
    session: DesktopSession,
    port: u16,
}

#[derive(Default)]
struct SidecarSupervisor {
    process: Mutex<Option<SidecarProcess>>,
    startup_error: Mutex<Option<String>>,
}

impl SidecarSupervisor {
    fn start(&self, app: &AppHandle) {
        match SidecarProcess::spawn(app) {
            Ok(process) => {
                if let Ok(mut active) = self.process.lock() {
                    *active = Some(process);
                }
                if let Ok(mut startup_error) = self.startup_error.lock() {
                    *startup_error = None;
                }
            }
            Err(error) => {
                if let Ok(mut startup_error) = self.startup_error.lock() {
                    *startup_error = Some(error);
                }
            }
        }
    }

    fn desktop_session(&self) -> Result<DesktopSession, String> {
        let mut active = self
            .process
            .lock()
            .map_err(|_| "本机分析服务状态不可用。".to_string())?;
        if let Some(process) = active.as_mut() {
            if matches!(process.child.try_wait(), Ok(None)) {
                return Ok(process.session.clone());
            }
            *active = None;
        }
        drop(active);
        let startup_error = self
            .startup_error
            .lock()
            .map_err(|_| "本机分析服务状态不可用。".to_string())?;
        Err(startup_error
            .clone()
            .unwrap_or_else(|| "本机分析服务尚未就绪。".to_string()))
    }

    fn shutdown(&self) {
        let process = self
            .process
            .lock()
            .ok()
            .and_then(|mut active| active.take());
        if let Some(process) = process {
            process.shutdown();
        }
    }
}

impl SidecarProcess {
    fn spawn(app: &AppHandle) -> Result<Self, String> {
        let workspace = app_workspace(app)?;
        let interpreter = sidecar_interpreter()?;
        let development = cfg!(debug_assertions);
        let arguments = sidecar_command_arguments(&workspace, std::process::id(), development);
        let project_root = project_root()?;
        let mut command = Command::new(interpreter);
        command
            .args(arguments)
            .current_dir(project_root)
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::null());
        configure_sidecar_process_group(&mut command);
        let mut child = command.spawn().map_err(|_| "无法启动本机分析服务。")?;
        let stdout = match child.stdout.take() {
            Some(stdout) => stdout,
            None => {
                stop_child(&mut child);
                return Err("本机分析服务没有返回就绪状态。".to_string());
            }
        };

        let ready = match read_ready_with_timeout(stdout) {
            Ok(ready) => ready,
            Err(error) => {
                stop_child(&mut child);
                return Err(error);
            }
        };
        let (session, port) = session_from_ready_or_stop(&mut child, ready)?;
        if wait_for_sidecar_health(port).is_err() {
            stop_child(&mut child);
            return Err("本机分析服务未通过就绪探测。".to_string());
        }

        Ok(Self {
            child,
            session,
            port,
        })
    }

    fn shutdown(mut self) -> bool {
        let shutdown_acknowledged =
            request_sidecar_shutdown(self.port, &self.session.session_token).is_ok();
        let deadline = Instant::now() + SIDECAR_STOP_TIMEOUT;
        while Instant::now() < deadline {
            match self.child.try_wait() {
                Ok(Some(status)) => return shutdown_acknowledged && status.success(),
                Ok(None) => thread::sleep(Duration::from_millis(50)),
                Err(_) => break,
            }
        }
        stop_child(&mut self.child);
        false
    }
}

fn app_workspace(app: &AppHandle) -> Result<PathBuf, String> {
    let workspace = app
        .path()
        .app_data_dir()
        .map_err(|_| "无法准备本机分析工作区。".to_string())?
        .join("workspace");
    fs::create_dir_all(&workspace).map_err(|_| "无法准备本机分析工作区。".to_string())?;
    Ok(workspace)
}

fn project_root() -> Result<PathBuf, String> {
    Path::new(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .map(Path::to_path_buf)
        .ok_or_else(|| "无法定位本机分析服务。".to_string())
}

fn sidecar_interpreter() -> Result<PathBuf, String> {
    let interpreter = project_root()?.join(".venv/bin/python");
    if interpreter.is_file() {
        Ok(interpreter)
    } else {
        Err("本机分析服务所需的 Python 运行环境不可用。".to_string())
    }
}

fn sidecar_command_arguments(
    workspace: &Path,
    parent_pid: u32,
    development: bool,
) -> Vec<OsString> {
    let mut arguments = vec![
        OsString::from("-m"),
        OsString::from("repobrief.desktop_sidecar"),
        OsString::from("--workspace-root"),
        workspace.as_os_str().to_os_string(),
        OsString::from("--parent-pid"),
        OsString::from(parent_pid.to_string()),
        OsString::from("--allowed-origin"),
        OsString::from(TAURI_ORIGIN),
    ];
    if development {
        arguments.extend([
            OsString::from("--allowed-origin"),
            OsString::from(VITE_ORIGIN),
        ]);
    }
    arguments
}

fn read_ready_with_timeout(stdout: ChildStdout) -> Result<SidecarReady, String> {
    let (sender, receiver) = mpsc::sync_channel(1);
    thread::spawn(move || {
        let _ = sender.send(read_ready_message(stdout));
    });
    receiver
        .recv_timeout(SIDECAR_READY_TIMEOUT)
        .map_err(|_| "本机分析服务未在预期时间内就绪。")?
}

fn read_ready_message(stdout: ChildStdout) -> Result<SidecarReady, String> {
    let mut reader = BufReader::new(stdout);
    let mut bytes = Vec::with_capacity(256);
    for _ in 0..MAX_READY_LINE_BYTES {
        let mut byte = [0_u8; 1];
        match reader.read(&mut byte) {
            Ok(0) => return Err("本机分析服务没有返回就绪状态。".to_string()),
            Ok(_) if byte[0] == b'\n' => break,
            Ok(_) => bytes.push(byte[0]),
            Err(_) => return Err("无法读取本机分析服务状态。".to_string()),
        }
    }
    if bytes.len() == MAX_READY_LINE_BYTES {
        return Err("本机分析服务返回了无效的就绪状态。".to_string());
    }
    serde_json::from_slice(&bytes).map_err(|_| "本机分析服务返回了无效的就绪状态。".to_string())
}

fn session_from_ready(ready: SidecarReady) -> Result<DesktopSession, String> {
    if ready.event != "ready"
        || ready.host != "127.0.0.1"
        || ready.port == 0
        || !valid_session_token(&ready.session_token)
    {
        return Err("本机分析服务返回了无效的就绪状态。".to_string());
    }
    Ok(DesktopSession {
        base_url: format!("http://{}:{}", ready.host, ready.port),
        session_token: ready.session_token,
    })
}

fn session_from_ready_or_stop(
    child: &mut Child,
    ready: SidecarReady,
) -> Result<(DesktopSession, u16), String> {
    let result = session_from_ready(ready).and_then(|session| {
        let port = session
            .base_url
            .rsplit(':')
            .next()
            .and_then(|value| value.parse::<u16>().ok())
            .ok_or_else(|| "本机分析服务返回了无效的就绪状态。".to_string())?;
        Ok((session, port))
    });
    if result.is_err() {
        stop_child(child);
    }
    result
}

fn valid_session_token(value: &str) -> bool {
    value.len() >= 24
        && value
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'-' | b'_'))
}

fn request_sidecar_shutdown(port: u16, session_token: &str) -> Result<(), ()> {
    let address = SocketAddr::from(([127, 0, 0, 1], port));
    let mut stream =
        TcpStream::connect_timeout(&address, Duration::from_secs(2)).map_err(|_| ())?;
    stream
        .set_read_timeout(Some(Duration::from_secs(2)))
        .map_err(|_| ())?;
    stream
        .set_write_timeout(Some(Duration::from_secs(2)))
        .map_err(|_| ())?;
    write!(
        stream,
        "POST /api/v1/shutdown HTTP/1.1\r\nHost: 127.0.0.1\r\nX-RepoBrief-Session: {session_token}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
    )
    .map_err(|_| ())?;
    let mut response = [0_u8; 16];
    let read = stream.read(&mut response).map_err(|_| ())?;
    if response[..read].starts_with(b"HTTP/1.1 200") {
        Ok(())
    } else {
        Err(())
    }
}

fn wait_for_sidecar_health(port: u16) -> Result<(), ()> {
    let deadline = Instant::now() + SIDECAR_HEALTH_TIMEOUT;
    while Instant::now() < deadline {
        if request_sidecar_health(port).is_ok() {
            return Ok(());
        }
        thread::sleep(Duration::from_millis(25));
    }
    Err(())
}

fn request_sidecar_health(port: u16) -> Result<(), ()> {
    let address = SocketAddr::from(([127, 0, 0, 1], port));
    let mut stream =
        TcpStream::connect_timeout(&address, Duration::from_millis(250)).map_err(|_| ())?;
    stream
        .set_read_timeout(Some(Duration::from_millis(250)))
        .map_err(|_| ())?;
    stream
        .set_write_timeout(Some(Duration::from_millis(250)))
        .map_err(|_| ())?;
    write!(
        stream,
        "GET /health HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n"
    )
    .map_err(|_| ())?;
    let mut response = [0_u8; 16];
    let read = stream.read(&mut response).map_err(|_| ())?;
    if response[..read].starts_with(b"HTTP/1.1 200") {
        Ok(())
    } else {
        Err(())
    }
}

fn stop_child(child: &mut Child) {
    #[cfg(unix)]
    {
        let process_group = format!("-{}", child.id());
        let _ = Command::new("/bin/kill")
            .args(["-KILL", &process_group])
            .stderr(Stdio::null())
            .status();
    }
    let _ = child.kill();
    let _ = child.wait();
}

fn configure_sidecar_process_group(command: &mut Command) {
    #[cfg(unix)]
    {
        use std::os::unix::process::CommandExt;

        command.process_group(0);
    }
    #[cfg(not(unix))]
    {
        let _ = command;
    }
}

#[tauri::command]
fn desktop_session(supervisor: State<'_, SidecarSupervisor>) -> Result<DesktopSession, String> {
    supervisor.desktop_session()
}

fn validate_report_artifact_filename(filename: &str) -> Result<(), String> {
    if REPORT_ARTIFACT_FILENAMES.contains(&filename)
        && Path::new(filename)
            .file_name()
            .and_then(|name| name.to_str())
            == Some(filename)
    {
        Ok(())
    } else {
        Err("不允许保存该报告产物。".to_string())
    }
}

#[tauri::command]
async fn save_report_artifact(
    app: AppHandle,
    filename: String,
    content: Vec<u8>,
) -> Result<bool, String> {
    validate_report_artifact_filename(&filename)?;
    tauri::async_runtime::spawn_blocking(move || {
        let Some(file_path) = app
            .dialog()
            .file()
            .set_file_name(filename)
            .blocking_save_file()
        else {
            return Ok(false);
        };
        let path = file_path
            .into_path()
            .map_err(|_| "无法确定报告产物保存位置。".to_string())?;
        fs::write(path, content).map_err(|_| "无法保存报告产物。".to_string())?;
        Ok(true)
    })
    .await
    .map_err(|_| "报告产物保存任务未完成。".to_string())?
}

pub fn run() {
    let app = tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .setup(|app| {
            let supervisor = SidecarSupervisor::default();
            supervisor.start(app.handle());
            app.manage(supervisor);
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            desktop_session,
            save_report_artifact
        ])
        .build(tauri::generate_context!())
        .expect("error while building RepoBrief desktop application");
    app.run(|app_handle, event| {
        if matches!(
            event,
            tauri::RunEvent::ExitRequested { .. } | tauri::RunEvent::Exit
        ) && let Some(supervisor) = app_handle.try_state::<SidecarSupervisor>()
        {
            supervisor.shutdown();
        }
    });
}

#[cfg(test)]
mod tests {
    use std::{
        fs,
        io::{BufRead, BufReader, Read},
        path::Path,
        process::{Command, Stdio},
        thread,
        time::{SystemTime, UNIX_EPOCH},
    };

    #[cfg(unix)]
    use std::os::unix::process::CommandExt;

    use super::{
        SidecarProcess, SidecarReady, project_root, read_ready_with_timeout, session_from_ready,
        session_from_ready_or_stop, sidecar_command_arguments, sidecar_interpreter,
        validate_report_artifact_filename,
    };

    #[test]
    fn report_artifact_save_accepts_only_the_two_declared_json_files() {
        assert!(validate_report_artifact_filename("metrics.json").is_ok());
        assert!(validate_report_artifact_filename("analysis-metadata.json").is_ok());
        assert!(validate_report_artifact_filename("../metrics.json").is_err());
        assert!(validate_report_artifact_filename("other.json").is_err());
        assert!(validate_report_artifact_filename("metrics.json/child").is_err());
    }

    #[test]
    fn invalid_ready_state_stops_the_spawned_sidecar() {
        let mut command = Command::new(sidecar_interpreter().expect("test interpreter"));
        command
            .args(["-c", "import time; time.sleep(60)"])
            .stdout(Stdio::null())
            .stderr(Stdio::null());
        #[cfg(unix)]
        command.process_group(0);
        let mut child = command.spawn().expect("test sidecar process must start");
        let invalid = SidecarReady {
            event: "ready".to_string(),
            host: "127.0.0.1".to_string(),
            port: 0,
            session_token: "valid-looking-session-token".to_string(),
        };

        let result = session_from_ready_or_stop(&mut child, invalid);

        assert!(result.is_err());
        assert!(
            child.try_wait().expect("test process status").is_some(),
            "invalid handshake must not leave the sidecar running",
        );
    }

    #[test]
    fn sidecar_arguments_bind_the_session_to_tauri_and_its_parent_process() {
        let arguments = sidecar_command_arguments(Path::new("/tmp/repobrief"), 4242, true);
        let arguments = arguments
            .iter()
            .map(|argument| argument.to_string_lossy().into_owned())
            .collect::<Vec<_>>();

        assert_eq!(
            arguments,
            [
                "-m",
                "repobrief.desktop_sidecar",
                "--workspace-root",
                "/tmp/repobrief",
                "--parent-pid",
                "4242",
                "--allowed-origin",
                "tauri://localhost",
                "--allowed-origin",
                "http://localhost:1420",
            ]
        );
    }

    #[test]
    fn shutdown_uses_the_authenticated_sidecar_endpoint_before_forcing_exit() {
        let unique = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .expect("system clock must be after Unix epoch")
            .as_nanos();
        let workspace = project_root()
            .expect("project root")
            .join("src-tauri/target/test-workspaces")
            .join(format!("repobrief-sidecar-test-{unique}"));
        fs::create_dir_all(&workspace).expect("test workspace must be created");
        let mut child = Command::new(sidecar_interpreter().expect("test interpreter"))
            .args(sidecar_command_arguments(
                &workspace,
                std::process::id(),
                false,
            ))
            .current_dir(project_root().expect("project root"))
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .expect("test sidecar must start");
        let stdout = child.stdout.take().expect("test sidecar stdout");
        let mut stderr = child.stderr.take().expect("test sidecar stderr");
        let ready = match read_ready_with_timeout(stdout) {
            Ok(ready) => ready,
            Err(error) => {
                super::stop_child(&mut child);
                let mut diagnostic = String::new();
                let _ = stderr.read_to_string(&mut diagnostic);
                panic!("test sidecar must announce readiness: {error}; stderr: {diagnostic}");
            }
        };
        let session = session_from_ready(ready).expect("test sidecar session");
        let port = session
            .base_url
            .rsplit(':')
            .next()
            .and_then(|value| value.parse::<u16>().ok())
            .expect("test sidecar port");
        assert!(super::wait_for_sidecar_health(port).is_ok());

        let stopped_normally = SidecarProcess {
            child,
            session,
            port,
        }
        .shutdown();

        let _ = fs::remove_dir_all(workspace);
        assert!(stopped_normally);
    }

    #[cfg(unix)]
    #[test]
    fn forced_sidecar_cleanup_terminates_its_worker_process_group() {
        let script = concat!(
            "import subprocess, sys, time\n",
            "worker = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n",
            "print(worker.pid, flush=True)\n",
            "time.sleep(60)",
        );
        let mut command = Command::new(sidecar_interpreter().expect("test interpreter"));
        command
            .args(["-c", script])
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .process_group(0);
        let mut child = command.spawn().expect("test parent must start");
        let stdout = child.stdout.take().expect("test parent stdout");
        let mut reader = BufReader::new(stdout);
        let mut worker_pid = String::new();
        reader
            .read_line(&mut worker_pid)
            .expect("test worker PID must be readable");
        let worker_pid = worker_pid.trim().to_owned();

        super::stop_child(&mut child);

        let worker_exited = (0..40).any(|_| {
            let exited = Command::new("/bin/kill")
                .args(["-0", &worker_pid])
                .status()
                .is_ok_and(|status| !status.success());
            if !exited {
                thread::sleep(super::Duration::from_millis(25));
            }
            exited
        });
        if !worker_exited {
            let _ = Command::new("/bin/kill")
                .args(["-KILL", &worker_pid])
                .status();
        }

        assert!(worker_exited, "forced cleanup must not orphan the worker");
    }
}
