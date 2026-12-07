//! llama-server processes: one for speech recognition, and one for a local translation model.
//!
//! llama.cpp runs as a separate program, as in the Python app: its Vulkan build works on most
//! graphics cards, can be updated on its own, and a crash in it cannot take the app down. On
//! Windows each server is put in a job object that ends it when the app ends, even after a crash.

use std::net::TcpListener;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant};

use livetrans_core::i18n::{tr, trf};
use livetrans_core::llama;

pub struct LlamaServer {
    child: Child,
    pub base: String,
    /// What it runs, to tell whether a new one is needed.
    pub key: String,
    pub log: PathBuf,
}

impl Drop for LlamaServer {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

/// llama-server: from the environment, next to the app, or on the PATH.
pub fn find_executable(resource_dir: Option<&Path>) -> Option<PathBuf> {
    if let Some(path) = std::env::var_os("LIVETRANS_LLAMA_SERVER").map(PathBuf::from).filter(|p| p.is_file()) {
        return Some(path);
    }
    let name = llama::server_executable_name();
    let mut places: Vec<PathBuf> = Vec::new();
    if let Some(resources) = resource_dir {
        places.push(resources.join("llama"));
    }
    if let Some(folder) = std::env::current_exe().ok().and_then(|exe| exe.parent().map(Path::to_path_buf)) {
        places.push(folder.join("llama"));
    }
    places.extend(std::env::var_os("PATH").map(|paths| std::env::split_paths(&paths).collect::<Vec<_>>()).unwrap_or_default());
    places.into_iter().map(|folder| folder.join(name)).find(|path| path.is_file())
}

fn free_port() -> std::io::Result<u16> {
    Ok(TcpListener::bind("127.0.0.1:0")?.local_addr()?.port())
}

impl LlamaServer {
    /// Starts a server and waits until its model is loaded, or `cancel` is set.
    pub async fn start(
        executable: &Path,
        args_for_port: impl Fn(u16) -> Vec<String>,
        key: String,
        log: PathBuf,
        cancel: &AtomicBool,
    ) -> Result<Self, String> {
        let port = free_port().map_err(|e| e.to_string())?;
        let log_file = std::fs::File::create(&log).map_err(|e| e.to_string())?;
        let mut command = Command::new(executable);
        command.args(args_for_port(port)).stdin(Stdio::null()).stdout(log_file.try_clone().map_err(|e| e.to_string())?).stderr(log_file);
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            const CREATE_NO_WINDOW: u32 = 0x0800_0000; // no console window from a windowed app
            command.creation_flags(CREATE_NO_WINDOW);
        }
        let child = command
            .spawn()
            .map_err(|e| trf("llama-server 启动失败，请查看日志：{log}", &[("log", &format!("{} ({e})", log.display()))]))?;
        #[cfg(windows)]
        job::end_with_this_process(&child);
        let mut server = LlamaServer { child, base: format!("http://127.0.0.1:{port}"), key, log };
        server.wait_until_ready(cancel).await?;
        Ok(server)
    }

    async fn wait_until_ready(&mut self, cancel: &AtomicBool) -> Result<(), String> {
        let client = livetrans_core::translation::http_client();
        let deadline = Instant::now() + llama::SERVER_START_TIMEOUT;
        while Instant::now() < deadline {
            if cancel.load(Ordering::Relaxed) {
                return Err(tr("已取消").to_string());
            }
            if let Ok(Some(_)) = self.child.try_wait() {
                return Err(trf("llama-server 启动失败，请查看日志：{log}", &[("log", &self.log.display().to_string())]));
            }
            if llama::is_ready(&client, &self.base).await {
                return Ok(());
            }
            tokio::time::sleep(Duration::from_millis(500)).await;
        }
        Err(trf("llama-server 启动超时，请查看日志：{log}", &[("log", &self.log.display().to_string())]))
    }

    pub fn is_running(&mut self) -> bool {
        matches!(self.child.try_wait(), Ok(None))
    }
}

#[cfg(windows)]
mod job {
    //! A job object that kills its processes when the last handle to it closes, which Windows
    //! does when this process ends, however it ends.

    use std::os::windows::io::AsRawHandle;
    use std::sync::OnceLock;

    use windows_sys::Win32::Foundation::HANDLE;
    use windows_sys::Win32::System::JobObjects::{
        AssignProcessToJobObject, CreateJobObjectW, JobObjectExtendedLimitInformation, SetInformationJobObject,
        JOBOBJECT_EXTENDED_LIMIT_INFORMATION, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
    };

    struct Job(HANDLE);
    unsafe impl Send for Job {}
    unsafe impl Sync for Job {}

    fn job() -> Option<&'static Job> {
        static JOB: OnceLock<Option<Job>> = OnceLock::new();
        JOB.get_or_init(|| unsafe {
            let handle = CreateJobObjectW(std::ptr::null(), std::ptr::null());
            if handle.is_null() {
                return None;
            }
            let mut info: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = std::mem::zeroed();
            info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
            let ok = SetInformationJobObject(
                handle,
                JobObjectExtendedLimitInformation,
                &info as *const _ as *const core::ffi::c_void,
                std::mem::size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
            );
            if ok == 0 {
                return None;
            }
            Some(Job(handle)) // deliberately never closed: it closes when this process ends
        })
        .as_ref()
    }

    pub fn end_with_this_process(child: &std::process::Child) {
        if let Some(job) = job() {
            unsafe {
                AssignProcessToJobObject(job.0, child.as_raw_handle() as HANDLE);
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn free_ports_are_found() {
        assert!(free_port().unwrap() > 0);
    }

    #[tokio::test]
    async fn a_server_that_exits_is_reported_with_its_log() {
        // Any program that exits at once stands in for a llama-server that fails to start.
        let program = if cfg!(windows) { "cmd" } else { "false" };
        let Some(executable) = std::env::var_os("PATH").and_then(|paths| {
            std::env::split_paths(&paths).map(|p| p.join(if cfg!(windows) { "cmd.exe" } else { program })).find(|p| p.is_file())
        }) else {
            return;
        };
        let log = std::env::temp_dir().join(format!("livetrans-test-{}.log", uuid::Uuid::new_v4()));
        let never = AtomicBool::new(false);
        let args = |_port: u16| if cfg!(windows) { vec!["/c".to_string(), "exit 1".to_string()] } else { Vec::new() };
        let result = LlamaServer::start(&executable, args, "test".into(), log.clone(), &never).await;
        let error = result.err().expect("a failure");
        assert!(error.contains(&log.display().to_string()), "{error}");
        let _ = std::fs::remove_file(log);
    }
}
