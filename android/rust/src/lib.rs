//! The Android app's engine: `desktop/core` and `desktop/vad` behind JNI, with Qwen3-ASR running in
//! llama.cpp in this process (libltasr). Kotlin draws the screens, owns the microphone and the
//! system services, and talks to this library through `app.livetrans.Native`:
//!
//! * Kotlin → Rust: `init`, `command(name, json)`, `pushAudio`, `translationDone`, `setKey`.
//! * Rust → Kotlin: `Listener.onEvent(name, json)` for what the screens show, and
//!   `Listener.translate(id, text, source, target)` for ML Kit.

pub mod asr;
pub mod certificates;
pub mod compute;
pub mod device_translation;
pub mod engine;
pub mod log;

use std::path::{Path, PathBuf};
use std::sync::{Arc, OnceLock};

use jni::objects::{GlobalRef, JClass, JFloatArray, JObject, JString, JValue};
use jni::sys::{jboolean, jint, jlong, jstring};
use jni::{JNIEnv, JavaVM};
use serde_json::{json, Value};
use uuid::Uuid;

use engine::{AsrConfig, Engine, Host};

static RUNTIME: OnceLock<tokio::runtime::Runtime> = OnceLock::new();
static ENGINE: OnceLock<Arc<Engine>> = OnceLock::new();

struct JniHost {
    vm: JavaVM,
    listener: GlobalRef,
}

impl JniHost {
    fn call(&self, method: &str, signature: &str, make: impl FnOnce(&mut JNIEnv) -> jni::errors::Result<Vec<JObject<'static>>>, extra: Option<jlong>) {
        let Ok(mut env) = self.vm.attach_current_thread_as_daemon() else { return };
        // Threads that never return to Java must free their references themselves.
        let _ = env.with_local_frame(8, |env| -> jni::errors::Result<()> {
            let objects = make(env)?;
            let mut arguments: Vec<JValue> = Vec::new();
            if let Some(id) = extra {
                arguments.push(JValue::Long(id));
            }
            arguments.extend(objects.iter().map(JValue::Object));
            if env.call_method(&self.listener, method, signature, &arguments).is_err() {
                let _ = env.exception_describe();
                let _ = env.exception_clear();
            }
            Ok(())
        });
    }
}

fn java_string(env: &mut JNIEnv, text: &str) -> jni::errors::Result<JObject<'static>> {
    // The local frame frees it; the 'static only satisfies the closure's signature.
    let local = env.new_string(text)?;
    Ok(unsafe { JObject::from_raw(local.into_raw()) })
}

impl Host for JniHost {
    fn emit(&self, event: &str, payload: &Value) {
        let payload = payload.to_string();
        self.call(
            "onEvent",
            "(Ljava/lang/String;Ljava/lang/String;)V",
            |env| Ok(vec![java_string(env, event)?, java_string(env, &payload)?]),
            None,
        );
    }

    fn translate(&self, id: u64, text: &str, source: &str, target: &str) {
        self.call(
            "translate",
            "(JLjava/lang/String;Ljava/lang/String;Ljava/lang/String;)V",
            |env| Ok(vec![java_string(env, text)?, java_string(env, source)?, java_string(env, target)?]),
            Some(id as jlong),
        );
    }
}

fn get_string(env: &mut JNIEnv, text: &JString) -> String {
    env.get_string(text).map(Into::into).unwrap_or_default()
}

fn to_java(env: &mut JNIEnv, text: &str) -> jstring {
    env.new_string(text).map(|s| s.into_raw()).unwrap_or(std::ptr::null_mut())
}

fn engine() -> Option<Arc<Engine>> {
    ENGINE.get().cloned()
}

/// Starts the engine once per process and returns everything the screens need.
#[no_mangle]
pub extern "system" fn Java_app_livetrans_Native_init<'local>(
    mut env: JNIEnv<'local>,
    _class: JClass<'local>,
    files: JString<'local>,
    cache: JString<'local>,
    locale: JString<'local>,
    listener: JObject<'local>,
) -> jstring {
    if let Some(engine) = engine() {
        return to_java(&mut env, &engine.snapshot().to_string());
    }
    let files = PathBuf::from(get_string(&mut env, &files));
    let cache = PathBuf::from(get_string(&mut env, &cache));
    let locale = get_string(&mut env, &locale);
    certificates::install(&cache);
    let (Ok(vm), Ok(listener)) = (env.get_java_vm(), env.new_global_ref(listener)) else { return std::ptr::null_mut() };
    let runtime = RUNTIME.get_or_init(|| {
        tokio::runtime::Builder::new_multi_thread().worker_threads(2).thread_name("engine").enable_all().build().expect("a Tokio runtime")
    });
    let host = Arc::new(JniHost { vm, listener });
    let engine = Engine::new(&files, &locale, host, AsrConfig::default(), runtime.handle().clone());
    log::info(&format!("engine started in {}, locale {locale}", files.display()));
    let engine = ENGINE.get_or_init(|| engine).clone();
    to_java(&mut env, &engine.snapshot().to_string())
}

#[no_mangle]
pub extern "system" fn Java_app_livetrans_Native_snapshot<'local>(mut env: JNIEnv<'local>, _class: JClass<'local>) -> jstring {
    let text = engine().map(|e| e.snapshot().to_string()).unwrap_or_default();
    to_java(&mut env, &text)
}

/// Runs a command from the screens. Quick questions are answered at once; anything that takes
/// time runs on the engine's runtime and reports back through events.
#[no_mangle]
pub extern "system" fn Java_app_livetrans_Native_command<'local>(
    mut env: JNIEnv<'local>,
    _class: JClass<'local>,
    name: JString<'local>,
    arguments: JString<'local>,
) -> jstring {
    let name = get_string(&mut env, &name);
    let arguments: Value = serde_json::from_str(&get_string(&mut env, &arguments)).unwrap_or(Value::Null);
    let answer = match engine() {
        Some(engine) => command(&engine, &name, arguments),
        None => json!({"error": "not started"}),
    };
    to_java(&mut env, &answer.to_string())
}

fn uuid_argument(arguments: &Value, name: &str) -> Option<Uuid> {
    arguments.get(name).and_then(Value::as_str).and_then(|s| Uuid::parse_str(s).ok())
}

fn spawn<F>(engine: &Arc<Engine>, work: impl FnOnce(Arc<Engine>) -> F)
where
    F: std::future::Future<Output = ()> + Send + 'static,
{
    let future = work(engine.clone());
    engine.runtime().spawn(future);
}

pub fn command(engine: &Arc<Engine>, name: &str, arguments: Value) -> Value {
    match name {
        "toggle" => spawn(engine, |e| async move { e.toggle_listening().await }),
        "start" => spawn(engine, |e| async move { e.start(None).await }),
        "stop" => spawn(engine, |e| async move { e.stop().await }),
        "startFile" => {
            let path = arguments.get("path").and_then(Value::as_str).map(PathBuf::from);
            spawn(engine, |e| async move { e.start(path).await })
        }
        "newSession" => spawn(engine, |e| async move { e.new_session().await }),
        "openSession" => {
            if let Some(id) = uuid_argument(&arguments, "id") {
                spawn(engine, |e| async move { e.open_session(id).await })
            }
        }
        "deleteSession" => {
            if let Some(id) = uuid_argument(&arguments, "id") {
                spawn(engine, |e| async move { e.delete_session(id).await })
            }
        }
        "renameSession" => {
            if let Some(id) = uuid_argument(&arguments, "id") {
                engine.rename_session(id, arguments.get("title").and_then(Value::as_str).unwrap_or(""));
            }
        }
        "sessionText" => {
            let text = uuid_argument(&arguments, "id").map(|id| engine.session_text(id)).unwrap_or_default();
            return json!({"text": text});
        }
        "setTranslate" => {
            let on = arguments.get("on").and_then(Value::as_bool).unwrap_or(true);
            spawn(engine, |e| async move { e.set_translate(on).await })
        }
        "updateSettings" => spawn(engine, |e| async move {
            if let Err(error) = e.update_settings(arguments).await {
                e.set_notice(Some(error));
            }
        }),
        "setOverlayFrame" => {
            if let Some(frame) = arguments.get("frame").and_then(|f| serde_json::from_value::<[f64; 4]>(f.clone()).ok()) {
                engine.set_overlay_frame(frame);
                engine.save_now();
            }
        }
        "listModels" => spawn(engine, |e| async move {
            let _ = e.list_models().await;
        }),
        "testService" => spawn(engine, |e| async move { e.test_service().await }),
        "modelStatus" => return engine.model_status(),
        "downloadModel" => spawn(engine, |e| async move { e.download_asr_model().await }),
        "cancelDownload" => engine.cancel_download(),
        "deleteModel" => {
            let id = arguments.get("id").and_then(Value::as_str).unwrap_or_default().to_string();
            spawn(engine, |e| async move { e.delete_model(&id).await })
        }
        "keyChanged" => {
            let name = arguments.get("name").and_then(Value::as_str).unwrap_or_default().to_string();
            let key = arguments.get("key").and_then(Value::as_str).unwrap_or_default().to_string();
            spawn(engine, |e| async move { e.key_changed(&name, &key).await })
        }
        "recentRows" => return engine.recent_rows(arguments.get("count").and_then(Value::as_u64).unwrap_or(3) as usize),
        "save" => engine.save_now(),
        "releaseMemory" => spawn(engine, |e| async move { e.release_memory().await }),
        "dismissNotice" => engine.set_notice(None),
        "computeStatus" => return engine.compute_status(),
        "checkDevices" => spawn(engine, |e| async move {
            e.inventory().await;
        }),
        "setCompute" => {
            let preference = arguments.get("preference").and_then(Value::as_str).unwrap_or("auto").to_string();
            spawn(engine, |e| async move { e.set_compute(&preference).await })
        }
        "lastRunCrashed" => engine.last_run_crashed(),
        "setNotice" => engine.set_notice(arguments.get("text").and_then(Value::as_str).map(str::to_string)),
        _ => return json!({"error": format!("unknown command {name}")}),
    }
    Value::Null
}

/// Audio from AudioRecord: `source` 0 is the microphone, 1 other apps' sound.
#[no_mangle]
pub extern "system" fn Java_app_livetrans_Native_pushAudio<'local>(
    env: JNIEnv<'local>,
    _class: JClass<'local>,
    source: jint,
    rate: jint,
    samples: JFloatArray<'local>,
    count: jint,
) {
    let Some(engine) = engine() else { return };
    let mut buffer = vec![0.0f32; count.max(0) as usize];
    if env.get_float_array_region(&samples, 0, &mut buffer).is_ok() {
        engine.push_audio(source as usize, rate as u32, &buffer);
    }
}

#[no_mangle]
pub extern "system" fn Java_app_livetrans_Native_translationDone<'local>(
    mut env: JNIEnv<'local>,
    _class: JClass<'local>,
    id: jlong,
    ok: jboolean,
    text: JString<'local>,
) {
    let text = get_string(&mut env, &text);
    if let Some(engine) = engine() {
        engine.translation_done(id as u64, if ok != 0 { Ok(text) } else { Err(text) });
    }
}

/// An API key read from the Keystore at start-up. Kept in memory only.
#[no_mangle]
pub extern "system" fn Java_app_livetrans_Native_setKey<'local>(
    mut env: JNIEnv<'local>,
    _class: JClass<'local>,
    name: JString<'local>,
    key: JString<'local>,
) {
    let (name, key) = (get_string(&mut env, &name), get_string(&mut env, &key));
    if let Some(engine) = engine() {
        engine.set_key(&name, &key);
    }
}

/// For tests on a computer: an engine with its own runtime, reporting to `host`.
pub fn start_for_test(files: &Path, locale: &str, host: Arc<dyn Host>, asr: AsrConfig) -> (tokio::runtime::Runtime, Arc<Engine>) {
    let runtime = tokio::runtime::Builder::new_multi_thread().worker_threads(2).enable_all().build().expect("a Tokio runtime");
    let engine = Engine::new(files, locale, host, asr, runtime.handle().clone());
    (runtime, engine)
}
