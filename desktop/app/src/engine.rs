//! What the app does, apart from its windows: sessions, listening, recognition and translation.
//! Follows `ios/LiveTrans/AppModel.swift`, the iPhone app's model.

use std::collections::HashSet;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{mpsc, Arc, Mutex, Weak};
use std::time::Instant;

use livetrans_core::download::{download, DownloadError};
use livetrans_core::i18n::{self, tr, trf};
use livetrans_core::models::{self, Needed};
use livetrans_core::recognition::{monotonic_clock, SpeechPipeline};
use livetrans_core::sessions::{self, untranslated_mark, Session, SessionStore, Subtitle};
use livetrans_core::settings::Settings;
use livetrans_core::translation::{
    default_model, http_client, system_prompt, ClaudeService, Event, ModelInfo, OpenAICompatibleService, TranslationService, Translator,
};
use livetrans_core::{audio, llama};
use serde::Serialize;
use serde_json::{json, Value};
use tauri::{AppHandle, Emitter, Manager};
use uuid::Uuid;

use crate::audio_input::{self, Capture, Samples};
use crate::keys::KeyStore;
use crate::servers::{find_executable, LlamaServer};

/// Subtitles kept per session; the oldest go first.
const ROW_LIMIT: usize = 2000;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum RunState {
    Idle,
    Loading,
    Listening,
}

#[derive(Debug, Clone, Serialize, PartialEq)]
pub struct Task {
    pub message: String,
    /// From 0 to 1, when there is any telling.
    pub progress: Option<f64>,
}

pub struct Paths {
    pub config: PathBuf,
    pub settings: PathBuf,
    pub sessions: PathBuf,
    pub logs: PathBuf,
    pub default_models: PathBuf,
}

impl Paths {
    pub fn new() -> Self {
        // Settings roam with the person on Windows; models are large and stay on this computer.
        let config = dirs::config_dir().unwrap_or_else(std::env::temp_dir).join("LiveTrans");
        let local = dirs::data_local_dir().unwrap_or_else(std::env::temp_dir).join("LiveTrans");
        Paths {
            settings: config.join("settings.json"),
            sessions: config.join("sessions"),
            logs: local.join("logs"),
            default_models: local.join("models"),
            config,
        }
    }
}

struct Inner {
    settings: Settings,
    settings_dirty: bool,
    sessions: Vec<Session>,
    current: Uuid,
    listening: Option<Uuid>, // the session new subtitles go to
    live_text: String,
    live_translation: String,
    state: RunState,
    task: Option<Task>,
    notice: Option<String>,
    unsaved: HashSet<Uuid>,
    capture: Option<Capture>,
    recognition: Option<std::thread::JoinHandle<()>>,
    stop_decoding: Arc<AtomicBool>,
    cancel: Arc<AtomicBool>,
    translator: Option<Translator>,
    finishing: Option<tauri::async_runtime::JoinHandle<()>>,
    service_status: String,
}

#[derive(Default)]
struct Servers {
    asr: Option<LlamaServer>,
    translation: Option<LlamaServer>,
}

pub struct Engine {
    app: AppHandle,
    me: Weak<Engine>,
    inner: Mutex<Inner>,
    servers: tokio::sync::Mutex<Servers>,
    pub keys: KeyStore,
    store: SessionStore,
    pub paths: Paths,
    pub locale: String,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct SessionSummary {
    id: Uuid,
    title: Option<String>,
    updated_at: f64,
    count: usize,
}

fn lock_error<T>(error: std::sync::PoisonError<T>) -> T {
    error.into_inner()
}

impl Engine {
    pub fn new(app: AppHandle) -> Arc<Self> {
        let paths = Paths::new();
        let locale = sys_locale::get_locale().unwrap_or_else(|| "en-US".into());
        let settings = Settings::load(&paths.settings, &locale);
        i18n::set_language(&settings.ui_language, &locale);
        let store = SessionStore::new(&paths.sessions);
        // A session is only saved once it has subtitles, so there are no empty ones to tidy up.
        let mut sessions = store.load();
        if sessions.is_empty() {
            sessions.push(Session::new());
        }
        let current = sessions[0].id;
        let _ = std::fs::create_dir_all(&paths.logs);
        Arc::new_cyclic(|me| Engine {
            app,
            me: me.clone(),
            inner: Mutex::new(Inner {
                settings,
                settings_dirty: false,
                sessions,
                current,
                listening: None,
                live_text: String::new(),
                live_translation: String::new(),
                state: RunState::Idle,
                task: None,
                notice: None,
                unsaved: HashSet::new(),
                capture: None,
                recognition: None,
                stop_decoding: Arc::new(AtomicBool::new(false)),
                cancel: Arc::new(AtomicBool::new(false)),
                translator: None,
                finishing: None,
                service_status: String::new(),
            }),
            servers: tokio::sync::Mutex::new(Servers::default()),
            keys: KeyStore::new(),
            store,
            paths,
            locale,
        })
    }

    fn lock(&self) -> std::sync::MutexGuard<'_, Inner> {
        self.inner.lock().unwrap_or_else(lock_error)
    }

    fn arc(&self) -> Arc<Engine> {
        self.me.upgrade().expect("the engine lives as long as the app")
    }

    pub fn settings(&self) -> Settings {
        self.lock().settings.clone()
    }

    pub fn models_dir(&self) -> PathBuf {
        self.settings().models_dir.map(PathBuf::from).unwrap_or_else(|| self.paths.default_models.clone())
    }

    fn mirror(&self) -> bool {
        self.settings().mirror(&self.locale)
    }

    // MARK: - Telling the windows

    fn emit(&self, event: &str, payload: Value) {
        let _ = self.app.emit(event, payload);
    }

    fn status_payload(inner: &Inner, persistent_keys: bool) -> Value {
        json!({
            "state": inner.state,
            "task": inner.task,
            "notice": inner.notice,
            "listening": inner.listening,
            "serviceStatus": inner.service_status,
            "persistentKeys": persistent_keys,
        })
    }

    fn emit_status(&self) {
        let payload = Self::status_payload(&self.lock(), self.keys.is_persistent());
        self.emit("status", payload);
    }

    fn sessions_payload(inner: &Inner) -> Value {
        let list: Vec<SessionSummary> = inner
            .sessions
            .iter()
            .map(|s| SessionSummary {
                id: s.id,
                title: s.title(),
                updated_at: sessions::unix_seconds(s.updated_at),
                count: s.subtitles.len(),
            })
            .collect();
        json!({"sessions": list, "current": inner.current, "listening": inner.listening})
    }

    fn emit_sessions(&self) {
        let payload = Self::sessions_payload(&self.lock());
        self.emit("sessions", payload);
    }

    fn transcript_payload(inner: &Inner) -> Value {
        let subtitles = inner.sessions.iter().find(|s| s.id == inner.current).map(|s| s.subtitles.clone()).unwrap_or_default();
        json!({"sessionId": inner.current, "subtitles": subtitles})
    }

    fn emit_transcript(&self) {
        let payload = Self::transcript_payload(&self.lock());
        self.emit("transcript", payload);
    }

    fn live_payload(inner: &Inner) -> Value {
        let showing = inner.listening == Some(inner.current);
        json!({
            "source": if showing { inner.live_text.as_str() } else { "" },
            "translation": if showing { inner.live_translation.as_str() } else { "" },
        })
    }

    fn emit_live(&self) {
        let payload = Self::live_payload(&self.lock());
        self.emit("live", payload);
    }

    fn emit_settings(&self) {
        let settings = self.settings();
        self.emit("settings", serde_json::to_value(settings).unwrap_or(Value::Null));
    }

    /// Everything a window needs to draw itself when it opens.
    pub fn snapshot(&self) -> Value {
        let inner = self.lock();
        json!({
            "settings": inner.settings,
            "sessions": Self::sessions_payload(&inner),
            "transcript": Self::transcript_payload(&inner),
            "live": Self::live_payload(&inner),
            "status": Self::status_payload(&inner, self.keys.is_persistent()),
            "keys": {
                "claude": !self.keys.entered("claude").is_empty(),
                "openai": !self.keys.entered("openai").is_empty(),
                "claudeFromEnvironment": std::env::var("ANTHROPIC_API_KEY").is_ok_and(|k| !k.is_empty()),
                "openaiFromEnvironment": std::env::var("OPENAI_API_KEY").is_ok_and(|k| !k.is_empty()),
            },
            "paths": {"config": self.paths.config, "models": inner.settings.models_dir.clone().map(PathBuf::from).unwrap_or_else(|| self.paths.default_models.clone()), "logs": self.paths.logs},
            "llamaServer": find_executable(self.app.path().resource_dir().ok().as_deref()),
            "defaultMirror": livetrans_core::settings::default_mirror(&self.locale),
            "version": env!("CARGO_PKG_VERSION"),
        })
    }

    /// A line from a web page in `ui.log`, next to the llama-server logs.
    pub fn log_ui(&self, window: &str, level: &str, message: &str) {
        use std::io::Write;
        let line = format!("{:.3} [{window}] {level}: {message}\n", sessions::unix_seconds(sessions::now()));
        eprint!("{line}");
        let path = self.paths.logs.join("ui.log");
        // Kept small: started afresh once it passes a megabyte.
        if std::fs::metadata(&path).is_ok_and(|m| m.len() > 1_000_000) {
            let _ = std::fs::remove_file(&path);
        }
        if let Ok(mut file) = std::fs::OpenOptions::new().create(true).append(true).open(&path) {
            let _ = file.write_all(line.as_bytes());
        }
    }

    pub fn set_notice(&self, notice: Option<String>) {
        self.lock().notice = notice;
        self.emit_status();
    }

    fn set_task(&self, task: Option<Task>) {
        self.lock().task = task;
        self.emit_status();
    }

    // MARK: - Saving

    fn changed(inner: &mut Inner, id: Uuid) {
        inner.unsaved.insert(id);
    }

    /// Called every second, and before the app ends.
    pub fn save_now(&self) {
        let (sessions, settings) = {
            let mut inner = self.lock();
            let ids: Vec<Uuid> = inner.unsaved.drain().collect();
            let sessions: Vec<Session> = inner.sessions.iter().filter(|s| ids.contains(&s.id)).cloned().collect();
            let settings = std::mem::take(&mut inner.settings_dirty).then(|| inner.settings.clone());
            (sessions, settings)
        };
        for session in sessions {
            if let Err(error) = self.store.save(&session) {
                self.set_notice(Some(trf("无法保存会话：{error}", &[("error", &error.to_string())])));
            }
        }
        if let Some(settings) = settings {
            if let Err(error) = settings.save(&self.paths.settings) {
                eprintln!("cannot save the settings: {error}");
            }
        }
    }

    // MARK: - Sessions

    pub async fn new_session(&self) {
        let was_listening = {
            let inner = self.lock();
            if inner.sessions.iter().find(|s| s.id == inner.current).is_some_and(|s| s.subtitles.is_empty()) {
                return;
            }
            inner.state == RunState::Listening
        };
        self.stop().await;
        {
            let mut inner = self.lock();
            let session = Session::new();
            inner.current = session.id;
            inner.sessions.insert(0, session);
        }
        self.emit_sessions();
        self.emit_transcript();
        self.emit_live();
        // Carries on listening, since this is how to start afresh when the topic changes.
        if was_listening {
            self.arc().start().await;
        }
    }

    /// Stops listening, so that opening an old session to read it doesn't add to it.
    pub async fn open_session(&self, id: Uuid) {
        if self.lock().current == id {
            return;
        }
        self.stop().await;
        {
            let mut inner = self.lock();
            if !inner.sessions.iter().any(|s| s.id == id) {
                return;
            }
            let current = inner.current;
            Self::drop_if_empty(&mut inner, current);
            inner.current = id;
        }
        self.emit_sessions();
        self.emit_transcript();
        self.emit_live();
    }

    fn drop_if_empty(inner: &mut Inner, id: Uuid) {
        if inner.sessions.iter().any(|s| s.id == id && s.subtitles.is_empty()) && inner.listening != Some(id) {
            inner.sessions.retain(|s| s.id != id);
        }
    }

    pub async fn delete_session(&self, id: Uuid) {
        if self.lock().listening == Some(id) {
            self.stop().await;
        }
        {
            let mut inner = self.lock();
            inner.sessions.retain(|s| s.id != id);
            inner.unsaved.remove(&id);
            if inner.sessions.is_empty() {
                inner.sessions.push(Session::new());
            }
            if inner.current == id {
                inner.current = inner.sessions[0].id;
            }
        }
        self.store.delete(id);
        self.emit_sessions();
        self.emit_transcript();
    }

    pub fn rename_session(&self, id: Uuid, title: &str) {
        {
            let mut inner = self.lock();
            let Some(session) = inner.sessions.iter_mut().find(|s| s.id == id) else { return };
            let trimmed = title.trim();
            session.custom_title = (!trimmed.is_empty()).then(|| trimmed.to_string());
            Self::changed(&mut inner, id);
        }
        self.emit_sessions();
    }

    pub fn session_text(&self, id: Uuid) -> String {
        self.lock().sessions.iter().find(|s| s.id == id).map(Session::all_text).unwrap_or_default()
    }

    // MARK: - Listening

    pub async fn toggle_listening(&self) {
        let state = self.lock().state;
        match state {
            RunState::Idle => self.arc().start().await,
            RunState::Listening | RunState::Loading => self.stop().await,
        }
    }

    pub async fn start(self: Arc<Self>) {
        let cancel = {
            let mut inner = self.lock();
            if inner.state != RunState::Idle {
                return;
            }
            inner.state = RunState::Loading;
            inner.notice = None;
            inner.cancel = Arc::new(AtomicBool::new(false));
            inner.cancel.clone()
        };
        self.set_task(Some(Task { message: tr("正在准备…").into(), progress: None }));
        // What was heard before the last Stop goes to the screen first.
        let finishing = self.lock().finishing.take();
        if let Some(finishing) = finishing {
            let _ = finishing.await;
        }
        match self.prepare(&cancel).await {
            Ok(()) => {}
            Err(error) => {
                let mut inner = self.lock();
                if Arc::ptr_eq(&inner.cancel, &cancel) {
                    inner.state = RunState::Idle;
                    inner.task = None;
                    if !cancel.load(Ordering::Relaxed) {
                        inner.notice = Some(error);
                    }
                }
                drop(inner);
                self.emit_status();
            }
        }
    }

    async fn prepare(self: &Arc<Self>, cancel: &Arc<AtomicBool>) -> Result<(), String> {
        let settings = self.settings();
        let models_dir = self.models_dir();
        let mirror = self.mirror();

        // The speech recognition model, downloaded the first time.
        let files = models::asr_files(&models_dir, &settings.asr_size, mirror);
        let name = models::asr_model(&settings.asr_size).name;
        self.ensure_files(&files, &trf("正在下载语音识别模型 {name}", &[("name", name)]), cancel).await?;

        let base = self.ensure_asr_server(&files, &settings.asr_size, cancel).await?;
        let translator = if settings.translate { self.make_translator(cancel).await? } else { None };
        if cancel.load(Ordering::Relaxed) {
            return Err(tr("已取消").into());
        }

        let vad = livetrans_vad::Vad::new().map_err(|e| e.to_string())?;
        let (sender, receiver) = mpsc::channel::<Samples>();
        let microphone = (settings.audio_source != "computer").then(|| settings.mic_device.clone());
        let computer = settings.audio_source != "mic";
        let capture = audio_input::start(microphone, computer, sender)?;

        let stop_decoding = Arc::new(AtomicBool::new(false));
        let language = (!settings.source_language.is_empty()).then(|| settings.source_language.clone());
        let mut inner = self.lock();
        if cancel.load(Ordering::Relaxed) || !Arc::ptr_eq(&inner.cancel, cancel) {
            return Err(tr("已取消").into());
        }
        let session = inner.current;
        let engine = self.clone();
        let both = microphone_and_computer(&settings);
        let flag = stop_decoding.clone();
        let thread = std::thread::Builder::new()
            .name("recognition".into())
            .spawn(move || recognize(engine, vad, receiver, both, flag, base, language, session))
            .map_err(|e| e.to_string())?;
        inner.capture = Some(capture);
        inner.recognition = Some(thread);
        inner.stop_decoding = stop_decoding;
        inner.translator = translator;
        inner.state = RunState::Listening;
        inner.listening = Some(session);
        inner.task = None;
        drop(inner);
        self.emit_status();
        self.emit_sessions();
        Ok(())
    }

    /// Stops listening. What was already heard still appears, when it is ready.
    pub async fn stop(&self) {
        let (capture, recognition, translator) = {
            let mut inner = self.lock();
            match inner.state {
                RunState::Idle => return,
                RunState::Loading => {
                    inner.cancel.store(true, Ordering::Relaxed);
                    inner.state = RunState::Idle;
                    inner.task = None;
                    drop(inner);
                    self.emit_status();
                    return;
                }
                RunState::Listening => {}
            }
            inner.state = RunState::Idle;
            inner.stop_decoding.store(true, Ordering::Relaxed);
            (inner.capture.take(), inner.recognition.take(), inner.translator.clone())
        };
        self.emit_status();
        drop(capture); // ends the stream of audio, which ends recognition
        let engine = self.arc();
        let finishing = tauri::async_runtime::spawn(async move {
            if let Some(thread) = recognition {
                let _ = tauri::async_runtime::spawn_blocking(move || thread.join()).await;
            }
            if let Some(translator) = translator {
                translator.finish().await;
            }
            {
                let mut inner = engine.lock();
                if inner.state == RunState::Idle {
                    inner.translator = None;
                    inner.listening = None;
                    inner.live_text.clear();
                    inner.live_translation.clear();
                }
            }
            engine.emit_live();
            engine.emit_sessions();
            engine.save_now();
        });
        self.lock().finishing = Some(finishing);
    }

    /// Stops and starts again, for a change that needs it, such as another microphone.
    pub async fn restart_if_listening(&self) {
        if self.lock().state == RunState::Listening {
            self.stop().await;
            self.arc().start().await;
        }
    }

    // MARK: - Models and servers

    /// Downloads whatever of `files` is missing, showing progress as `title`.
    async fn ensure_files(&self, files: &[Needed], title: &str, cancel: &AtomicBool) -> Result<(), String> {
        let missing: Vec<&Needed> = files.iter().filter(|f| !f.is_present()).collect();
        if missing.is_empty() {
            return Ok(());
        }
        let total: u64 = missing.iter().filter_map(|f| f.size).sum();
        let mut done: u64 = 0;
        for file in missing {
            let Some(url) = &file.url else {
                return Err(trf("找不到模型文件：{path}", &[("path", &file.path.display().to_string())]));
            };
            let mut last = Instant::now();
            let result = download(&http_client(), url, &file.path, file.size, cancel, |have, size| {
                if last.elapsed().as_millis() < 200 {
                    return;
                }
                last = Instant::now();
                let whole = if total > 0 { total } else { size.unwrap_or(0) };
                let progress = (whole > 0).then(|| (done + have) as f64 / whole as f64);
                let megabytes = format!("{:.0} / {:.0} MB", (done + have) as f64 / 1e6, whole as f64 / 1e6);
                self.set_task(Some(Task { message: format!("{title}… {megabytes}"), progress }));
            })
            .await;
            match result {
                Ok(()) => done += file.size.unwrap_or(0),
                Err(DownloadError::Cancelled) => return Err(tr("已取消").into()),
                Err(error) => return Err(error.to_string()),
            }
        }
        Ok(())
    }

    fn llama_executable(&self) -> Result<PathBuf, String> {
        find_executable(self.app.path().resource_dir().ok().as_deref())
            .ok_or_else(|| tr("找不到 llama-server。请重新安装 LiveTrans，或设置 LIVETRANS_LLAMA_SERVER 指向它。").to_string())
    }

    async fn ensure_asr_server(&self, files: &[Needed; 2], size: &str, cancel: &AtomicBool) -> Result<String, String> {
        let key = files[0].path.display().to_string();
        let mut servers = self.servers.lock().await;
        if let Some(server) = servers.asr.as_mut().filter(|s| s.key == key) {
            if server.is_running() {
                return Ok(server.base.clone());
            }
        }
        servers.asr = None; // another model, which would only take up memory
        let executable = self.llama_executable()?;
        self.set_task(Some(Task {
            message: trf("正在加载语音识别模型 {name}…", &[("name", models::asr_model(size).name)]),
            progress: None,
        }));
        let (model, mmproj) = (files[0].path.clone(), files[1].path.clone());
        let server = LlamaServer::start(
            &executable,
            |port| llama::asr_server_args(&model, &mmproj, port),
            key,
            self.paths.logs.join("llama-server-asr.log"),
            cancel,
        )
        .await?;
        let base = server.base.clone();
        servers.asr = Some(server);
        Ok(base)
    }

    async fn ensure_translation_server(&self, cancel: &AtomicBool) -> Result<String, String> {
        let settings = self.settings();
        let needed = models::translation_file(&self.models_dir(), &settings, self.mirror()).map_err(|e| tr(e).to_string())?;
        let title = match models::translation_preset(&settings.local_model) {
            Some(preset) => trf("正在下载翻译模型 {name}", &[("name", preset.name)]),
            None => tr("正在下载翻译模型").to_string(),
        };
        self.ensure_files(std::slice::from_ref(&needed), &title, cancel).await?;
        let key = needed.path.display().to_string();
        let mut servers = self.servers.lock().await;
        if let Some(server) = servers.translation.as_mut().filter(|s| s.key == key) {
            if server.is_running() {
                return Ok(server.base.clone());
            }
        }
        servers.translation = None;
        let executable = self.llama_executable()?;
        let previous = self.lock().task.clone();
        self.set_task(Some(Task { message: tr("正在加载翻译模型…").into(), progress: None }));
        let model = needed.path.clone();
        let started = LlamaServer::start(
            &executable,
            |port| llama::translation_server_args(&model, port),
            key,
            self.paths.logs.join("llama-server-translation.log"),
            cancel,
        )
        .await;
        // While listening, the status line goes back to what it was.
        if self.lock().state == RunState::Listening {
            self.set_task(previous);
        }
        let server = started?;
        let base = server.base.clone();
        servers.translation = Some(server);
        Ok(base)
    }

    /// Stops a local translation model that is no longer chosen, to free its memory.
    async fn release_unused_servers(&self) {
        let settings = self.settings();
        let mut servers = self.servers.lock().await;
        if settings.provider != "local" || !settings.translate {
            servers.translation = None;
        }
    }

    pub async fn shutdown(&self) {
        self.stop().await;
        let finishing = self.lock().finishing.take();
        if let Some(finishing) = finishing {
            let _ = tokio::time::timeout(std::time::Duration::from_secs(5), finishing).await;
        }
        self.save_now();
        let mut servers = self.servers.lock().await;
        servers.asr = None;
        servers.translation = None;
    }

    // MARK: - Translation

    /// The service the settings choose. For a local model this may download and start it.
    async fn service(&self, cancel: &AtomicBool, for_listing: bool) -> Result<Arc<dyn TranslationService>, String> {
        let settings = self.settings();
        match settings.provider.as_str() {
            "openai" => {
                // Listing models must not need a model to be chosen first.
                let model = if for_listing && settings.openai_model.is_empty() { "any" } else { &settings.openai_model };
                let service =
                    OpenAICompatibleService::new(&self.keys.get("openai"), model, &settings.openai_base_url, &settings.openai_thinking)
                        .map_err(|e| e.describe())?;
                Ok(Arc::new(service))
            }
            "local" => {
                let base = self.ensure_translation_server(cancel).await?;
                Ok(Arc::new(OpenAICompatibleService::local(&format!("{base}/v1"))))
            }
            _ => {
                let key = self.keys.get("claude");
                let mut model = settings.claude_model.clone();
                // Claude can suggest a model once there is a key. If not, the first subtitle says so.
                if model.is_empty() && !key.is_empty() && !for_listing {
                    if let Ok(models) = ClaudeService::new(&key, "", &settings.claude_thinking).list_models().await {
                        if let Some(choice) = default_model(&models) {
                            model = choice.clone();
                            self.models_arrived(models);
                        }
                    }
                }
                Ok(Arc::new(ClaudeService::new(&key, &model, &settings.claude_thinking)))
            }
        }
    }

    async fn make_translator(&self, cancel: &AtomicBool) -> Result<Option<Translator>, String> {
        if !self.settings().translate {
            return Ok(None);
        }
        let service = self.service(cancel, false).await?;
        let (target, history) = {
            let inner = self.lock();
            let session = inner.listening.unwrap_or(inner.current);
            let history = inner.sessions.iter().find(|s| s.id == session).map(Session::context_history).unwrap_or_default();
            (inner.settings.target_language.clone(), history)
        };
        let me = self.me.clone();
        Ok(Some(Translator::new(service, &target, history, move |event| {
            if let Some(engine) = me.upgrade() {
                engine.handle(event);
            }
        })))
    }

    /// Translation on or off, also in the middle of listening. Sentences already sent are still translated.
    pub async fn set_translate(&self, on: bool) {
        {
            let mut inner = self.lock();
            if inner.settings.translate == on {
                return;
            }
            inner.settings.translate = on;
            inner.settings_dirty = true;
        }
        self.emit_settings();
        self.replace_translator().await;
    }

    /// After a change to how translation works: a new translator from the next sentence on.
    pub async fn replace_translator(&self) {
        let (listening, old) = {
            let mut inner = self.lock();
            let listening = inner.state == RunState::Listening;
            let old = if listening { inner.translator.take() } else { None };
            if listening {
                inner.live_translation.clear();
            }
            (listening, old)
        };
        if let Some(old) = old {
            tauri::async_runtime::spawn(async move { old.finish().await });
        }
        self.release_unused_servers().await;
        if !listening {
            return;
        }
        let cancel = self.lock().cancel.clone();
        match self.make_translator(&cancel).await {
            Ok(translator) => {
                let mut inner = self.lock();
                if inner.state == RunState::Listening {
                    inner.translator = translator;
                }
            }
            Err(error) => self.set_notice(Some(trf("无法开始翻译：{error}", &[("error", &error)]))),
        }
        self.emit_live();
    }

    fn handle(&self, event: Event) {
        let rows_changed = !matches!(event, Event::Partial(_) | Event::Problem(_));
        let mut notice = None;
        {
            let mut inner = self.lock();
            match event {
                Event::Partial(text) => {
                    if !inner.live_text.is_empty() {
                        inner.live_translation = text;
                    }
                }
                Event::Final { ids, translation } => Self::finish_rows(&mut inner, &ids, &translation),
                Event::Failed { ids, error } => {
                    Self::finish_rows(&mut inner, &ids, untranslated_mark());
                    notice = Some(error.describe());
                }
                Event::Problem(error) => notice = Some(error.describe()),
            }
        }
        if let Some(notice) = notice {
            self.set_notice(Some(notice));
        }
        if rows_changed {
            self.emit_transcript();
        }
        self.emit_live();
    }

    /// Merged sentences share one translation, shown under the last of them. The session may no
    /// longer be the one on screen by the time a translation arrives.
    fn finish_rows(inner: &mut Inner, ids: &[Uuid], translation: &str) {
        let Some(last) = ids.last() else { return };
        let Some(session) = inner.sessions.iter_mut().find(|s| s.subtitles.iter().any(|row| row.id == *last)) else { return };
        for row in session.subtitles.iter_mut().filter(|row| ids.contains(&row.id)) {
            row.translation = if row.id == *last { translation.to_string() } else { String::new() };
            row.translating = false;
        }
        let id = session.id;
        Self::changed(inner, id);
    }

    /// Recognized text arrives here from the recognition thread.
    fn show(&self, session: Uuid, finished: Vec<String>, live: &str) {
        let any_finished = !finished.is_empty();
        {
            let mut inner = self.lock();
            let translator = inner.translator.clone();
            for text in finished {
                // Keep showing the latest partial translation until the final one arrives.
                let translation = std::mem::take(&mut inner.live_translation);
                let subtitle = Subtitle::new(text.clone(), translation, translator.is_some());
                let id = subtitle.id;
                if let Some(target) = inner.sessions.iter_mut().find(|s| s.id == session) {
                    target.subtitles.push(subtitle);
                    if target.subtitles.len() > ROW_LIMIT {
                        target.subtitles.remove(0);
                    }
                    target.updated_at = sessions::now();
                    Self::changed(&mut inner, session);
                }
                if let Some(translator) = &translator {
                    translator.submit(id, &text);
                }
            }
            inner.live_text = live.to_string();
            if live.is_empty() {
                inner.live_translation.clear();
            }
            if inner.settings.live_translate {
                if let Some(translator) = &translator {
                    translator.update_partial(live);
                }
            }
        }
        if any_finished {
            self.emit_transcript();
            self.emit_sessions();
        }
        self.emit_live();
    }

    /// Called from the recognition thread, which `stop` waits for, so it must not wait for `stop`.
    fn recognition_failed(&self, error: String) {
        self.set_notice(Some(trf("识别出错：{error}", &[("error", &error)])));
        let engine = self.arc();
        tauri::async_runtime::spawn(async move { engine.stop().await });
    }

    // MARK: - Settings

    /// Applies a change from a settings page: `patch` holds the fields that changed.
    pub async fn update_settings(&self, patch: Value) -> Result<(), String> {
        let (before, after) = {
            let mut inner = self.lock();
            let before = inner.settings.clone();
            let mut value = serde_json::to_value(&before).map_err(|e| e.to_string())?;
            merge_json(&mut value, patch);
            let mut after: Settings = serde_json::from_value(value).map_err(|e| e.to_string())?;
            after.sanitize();
            inner.settings = after.clone();
            inner.settings_dirty = true;
            (before, after)
        };
        if before.ui_language != after.ui_language {
            i18n::set_language(&after.ui_language, &self.locale);
            self.emit("language", Value::Null);
        }
        self.emit_settings();
        if before.overlay.visible != after.overlay.visible {
            crate::show_overlay(&self.app, after.overlay.visible);
        }
        self.save_now();

        let restart = before.audio_source != after.audio_source
            || before.mic_device != after.mic_device
            || before.asr_size != after.asr_size
            || before.source_language != after.source_language
            || before.models_dir != after.models_dir;
        let translation_changed = before.translate != after.translate
            || before.provider != after.provider
            || before.target_language != after.target_language
            || before.claude_model != after.claude_model
            || before.claude_thinking != after.claude_thinking
            || before.openai_model != after.openai_model
            || before.openai_base_url != after.openai_base_url
            || before.openai_thinking != after.openai_thinking
            || before.local_model != after.local_model
            || before.local_custom != after.local_custom;
        if restart {
            self.restart_if_listening().await;
        } else if translation_changed {
            self.replace_translator().await;
        }
        Ok(())
    }

    pub fn set_overlay_frame(&self, frame: [f64; 4]) {
        let mut inner = self.lock();
        if inner.settings.overlay.frame != Some(frame) {
            inner.settings.overlay.frame = Some(frame);
            inner.settings_dirty = true;
        }
    }

    pub async fn set_api_key(&self, name: &str, key: &str) -> Result<(), String> {
        if !crate::keys::NAMES.contains(&name) {
            return Err(format!("unknown key {name}"));
        }
        if self.keys.entered(name) == key.trim() {
            return Ok(());
        }
        self.keys.set(name, key)?;
        let provider = self.settings().provider;
        if (provider == "claude" && name == "claude") || (provider == "openai" && name == "openai") {
            self.replace_translator().await;
        }
        Ok(())
    }

    fn set_service_status(&self, status: String) {
        self.lock().service_status = status;
        self.emit_status();
    }

    fn models_arrived(&self, models: Vec<ModelInfo>) {
        {
            let mut inner = self.lock();
            // A model that no longer exists must not stop translation working.
            if !models.is_empty() && !models.iter().any(|m| m.id == inner.settings.claude_model) {
                if let Some(choice) = default_model(&models) {
                    inner.settings.claude_model = choice;
                }
            }
            inner.settings.claude_models = models;
            inner.settings_dirty = true;
        }
        self.emit_settings();
    }

    /// Asks the service which models it has. Returns them for the settings page.
    pub async fn list_models(&self) -> Result<Vec<ModelInfo>, String> {
        let settings = self.settings();
        if settings.provider == "local" {
            return Ok(Vec::new());
        }
        self.set_service_status(tr("正在获取模型…").into());
        let never = AtomicBool::new(false);
        let result = match self.service(&never, true).await {
            Ok(service) => service.list_models().await.map_err(|e| e.describe()),
            Err(error) => Err(error),
        };
        match result {
            Ok(models) => {
                if settings.provider == "claude" {
                    let before = settings.claude_model.clone();
                    self.models_arrived(models.clone());
                    if self.settings().claude_model != before {
                        self.replace_translator().await;
                    }
                }
                let mut status = trf("找到 {count} 个模型", &[("count", &models.len().to_string())]);
                if !settings.translate {
                    status += tr("（“翻译字幕”还没打开，打开后才会翻译）");
                }
                self.set_service_status(status);
                Ok(models)
            }
            Err(error) => {
                self.set_service_status(trf("获取模型失败：{error}", &[("error", &error)]));
                Err(error)
            }
        }
    }

    /// Tries the chosen service with one short translation and says how that went.
    pub async fn test_service(&self) {
        self.set_service_status(tr("正在测试…").into());
        let cancel = AtomicBool::new(false);
        let started = Instant::now();
        let target = self.settings().target_language;
        let result = match self.service(&cancel, false).await {
            Ok(service) => service
                .translate(&system_prompt(&target), "Good morning.", &[], true)
                .await
                .map(|reply| (reply, service.dropped_reasoning()))
                .map_err(|e| e.describe()),
            Err(error) => Err(error),
        };
        let status = match result {
            Ok((reply, dropped)) => {
                let mut status = trf(
                    "可以使用，用时 {seconds} 秒：{reply}",
                    &[("seconds", &format!("{:.1}", started.elapsed().as_secs_f64())), ("reply", &reply)],
                );
                if dropped {
                    status += tr("（这个模型不接受所选的思考强度，已改用服务默认）");
                }
                status
            }
            Err(error) => trf("不可用：{error}", &[("error", &error)]),
        };
        self.set_service_status(status);
    }

    /// Downloads the chosen local translation model ahead of time, from the settings page.
    pub async fn prepare_local_model(&self) -> Result<(), String> {
        let cancel = self.lock().cancel.clone();
        let result = self.ensure_translation_server(&cancel).await.map(|_| ());
        if self.lock().state != RunState::Listening {
            self.set_task(None);
        }
        match &result {
            Ok(()) => self.set_service_status(tr("本地翻译模型已就绪").into()),
            Err(error) => self.set_service_status(error.clone()),
        }
        result
    }

    /// Which of the downloadable models are already on this computer.
    pub fn model_status(&self) -> Value {
        let dir = self.models_dir();
        let asr: Vec<Value> = models::ASR_MODELS
            .iter()
            .map(|m| {
                let [model, mmproj] = models::asr_files(&dir, m.id, false);
                json!({"id": m.id, "name": m.name, "bytes": m.model.size + m.mmproj.size, "memoryGb": m.memory_gb, "present": model.is_present() && mmproj.is_present()})
            })
            .collect();
        let presets: Vec<Value> = models::TRANSLATION_PRESETS
            .iter()
            .map(|p| json!({"id": p.id, "name": p.name, "bytes": p.file.size, "memoryGb": p.memory_gb, "present": models::local_path(&dir, &p.file).is_file()}))
            .collect();
        json!({"asr": asr, "translation": presets})
    }
}

fn microphone_and_computer(settings: &Settings) -> bool {
    settings.audio_source == "both"
}

fn merge_json(target: &mut Value, patch: Value) {
    match (target, patch) {
        (Value::Object(target), Value::Object(patch)) => {
            for (key, value) in patch {
                match target.get_mut(&key) {
                    Some(slot) if slot.is_object() && value.is_object() => merge_json(slot, value),
                    _ => {
                        target.insert(key, value);
                    }
                }
            }
        }
        (target, patch) => *target = patch,
    }
}

/// The recognition thread: audio in, sentences out, until the audio ends.
#[allow(clippy::too_many_arguments)]
fn recognize(
    engine: Arc<Engine>,
    mut vad: livetrans_vad::Vad,
    receiver: mpsc::Receiver<Samples>,
    both: bool,
    stop_decoding: Arc<AtomicBool>,
    base: String,
    language: Option<String>,
    session: Uuid,
) {
    let client = http_client();
    let mut transcribe = |samples: &[f32]| tauri::async_runtime::block_on(llama::transcribe(&client, &base, samples, language.as_deref()));
    let mut pipeline = SpeechPipeline::new(1.0, monotonic_clock());
    let mut splitter = audio::BlockSplitter::default();
    let mut mixer = audio::BlockMixer::default();
    let mut shown_live = String::new();
    let mut run = || -> Result<(), String> {
        for (source, samples) in receiver.iter() {
            let blocks = if both { mixer.add(&samples, source) } else { splitter.add(&samples) };
            for block in blocks {
                let probability = vad.probability(&block).map_err(|e| e.to_string())?;
                // After Stop, the audio still queued is recognized in one go rather than step by step.
                let decoding = !stop_decoding.load(Ordering::Relaxed);
                let update = pipeline.push(&block, probability, decoding, &mut transcribe).map_err(|e| e.to_string())?;
                if !update.finished.is_empty() || update.live != shown_live {
                    shown_live = update.live.clone();
                    engine.show(session, update.finished, &update.live);
                }
            }
        }
        let finished = pipeline.close(&mut transcribe).map_err(|e| e.to_string())?;
        engine.show(session, finished, "");
        Ok(())
    };
    if let Err(error) = run() {
        engine.recognition_failed(error);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn patches_merge_into_nested_settings() {
        let mut settings = serde_json::to_value(Settings::default()).unwrap();
        merge_json(&mut settings, json!({"overlay": {"opacity": 0.3}, "provider": "local"}));
        let settings: Settings = serde_json::from_value(settings).unwrap();
        assert_eq!(settings.overlay.opacity, 0.3);
        assert_eq!(settings.overlay.font_size, 28);
        assert_eq!(settings.provider, "local");
    }
}
