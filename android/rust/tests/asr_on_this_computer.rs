//! Recognizes a WAV file with libltasr built for this computer, the same code the phone runs.
//! Skipped unless these are set:
//!
//! ```text
//! LIVETRANS_LTASR=…/libltasr.dylib LIVETRANS_ASR_MODEL=…/Qwen3-ASR-0.6B-Q8_0.gguf \
//! LIVETRANS_ASR_MMPROJ=…/mmproj-Qwen3-ASR-0.6B-Q8_0.gguf LIVETRANS_WAV=speech.wav \
//! cargo test --release --test asr_on_this_computer -- --nocapture
//! ```

use std::path::PathBuf;
use std::time::Instant;

use livetrans::asr::Asr;
use livetrans_core::audio::read_wav;

fn setting(name: &str) -> Option<String> {
    std::env::var(name).ok().filter(|v| !v.is_empty())
}

#[test]
fn recognizes_a_wav_file() {
    let (Some(library), Some(model), Some(mmproj), Some(wav)) =
        (setting("LIVETRANS_LTASR"), setting("LIVETRANS_ASR_MODEL"), setting("LIVETRANS_ASR_MMPROJ"), setting("LIVETRANS_WAV"))
    else {
        eprintln!("skipped: LIVETRANS_LTASR, LIVETRANS_ASR_MODEL, LIVETRANS_ASR_MMPROJ and LIVETRANS_WAV are not all set");
        return;
    };
    let samples = read_wav(&std::fs::read(&wav).unwrap()).expect("a 16 kHz mono WAV file");
    let started = Instant::now();
    eprintln!("devices: {}", livetrans::asr::devices(&library).unwrap());
    let asr = Asr::load(&library, &PathBuf::from(model), &PathBuf::from(mmproj), 4, None).unwrap();
    eprintln!("loaded in {:.2} s; {}", started.elapsed().as_secs_f64(), asr.system_info());

    // The first transcription that checks a device runs the model right.
    let started = Instant::now();
    let probe = asr.probe().unwrap();
    eprintln!("probe in {:.2} s: {probe}", started.elapsed().as_secs_f64());

    let started = Instant::now();
    let heard = asr.transcribe(&samples, None).unwrap();
    eprintln!("{:.1} s of audio in {:.2} s: [{}] {}", samples.len() as f64 / 16000.0, started.elapsed().as_secs_f64(), heard.language, heard.text);
    assert!(!heard.text.is_empty());
    assert!(!heard.language.is_empty());

    // With a language hint the reply carries on after it, as with llama-server.
    let hinted = asr.transcribe(&samples, Some(&heard.language)).unwrap();
    eprintln!("with the hint: {}", hinted.text);
    assert!(!hinted.text.is_empty());
    assert_eq!(hinted.language, heard.language);
}
