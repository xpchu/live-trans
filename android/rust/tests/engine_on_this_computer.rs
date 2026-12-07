//! The whole engine on this computer, as the app drives it: a WAV file played into the recognizer
//! at the pace of speech, the session's subtitles, and translation through the device service
//! (answered here instead of by ML Kit). Skipped unless LIVETRANS_LTASR, LIVETRANS_ASR_MODEL,
//! LIVETRANS_ASR_MMPROJ and LIVETRANS_WAV are set (see asr_on_this_computer.rs).

use std::path::Path;
use std::sync::{Arc, Mutex, Weak};
use std::time::{Duration, Instant};

use livetrans::engine::{AsrConfig, Engine, Host, RunState};
use serde_json::{json, Value};

#[derive(Default)]
struct Recorder {
    events: Mutex<Vec<(String, Value)>>,
    engine: Mutex<Weak<Engine>>,
}

impl Host for Recorder {
    fn emit(&self, event: &str, payload: &Value) {
        self.events.lock().unwrap().push((event.to_string(), payload.clone()));
    }

    fn translate(&self, id: u64, text: &str, source: &str, target: &str) {
        let engine = self.engine.lock().unwrap().upgrade().unwrap();
        engine.translation_done(id, Ok(format!("[{source}→{target}] {text}")));
    }
}

fn setting(name: &str) -> Option<String> {
    std::env::var(name).ok().filter(|v| !v.is_empty())
}

#[test]
fn a_wav_file_becomes_translated_subtitles() {
    let (Some(library), Some(model), Some(mmproj), Some(wav)) =
        (setting("LIVETRANS_LTASR"), setting("LIVETRANS_ASR_MODEL"), setting("LIVETRANS_ASR_MMPROJ"), setting("LIVETRANS_WAV"))
    else {
        eprintln!("skipped: LIVETRANS_LTASR, LIVETRANS_ASR_MODEL, LIVETRANS_ASR_MMPROJ and LIVETRANS_WAV are not all set");
        return;
    };
    let files = std::env::temp_dir().join(format!("livetrans-android-test-{}", uuid::Uuid::new_v4()));
    let models = files.join("models").join("ggml-org__Qwen3-ASR-0.6B-GGUF");
    std::fs::create_dir_all(&models).unwrap();
    std::os::unix::fs::symlink(&model, models.join("Qwen3-ASR-0.6B-Q8_0.gguf")).unwrap();
    std::os::unix::fs::symlink(&mmproj, models.join("mmproj-Qwen3-ASR-0.6B-Q8_0.gguf")).unwrap();

    let recorder = Arc::new(Recorder::default());
    let config = AsrConfig { library, ..AsrConfig::default() };
    let (runtime, engine) = livetrans::start_for_test(&files, "zh-CN", recorder.clone(), config);
    *recorder.engine.lock().unwrap() = Arc::downgrade(&engine);
    assert_eq!(engine.settings().asr_size, "0.6b", "the phone starts with the small model");

    livetrans::command(&engine, "updateSettings", json!({"provider": "local", "target_language": "French", "translate": true}));
    std::thread::sleep(Duration::from_millis(200));
    let started = Instant::now();
    livetrans::command(&engine, "startFile", json!({"path": wav}));
    // Wait for listening to start, then to end with the file.
    while engine.state() != RunState::Listening {
        assert!(started.elapsed() < Duration::from_secs(60), "never started: {:?}", engine.snapshot()["status"]);
        std::thread::sleep(Duration::from_millis(50));
    }
    while engine.state() != RunState::Idle {
        assert!(started.elapsed() < Duration::from_secs(300));
        std::thread::sleep(Duration::from_millis(100));
    }
    runtime.block_on(engine.wait_until_finished());
    eprintln!("finished {:.1} s after Start", started.elapsed().as_secs_f64());

    let snapshot = engine.snapshot();
    let rows = snapshot["transcript"]["subtitles"].as_array().unwrap().clone();
    for row in &rows {
        eprintln!("{} | {}", row["source"].as_str().unwrap(), row["translation"].as_str().unwrap());
    }
    assert!(!rows.is_empty());
    assert!(rows.iter().all(|r| r["translation"].as_str().unwrap().starts_with('[')), "every row translated");
    let lives = recorder.events.lock().unwrap().iter().filter(|(e, _)| e == "live").count();
    eprintln!("{lives} live updates");
    assert!(lives > 2, "subtitles appear while the speech goes on");

    // Saved like the iPhone app's sessions.
    let saved = std::fs::read_dir(files.join("sessions")).unwrap().count();
    assert_eq!(saved, 1);
    assert!(Path::new(&files.join("settings.json")).exists());
    let _ = std::fs::remove_dir_all(&files);
}
