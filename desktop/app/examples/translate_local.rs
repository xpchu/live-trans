//! Translates a few sentences with a local model the way the app's "local" provider does: a
//! llama-server started with the app's arguments and the same OpenAI-compatible service, the
//! earlier sentences going along as history. For checking a model and a graphics card without
//! the interface.
//!
//!     cargo run --release --example translate_local -- <llama-server> <model.gguf> <target> <sentence>...
//!
//! `target` is a language name from the settings, such as "Simplified Chinese" or "English".
//! Prints each translation with how long it took, and exits with an error if one failed.

use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

use livetrans_core::llama;
use livetrans_core::translation::{system_prompt, HistoryItem, OpenAICompatibleService, TranslationService};

#[tokio::main]
async fn main() -> Result<(), Box<dyn std::error::Error + Send + Sync>> {
    let args: Vec<String> = std::env::args().collect();
    if args.len() < 5 {
        return Err("usage: translate_local <llama-server> <model.gguf> <target> <sentence>...".into());
    }
    let port = std::net::TcpListener::bind("127.0.0.1:0")?.local_addr()?.port();
    let mut server = Command::new(&args[1])
        .args(llama::translation_server_args(args[2].as_ref(), port))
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

    let service = OpenAICompatibleService::local(&format!("{base}/v1"));
    let system = system_prompt(&args[3]);
    let mut history = Vec::new();
    let mut result = Ok(());
    for sentence in &args[4..] {
        let start = Instant::now();
        match service.translate(&system, sentence, &history, true).await {
            Ok(translation) => {
                println!("< {sentence}\n> {translation}  ({:.2} s)", start.elapsed().as_secs_f64());
                history.push(HistoryItem::new(sentence.as_str(), translation));
            }
            Err(error) => {
                println!("< {sentence}\n! {error}");
                result = Err(error.into());
                break;
            }
        }
    }
    let _ = server.kill();
    result
}
