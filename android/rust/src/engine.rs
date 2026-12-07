//! What the app does, apart from its screens: sessions, listening, recognition and translation.
//! A port of `desktop/app/src/engine.rs` (which follows `ios/LiveTrans/AppModel.swift`) with three
//! differences: the events go to Kotlin through [`Host`] instead of Tauri; Qwen3-ASR runs in this
//! process through libltasr instead of in llama-server; and audio is pushed in from Kotlin, which
//! owns the microphone and MediaProjection.

use std::collections::{HashMap, HashSet};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{mpsc, Arc, Mutex, Weak};
use std::time::Instant;

use livetrans_core::audio::{self, Resampler};
use livetrans_core::download::{download, DownloadError};
use livetrans_core::i18n::{self, tr, trf};
use livetrans_core::models::{self, Needed};
use livetrans_core::recognition::{monotonic_clock, SpeechPipeline};
use livetrans_core::sessions::{self, untranslated_mark, Session, SessionStore, Subtitle};
use livetrans_core::settings::Settings;
use livetrans_core::translation::{
    default_model, http_client, system_prompt, ClaudeService, Event, ModelInfo, OpenAICompatibleService, TranslationService, Translator,
};
use serde::Serialize;
use serde_json::{json, Value};
use tokio::runtime::Handle;
use tokio::sync::oneshot;
use uuid::Uuid;

use crate::asr::{self, Asr};
use crate::compute::{self, Inventory, Saved};
use crate::device_translation::DeviceTranslation;
use crate::log;

/// Subtitles kept per session; the oldest go first.
const ROW_LIMIT: usize = 2000;
/// The phone's default: the 1.7B model is slow on most phones' processors.
pub const DEFAULT_ASR_SIZE: &str = "0.6b";

/// Where the engine sends what the screens need, and the requests only Kotlin can answer.
pub trait Host: Send + Sync + 'static {
    /// `event` is one of status, sessions, transcript, live, settings, language, audio, models.
    fn emit(&self, event: &str, payload: &Value);
    /// Translate on the device (ML Kit). Kotlin answers with [`Engine::translation_done`].
    fn translate(&self, id: u64, text: &str, source: &str, target: &str);
}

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
    pub settings: PathBuf,
    pub sessions: PathBuf,
    pub default_models: PathBuf,
    /// Where recognition runs (NPU, GPU or processor) and what failed: see compute.rs.
    pub compute: PathBuf,
}

impl Paths {
    /// `files` is the app's private folder (Context.getFilesDir).
    pub fn new(files: &Path) -> Self {
        Paths {
            settings: files.join("settings.json"),
            sessions: files.join("sessions"),
            default_models: files.join("models"),
            compute: files.join("compute.json"),
        }
    }
}

/// How the engine runs Qwen3-ASR.
#[derive(Debug, Clone)]
pub struct AsrConfig {
    /// "libltasr.so" on Android; a path in tests.
    pub library: String,
    /// Processor threads, also for what an NPU or GPU leaves to the processor.
    pub threads: i32,
}

impl Default for AsrConfig {
    fn default() -> Self {
        // The big cores; more threads than that only wait for the slowest.
        let cores = std::thread::available_parallelism().map(|n| n.get()).unwrap_or(4);
        AsrConfig { library: "libltasr.so".into(), threads: cores.clamp(1, 4) as i32 }
    }
}

type Samples = (usize, Vec<f32>);

struct Inner {
    settings: Settings,
    settings_dirty: bool,
    sessions: Vec<Session>,
    current: Uuid,
    listening: Option<Uuid>,
    live_text: String,
    live_translation: String,
    state: RunState,
    task: Option<Task>,
    notice: Option<String>,
    unsaved: HashSet<Uuid>,
    audio: Option<mpsc::Sender<Samples>>,
    resamplers: [Option<(u32, Resampler)>; 2],
    recognition: Option<std::thread::JoinHandle<()>>,
    stop_decoding: Arc<AtomicBool>,
    cancel: Arc<AtomicBool>,
    translator: Option<Translator>,
    finishing: Option<tokio::task::JoinHandle<()>>,
    service_status: String,
    /// The choice in Settings and what failed (compute.json).
    compute: Saved,
    /// What libltasr can run on; None until it has been asked.
    inventory: Option<Inventory>,
    /// The device the loaded model runs on: kind, name, description, and what failed first.
    device: Option<Value>,
    /// The NPU or GPU the model was on when the app last stopped, for a crash Kotlin reports.
    last_device: Option<String>,
}

struct LoadedAsr {
    key: String,
    asr: Arc<Asr>,
}

pub struct Engine {
    host: Arc<dyn Host>,
    me: Weak<Engine>,
    inner: Mutex<Inner>,
    asr: tokio::sync::Mutex<Option<LoadedAsr>>,
    asr_config: AsrConfig,
    keys: Mutex<HashMap<String, String>>,
    translations: Mutex<HashMap<u64, oneshot::Sender<Result<String, String>>>>,
    next_translation: AtomicU64,
    /// The language Qwen3-ASR last said it heard, for translating on the device.
    heard_language: Mutex<String>,
    store: SessionStore,
    pub paths: Paths,
    pub locale: String,
    runtime: Handle,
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
    pub fn new(files: &Path, locale: &str, host: Arc<dyn Host>, asr_config: AsrConfig, runtime: Handle) -> Arc<Self> {
        let paths = Paths::new(files);
        let first_run = !paths.settings.exists();
        let mut settings = Settings::load(&paths.settings, locale);
        if first_run {
            settings.asr_size = DEFAULT_ASR_SIZE.into();
        }
        i18n::set_language(&settings.ui_language, locale);
        let store = SessionStore::new(&paths.sessions);
        let mut sessions = store.load();
        if sessions.is_empty() {
            sessions.push(Session::new());
        }
        let current = sessions[0].id;
        let mut compute = Saved::load(&paths.compute);
        let last_device = compute.in_use.take();
        compute.save(&paths.compute);
        Arc::new_cyclic(|me| Engine {
            host,
            me: me.clone(),
            inner: Mutex::new(Inner {
                settings,
                settings_dirty: first_run,
                sessions,
                current,
                listening: None,
                live_text: String::new(),
                live_translation: String::new(),
                state: RunState::Idle,
                task: None,
                notice: None,
                unsaved: HashSet::new(),
                audio: None,
                resamplers: [None, None],
                recognition: None,
                stop_decoding: Arc::new(AtomicBool::new(false)),
                cancel: Arc::new(AtomicBool::new(false)),
                translator: None,
                finishing: None,
                service_status: String::new(),
                compute,
                inventory: None,
                device: None,
                last_device,
            }),
            asr: tokio::sync::Mutex::new(None),
            asr_config,
            keys: Mutex::new(HashMap::new()),
            translations: Mutex::new(HashMap::new()),
            next_translation: AtomicU64::new(1),
            heard_language: Mutex::new(String::new()),
            store,
            paths,
            locale: locale.to_string(),
            runtime,
        })
    }

    fn lock(&self) -> std::sync::MutexGuard<'_, Inner> {
        self.inner.lock().unwrap_or_else(lock_error)
    }

    fn arc(&self) -> Arc<Engine> {
        self.me.upgrade().expect("the engine lives as long as the app")
    }

    pub fn runtime(&self) -> &Handle {
        &self.runtime
    }

    pub fn settings(&self) -> Settings {
        self.lock().settings.clone()
    }

    pub fn state(&self) -> RunState {
        self.lock().state
    }

    pub fn models_dir(&self) -> PathBuf {
        self.settings().models_dir.map(PathBuf::from).unwrap_or_else(|| self.paths.default_models.clone())
    }

    fn mirror(&self) -> bool {
        self.settings().mirror(&self.locale)
    }

    // MARK: - Telling Kotlin

    fn emit(&self, event: &str, payload: Value) {
        self.host.emit(event, &payload);
    }

    fn status_payload(inner: &Inner) -> Value {
        json!({
            "state": inner.state,
            "task": inner.task,
            "notice": inner.notice,
            "listening": inner.listening,
            "serviceStatus": inner.service_status,
            "device": inner.device,
        })
    }

    fn emit_status(&self) {
        let payload = Self::status_payload(&self.lock());
        self.emit("status", payload);
    }

    fn sessions_payload(inner: &Inner) -> Value {
        let list: Vec<SessionSummary> = inner
            .sessions
            .iter()
            .map(|s| SessionSummary { id: s.id, title: s.title(), updated_at: sessions::unix_seconds(s.updated_at), count: s.subtitles.len() })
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
            // The floating subtitles follow what is being heard, whichever session is on screen.
            "heardSource": inner.live_text,
            "heardTranslation": inner.live_translation,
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

    /// Everything a screen needs to draw itself when it opens.
    pub fn snapshot(&self) -> Value {
        let keys = self.keys.lock().unwrap_or_else(lock_error).clone();
        let inner = self.lock();
        json!({
            "settings": inner.settings,
            "sessions": Self::sessions_payload(&inner),
            "transcript": Self::transcript_payload(&inner),
            "live": Self::live_payload(&inner),
            "status": Self::status_payload(&inner),
            "keys": {
                "claude": keys.get("claude").is_some_and(|k| !k.is_empty()),
                "openai": keys.get("openai").is_some_and(|k| !k.is_empty()),
            },
            "defaultMirror": livetrans_core::settings::default_mirror(&self.locale),
            "english": i18n::is_english(),
            "version": env!("CARGO_PKG_VERSION"),
            "compute": Self::compute_payload(&inner),
        })
    }

    /// The latest subtitles of the session being heard, for the floating subtitles.
    pub fn recent_rows(&self, count: usize) -> Value {
        let inner = self.lock();
        let id = inner.listening.unwrap_or(inner.current);
        let rows: Vec<Subtitle> = inner
            .sessions
            .iter()
            .find(|s| s.id == id)
            .map(|s| s.subtitles.iter().rev().take(count).rev().cloned().collect())
            .unwrap_or_default();
        json!({"rows": rows})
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

    /// Called every second while listening, and when the app goes to the background.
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
                log::error(&format!("cannot save the settings: {error}"));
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
            let current = inner.current;
            Self::drop_if_empty(&mut inner, current);
            let session = Session::new();
            inner.current = session.id;
            inner.sessions.insert(0, session);
        }
        self.emit_sessions();
        self.emit_transcript();
        self.emit_live();
        // Carries on listening, since this is how to start afresh when the topic changes.
        if was_listening {
            self.arc().start(None).await;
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
        self.save_now();
    }

    pub fn session_text(&self, id: Uuid) -> String {
        self.lock().sessions.iter().find(|s| s.id == id).map(Session::all_text).unwrap_or_default()
    }

    // MARK: - Listening

    pub async fn toggle_listening(&self) {
        let state = self.lock().state;
        match state {
            RunState::Idle => self.arc().start(None).await,
            RunState::Listening | RunState::Loading => self.stop().await,
        }
    }

    /// Starts listening. With `file`, a 16 kHz WAV file is played into the recognizer at the pace
    /// of speech instead of the microphone: the rest of the way is the same.
    pub async fn start(self: Arc<Self>, file: Option<PathBuf>) {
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
        if let Err(error) = self.prepare(&cancel, file).await {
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

    async fn prepare(self: &Arc<Self>, cancel: &Arc<AtomicBool>, file: Option<PathBuf>) -> Result<(), String> {
        let settings = self.settings();
        let models_dir = self.models_dir();
        let mirror = self.mirror();

        // The speech recognition model, downloaded the first time.
        let files = models::asr_files(&models_dir, &settings.asr_size, mirror);
        let name = models::asr_model(&settings.asr_size).name;
        self.ensure_files(&files, &trf("正在下载语音识别模型 {name}", &[("name", name)]), cancel).await?;
        let asr = self.ensure_asr(&files, &settings.asr_size).await?;
        let translator = if settings.translate { self.make_translator(cancel).await? } else { None };
        if cancel.load(Ordering::Relaxed) {
            return Err(tr("已取消").into());
        }

        let vad = livetrans_vad::Vad::new().map_err(|e| e.to_string())?;
        let (sender, receiver) = mpsc::channel::<Samples>();
        let microphone = settings.audio_source != "computer";
        let playback = settings.audio_source != "mic";
        let both = microphone && playback && file.is_none();
        let stop_decoding = Arc::new(AtomicBool::new(false));
        let language = (!settings.source_language.is_empty()).then(|| settings.source_language.clone());
        let mut inner = self.lock();
        if cancel.load(Ordering::Relaxed) || !Arc::ptr_eq(&inner.cancel, cancel) {
            return Err(tr("已取消").into());
        }
        let session = inner.current;
        let engine = self.clone();
        let flag = stop_decoding.clone();
        let thread = std::thread::Builder::new()
            .name("recognition".into())
            .spawn(move || recognize(engine, vad, receiver, both, flag, asr, language, session))
            .map_err(|e| e.to_string())?;
        inner.recognition = Some(thread);
        inner.resamplers = [None, None];
        inner.stop_decoding = stop_decoding;
        inner.translator = translator;
        inner.state = RunState::Listening;
        inner.listening = Some(session);
        inner.task = None;
        match file {
            Some(path) => {
                drop(inner);
                play_file(self.clone(), path, sender)?;
            }
            None => {
                inner.audio = Some(sender);
                drop(inner);
                self.emit("audio", json!({"start": true, "microphone": microphone, "playback": playback}));
            }
        }
        self.emit_status();
        self.emit_sessions();
        Ok(())
    }

    /// Audio from Kotlin: `source` 0 is the microphone, 1 the sound of other apps.
    pub fn push_audio(&self, source: usize, rate: u32, samples: &[f32]) {
        let mut inner = self.lock();
        if inner.audio.is_none() || source > 1 {
            return;
        }
        let slot = &mut inner.resamplers[source];
        if slot.as_ref().is_none_or(|(r, _)| *r != rate) {
            *slot = Some((rate, Resampler::new(rate)));
        }
        let resampled = slot.as_mut().map(|(_, r)| r.process(samples)).unwrap_or_default();
        if let Some(sender) = &inner.audio {
            let _ = sender.send((source, resampled));
        }
    }

    /// Stops listening. What was already heard still appears, when it is ready.
    pub async fn stop(&self) {
        let (recognition, translator) = {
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
            inner.cancel.store(true, Ordering::Relaxed); // ends a file being played
            inner.audio = None; // ends the stream of audio, which ends recognition
            (inner.recognition.take(), inner.translator.clone())
        };
        self.emit("audio", json!({"start": false}));
        self.emit_status();
        let engine = self.arc();
        let finishing = self.runtime.spawn(async move {
            if let Some(thread) = recognition {
                let _ = tokio::task::spawn_blocking(move || thread.join()).await;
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
            engine.emit_status();
            engine.save_now();
        });
        self.lock().finishing = Some(finishing);
    }

    /// Waits until what was heard before Stop has been recognized and translated.
    pub async fn wait_until_finished(&self) {
        let finishing = self.lock().finishing.take();
        if let Some(finishing) = finishing {
            let _ = finishing.await;
        }
    }

    /// Stops and starts again, for a change that needs it, such as another model.
    pub async fn restart_if_listening(&self) {
        if self.lock().state == RunState::Listening {
            self.stop().await;
            self.arc().start(None).await;
        }
    }

    // MARK: - Models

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
            log::info(&format!("downloading {url}"));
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
        self.emit_models();
        Ok(())
    }

    /// Loads Qwen3-ASR, or keeps the one already loaded: on the NPU, a GPU or the processor, as
    /// chosen in Settings, trying the next when one fails (see compute.rs).
    async fn ensure_asr(&self, files: &[Needed; 2], size: &str) -> Result<Arc<Asr>, String> {
        let preference = self.lock().compute.preference.clone();
        let key = format!("{} on {preference}", files[0].path.display());
        let mut slot = self.asr.lock().await;
        if let Some(loaded) = slot.as_ref().filter(|l| l.key == key) {
            return Ok(loaded.asr.clone());
        }
        *slot = None; // another model, which would only take up memory
        self.set_device(None);
        let name = models::asr_model(size).name;
        self.set_task(Some(Task { message: trf("正在加载语音识别模型 {name}…", &[("name", name)]), progress: None }));
        let inventory = self.inventory().await;
        let failed = self.lock().compute.failed.clone();
        let mut passed_over: Vec<String> = Vec::new();
        for device in compute::plan(&preference, &inventory, &failed) {
            let label = device.as_ref().map(|d| inventory.describe(d)).unwrap_or_else(|| "CPU".into());
            if let Some(device) = &device {
                self.set_task(Some(Task { message: format!("{} · {label}", trf("正在加载语音识别模型 {name}…", &[("name", name)])), progress: None }));
                self.update_compute(|c| c.trying = Some(device.name.clone()));
            }
            let (model, mmproj, config) = (files[0].path.clone(), files[1].path.clone(), self.asr_config.clone());
            let device_name = device.as_ref().map(|d| d.name.clone());
            let started = Instant::now();
            let result = tokio::task::spawn_blocking(move || -> Result<(Asr, f64, String), String> {
                let asr = Asr::load(&config.library, &model, &mmproj, config.threads, device_name.as_deref())?;
                let loaded = started.elapsed().as_secs_f64();
                // The processor is the last resort, and needs no check.
                let probe = if device_name.is_some() { asr.probe()? } else { String::new() };
                Ok((asr, loaded, probe))
            })
            .await
            .map_err(|e| e.to_string())
            .and_then(|r| r);
            match result {
                Ok((asr, loaded, probe)) => {
                    log::info(&format!(
                        "loaded {name} on {label} in {loaded:.1} s, checked in {:.1} s ({probe:?}), {} threads; {}",
                        started.elapsed().as_secs_f64() - loaded,
                        self.asr_config.threads,
                        asr.system_info()
                    ));
                    self.update_compute(|c| {
                        c.trying = None;
                        c.in_use = device.as_ref().map(|d| d.name.clone());
                    });
                    let kind = device.as_ref().map(|d| d.kind.clone()).unwrap_or_else(|| "cpu".into());
                    let device_name = device.as_ref().map(|d| d.name.clone()).unwrap_or_else(|| "CPU".into());
                    self.set_device(Some(json!({"kind": kind, "name": device_name, "description": label, "passedOver": passed_over})));
                    // Chosen by hand and not had: say so. Automatic choices just go on.
                    if !passed_over.is_empty() && preference != "auto" {
                        let reasons = passed_over.join("; ");
                        let text = if i18n::is_english() {
                            format!("Couldn't use the {} ({reasons}); recognizing on {label} instead.", preference.to_uppercase())
                        } else {
                            format!("{} 无法使用（{reasons}），改用 {label} 识别。", preference.to_uppercase())
                        };
                        self.lock().notice = Some(text);
                    }
                    let asr = Arc::new(asr);
                    *slot = Some(LoadedAsr { key, asr: asr.clone() });
                    return Ok(asr);
                }
                Err(error) => {
                    log::error(&format!("cannot load {name} on {label}: {error}"));
                    let Some(device) = device else {
                        return Err(trf("无法加载语音识别模型：{error}", &[("error", &error)]));
                    };
                    self.update_compute(|c| {
                        c.trying = None;
                        c.failed.insert(device.name.clone(), error.clone());
                    });
                    passed_over.push(format!("{label}: {error}"));
                }
            }
        }
        Err(trf("无法加载语音识别模型：{error}", &[("error", "no device")]))
    }

    // MARK: - Where recognition runs

    /// What libltasr can run on, asked once (on Android this loads the backend modules).
    pub async fn inventory(&self) -> Inventory {
        if let Some(inventory) = self.lock().inventory.clone() {
            return inventory;
        }
        let library = self.asr_config.library.clone();
        let inventory = match tokio::task::spawn_blocking(move || asr::devices(&library)).await {
            Ok(Ok(value)) => serde_json::from_value::<Inventory>(value).unwrap_or_default(),
            Ok(Err(error)) => Inventory { error: Some(error), ..Inventory::default() },
            Err(error) => Inventory { error: Some(error.to_string()), ..Inventory::default() },
        };
        log::info(&format!(
            "devices: {}; modules: {:?}{}",
            inventory.devices.iter().map(|d| format!("{} ({}, {})", d.name, d.description, d.kind)).collect::<Vec<_>>().join(", "),
            inventory.modules,
            if inventory.htp.is_empty() { String::new() } else { format!("; NPU Hexagon {}", inventory.htp) }
        ));
        self.lock().inventory = Some(inventory.clone());
        self.emit_compute();
        inventory
    }

    fn compute_payload(inner: &Inner) -> Value {
        json!({
            "preference": inner.compute.preference,
            "options": compute::options(inner.inventory.as_ref(), &inner.compute),
            "device": inner.device,
            "htp": inner.inventory.as_ref().map(|i| i.htp.clone()).unwrap_or_default(),
        })
    }

    pub fn compute_status(&self) -> Value {
        Self::compute_payload(&self.lock())
    }

    fn emit_compute(&self) {
        let payload = Self::compute_payload(&self.lock());
        self.emit("compute", payload);
    }

    fn update_compute(&self, change: impl FnOnce(&mut Saved)) {
        let mut inner = self.lock();
        change(&mut inner.compute);
        inner.compute.save(&self.paths.compute);
    }

    fn set_device(&self, device: Option<Value>) {
        self.lock().device = device;
        self.emit_status();
        self.emit_compute();
    }

    /// "运行在" in Settings: auto, npu, gpu or cpu. Loads the model again when it is listening.
    pub async fn set_compute(&self, preference: &str) {
        let inventory = self.inventory().await;
        self.update_compute(|c| c.choose(preference, &inventory));
        self.emit_compute();
        if self.lock().state == RunState::Listening {
            self.restart_if_listening().await;
        } else if self.lock().state == RunState::Idle {
            self.release_model().await;
        }
    }

    /// Kotlin found that the app's last run ended in a native crash (ApplicationExitInfo): if
    /// the model was on the NPU or a GPU then, that device is left out from now on.
    pub fn last_run_crashed(&self) {
        let device = self.lock().last_device.take();
        if let Some(device) = device {
            log::error(&format!("the last run crashed with the model on {device}; not using it again unless chosen"));
            self.update_compute(|c| {
                c.failed.insert(device, compute::CRASHED.into());
            });
            self.emit_compute();
        }
    }

    /// A transcription failed on the NPU or a GPU: it is left out from now on, and the model is
    /// loaded again elsewhere at the next start.
    fn device_failed(&self, error: &str) {
        let name = self.lock().compute.in_use.clone();
        if let Some(name) = name {
            self.update_compute(|c| {
                c.failed.insert(name, error.to_string());
            });
            let engine = self.arc();
            self.runtime.spawn(async move {
                engine.wait_until_idle().await;
                engine.release_model().await;
            });
        }
    }

    async fn wait_until_idle(&self) {
        while self.lock().state != RunState::Idle {
            tokio::time::sleep(std::time::Duration::from_millis(200)).await;
        }
    }

    async fn release_model(&self) {
        *self.asr.lock().await = None;
        self.update_compute(|c| c.in_use = None);
        self.set_device(None);
    }

    /// Frees the recognition model's memory, when the system asks for it and nothing is heard.
    pub async fn release_memory(&self) {
        if self.lock().state == RunState::Idle {
            self.release_model().await;
        }
    }

    fn emit_models(&self) {
        let status = self.model_status();
        self.emit("models", status);
    }

    /// Which of the recognition models are already on the phone.
    pub fn model_status(&self) -> Value {
        let dir = self.models_dir();
        let asr: Vec<Value> = models::ASR_MODELS
            .iter()
            .map(|m| {
                let [model, mmproj] = models::asr_files(&dir, m.id, false);
                json!({"id": m.id, "name": m.name, "bytes": m.model.size + m.mmproj.size, "memoryGb": m.memory_gb, "present": model.is_present() && mmproj.is_present()})
            })
            .collect();
        json!({"asr": asr})
    }

    /// Deletes a downloaded recognition model.
    pub async fn delete_model(&self, id: &str) {
        let files = models::asr_files(&self.models_dir(), id, false);
        let mut slot = self.asr.lock().await;
        if slot.as_ref().is_some_and(|l| l.key == files[0].path.display().to_string()) {
            if self.lock().state != RunState::Idle {
                return;
            }
            *slot = None;
        }
        for file in &files {
            let _ = std::fs::remove_file(&file.path);
        }
        drop(slot);
        self.emit_models();
    }

    // MARK: - Translation

    pub fn set_key(&self, name: &str, key: &str) {
        self.keys.lock().unwrap_or_else(lock_error).insert(name.to_string(), key.trim().to_string());
    }

    fn key(&self, name: &str) -> String {
        self.keys.lock().unwrap_or_else(lock_error).get(name).cloned().unwrap_or_default()
    }

    /// A new key from the settings screen (Kotlin has already stored it in the Keystore).
    pub async fn key_changed(&self, name: &str, key: &str) {
        if self.key(name) == key.trim() {
            return;
        }
        self.set_key(name, key);
        let provider = self.settings().provider;
        if provider == name {
            self.replace_translator().await;
        }
    }

    /// The service the settings choose. "local" is translation on the phone with ML Kit.
    async fn service(&self, for_listing: bool) -> Result<Arc<dyn TranslationService>, String> {
        let settings = self.settings();
        match settings.provider.as_str() {
            "openai" => {
                // Listing models must not need a model to be chosen first.
                let model = if for_listing && settings.openai_model.is_empty() { "any" } else { &settings.openai_model };
                let service = OpenAICompatibleService::new(&self.key("openai"), model, &settings.openai_base_url, &settings.openai_thinking)
                    .map_err(|e| e.describe())?;
                Ok(Arc::new(service))
            }
            "local" => Ok(Arc::new(DeviceTranslation::new(self.me.clone(), &settings.source_language, &settings.target_language))),
            _ => {
                let key = self.key("claude");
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

    async fn make_translator(&self, _cancel: &AtomicBool) -> Result<Option<Translator>, String> {
        if !self.settings().translate {
            return Ok(None);
        }
        let service = self.service(false).await?;
        let (target, history) = {
            let inner = self.lock();
            let session = inner.listening.unwrap_or(inner.current);
            let history = inner.sessions.iter().find(|s| s.id == session).map(Session::context_history).unwrap_or_default();
            (inner.settings.target_language.clone(), history)
        };
        let me = self.me.clone();
        Ok(Some(Translator::with_runtime(
            service,
            &target,
            history,
            move |event| {
                if let Some(engine) = me.upgrade() {
                    engine.handle(event);
                }
            },
            self.runtime.clone(),
        )))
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
        self.save_now();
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
            self.runtime.spawn(async move { old.finish().await });
        }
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
        self.runtime.spawn(async move { engine.stop().await });
    }

    fn heard(&self, language: &str) {
        if !language.is_empty() {
            *self.heard_language.lock().unwrap_or_else(lock_error) = language.to_string();
        }
    }

    pub fn heard_language(&self) -> String {
        self.heard_language.lock().unwrap_or_else(lock_error).clone()
    }

    /// Asks Kotlin to translate on the device and waits for the answer.
    pub async fn translate_on_device(&self, text: &str, source: &str, target: &str) -> Result<String, String> {
        let id = self.next_translation.fetch_add(1, Ordering::Relaxed);
        let (sender, receiver) = oneshot::channel();
        self.translations.lock().unwrap_or_else(lock_error).insert(id, sender);
        self.host.translate(id, text, source, target);
        receiver.await.unwrap_or_else(|_| Err("no answer".into()))
    }

    pub fn translation_done(&self, id: u64, result: Result<String, String>) {
        if let Some(sender) = self.translations.lock().unwrap_or_else(lock_error).remove(&id) {
            let _ = sender.send(result);
        }
    }

    // MARK: - Settings

    /// Applies a change from the settings screen: `patch` holds the fields that changed.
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
            self.emit("language", json!({"english": i18n::is_english()}));
        }
        self.emit_settings();
        self.save_now();
        if before.models_dir != after.models_dir || before.asr_size != after.asr_size {
            self.emit_models();
        }

        let restart = before.audio_source != after.audio_source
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
            || before.openai_thinking != after.openai_thinking;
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

    /// Asks the service which models it has, for the settings screen.
    pub async fn list_models(&self) -> Result<Vec<ModelInfo>, String> {
        let settings = self.settings();
        if settings.provider == "local" {
            return Ok(Vec::new());
        }
        self.set_service_status(tr("正在获取模型…").into());
        let result = match self.service(true).await {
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
                let mut status = trf("已获取 {count} 个模型", &[("count", &models.len().to_string())]);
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
        let started = Instant::now();
        let target = self.settings().target_language;
        let result = match self.service(false).await {
            Ok(service) => service
                .translate(&system_prompt(&target), "Hello, this is a test.", &[], true)
                .await
                .map(|reply| (reply, service.dropped_reasoning()))
                .map_err(|e| e.describe()),
            Err(error) => Err(error),
        };
        let status = match result {
            Ok((reply, dropped)) => {
                let mut status = trf(
                    "可用，用时 {seconds} 秒：{reply}",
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

    /// Downloads the recognition model ahead of time, from the settings screen.
    pub async fn download_asr_model(&self) {
        if self.lock().state != RunState::Idle {
            return;
        }
        let cancel = Arc::new(AtomicBool::new(false));
        self.lock().cancel = cancel.clone();
        let settings = self.settings();
        let files = models::asr_files(&self.models_dir(), &settings.asr_size, self.mirror());
        let name = models::asr_model(&settings.asr_size).name;
        let result = self.ensure_files(&files, &trf("正在下载语音识别模型 {name}", &[("name", name)]), &cancel).await;
        self.set_task(None);
        if let Err(error) = result {
            if !cancel.load(Ordering::Relaxed) {
                self.set_notice(Some(error));
            }
        }
        self.emit_models();
    }

    /// Stops a download started from the settings screen.
    pub fn cancel_download(&self) {
        let inner = self.lock();
        if inner.state == RunState::Idle {
            inner.cancel.store(true, Ordering::Relaxed);
        }
    }
}

pub fn merge_json(target: &mut Value, patch: Value) {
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

/// Plays a WAV file into the recognizer at the pace of speech, then stops listening.
fn play_file(engine: Arc<Engine>, path: PathBuf, sender: mpsc::Sender<Samples>) -> Result<(), String> {
    let bytes = std::fs::read(&path).map_err(|e| format!("{}: {e}", path.display()))?;
    let samples = audio::read_wav(&bytes).ok_or_else(|| format!("{}: not a 16 kHz mono WAV file", path.display()))?;
    let cancel = engine.lock().cancel.clone();
    log::info(&format!("playing {} ({:.1} s) into the recognizer", path.display(), samples.len() as f64 / 16000.0));
    std::thread::Builder::new()
        .name("file audio".into())
        .spawn(move || {
            const STEP: usize = 1600; // 0.1 s, about what AudioRecord delivers at a time
            let started = Instant::now();
            // A second of silence at the end lets the voice detector hear the end of speech.
            let tail = vec![0.0f32; 16000];
            for (n, chunk) in samples.chunks(STEP).chain(tail.chunks(STEP)).enumerate() {
                if cancel.load(Ordering::Relaxed) || sender.send((0, chunk.to_vec())).is_err() {
                    return;
                }
                let due = std::time::Duration::from_secs_f64((n + 1) as f64 * STEP as f64 / 16000.0);
                if let Some(wait) = due.checked_sub(started.elapsed()) {
                    std::thread::sleep(wait);
                }
            }
            drop(sender);
            log::info("the file has been played; stopping");
            let runtime = engine.runtime.clone();
            runtime.spawn(async move { engine.stop().await });
        })
        .map_err(|e| e.to_string())?;
    Ok(())
}

/// The recognition thread: audio in, sentences out, until the audio ends.
#[allow(clippy::too_many_arguments)]
fn recognize(
    engine: Arc<Engine>,
    mut vad: livetrans_vad::Vad,
    receiver: mpsc::Receiver<Samples>,
    both: bool,
    stop_decoding: Arc<AtomicBool>,
    asr: Arc<Asr>,
    language: Option<String>,
    session: Uuid,
) {
    let mut transcribe = |samples: &[f32]| -> Result<String, livetrans_core::BoxError> {
        let started = Instant::now();
        let heard = asr.transcribe(samples, language.as_deref()).inspect_err(|e| engine.device_failed(e))?;
        log::info(&format!(
            "asr: {:.1} s of audio in {:.2} s: [{}] {}",
            samples.len() as f64 / 16000.0,
            started.elapsed().as_secs_f64(),
            heard.language,
            heard.text
        ));
        engine.heard(&heard.language);
        Ok(heard.text)
    };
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
