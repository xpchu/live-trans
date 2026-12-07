//! Recognizes a WAV file the way the app recognizes live sound: Silero VAD, the streaming window
//! and llama-server with Qwen3-ASR. For checking a build end to end without a sound card.
//!
//!     cargo run --release --example transcribe_file -- <llama-server> <model.gguf> <mmproj.gguf> <speech.wav> [language]
//!
//! Prints each sentence, and exits with an error if there were none.

use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

use livetrans_core::recognition::{monotonic_clock, SpeechPipeline};
use livetrans_core::{audio, llama, BLOCK_SIZE};

#[tokio::main]
async fn main() -> Result<(), Box<dyn std::error::Error + Send + Sync>> {
    let args: Vec<String> = std::env::args().collect();
    if args.len() < 5 {
        return Err("usage: transcribe_file <llama-server> <model.gguf> <mmproj.gguf> <speech.wav> [language]".into());
    }
    let language = args.get(5).cloned();
    let samples = audio::read_wav(&std::fs::read(&args[4])?).ok_or("not a 16-bit PCM WAV file")?;
    println!("{:.1} s of audio", samples.len() as f64 / 16000.0);

    let port = std::net::TcpListener::bind("127.0.0.1:0")?.local_addr()?.port();
    let mut server = Command::new(&args[1])
        .args(llama::asr_server_args(args[2].as_ref(), args[3].as_ref(), port))
        .stdout(Stdio::null())
        .stderr(Stdio::inherit())
        .spawn()?;
    let base = format!("http://127.0.0.1:{port}");
    let client = reqwest::Client::new();
    let started = Instant::now();
    while !llama::is_ready(&client, &base).await {
        if server.try_wait()?.is_some() || started.elapsed() > Duration::from_secs(300) {
            let _ = server.kill();
            return Err("llama-server did not start".into());
        }
        tokio::time::sleep(Duration::from_millis(500)).await;
    }
    println!("llama-server ready after {:.1} s", started.elapsed().as_secs_f64());

    let result = tokio::task::spawn_blocking(move || -> Result<Vec<String>, String> {
        let runtime = tokio::runtime::Handle::current();
        let mut vad = livetrans_vad::Vad::new().map_err(|e| e.to_string())?;
        let mut transcribe = |clip: &[f32]| runtime.block_on(llama::transcribe(&client, &base, clip, language.as_deref()));
        let mut pipeline = SpeechPipeline::new(1.0, monotonic_clock());
        let mut sentences = Vec::new();
        // A second of silence at the end lets the voice detector hear the speech end.
        let padded: Vec<f32> = samples.iter().copied().chain(std::iter::repeat_n(0.0, 16000)).collect();
        for block in padded.as_chunks::<BLOCK_SIZE>().0 {
            let probability = vad.probability(block).map_err(|e| e.to_string())?;
            let update = pipeline.push(block, probability, true, &mut transcribe).map_err(|e| e.to_string())?;
            for sentence in update.finished {
                println!("> {sentence}");
                sentences.push(sentence);
            }
        }
        for sentence in pipeline.close(&mut transcribe).map_err(|e| e.to_string())? {
            println!("> {sentence}");
            sentences.push(sentence);
        }
        Ok(sentences)
    })
    .await?;
    let _ = server.kill();
    let sentences = result?;
    if sentences.is_empty() {
        return Err("nothing was recognized".into());
    }
    Ok(())
}
