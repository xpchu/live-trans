//! Talking to llama.cpp's llama-server: the command lines that start it, and Qwen3-ASR
//! transcription over its OpenAI-compatible API with audio input. Follows the Python app's
//! `livetrans/asr_llama.py` (tag `python-final`).

use std::path::Path;
use std::time::Duration;

use serde_json::{json, Value};

use crate::audio::wav_base64;
use crate::recognition::{parse_answer, ANSWER_MARKER};
use crate::BoxError;

/// Long enough for the first start of a large model on a slow disk.
pub const SERVER_START_TIMEOUT: Duration = Duration::from_secs(600);
pub const REQUEST_TIMEOUT: Duration = Duration::from_secs(60);

/// The executable's name on this system.
pub fn server_executable_name() -> &'static str {
    if cfg!(windows) {
        "llama-server.exe"
    } else {
        "llama-server"
    }
}

fn common(model: &Path, port: u16) -> Vec<String> {
    vec![
        "-m".into(),
        model.display().to_string(),
        "--host".into(),
        "127.0.0.1".into(),
        "--port".into(),
        port.to_string(),
        "--parallel".into(),
        "1".into(), // one request at a time; more slots only use more memory
        "--no-webui".into(),
    ]
}

/// Arguments for a server that transcribes with Qwen3-ASR.
pub fn asr_server_args(model: &Path, mmproj: &Path, port: u16) -> Vec<String> {
    let mut args = common(model, port);
    args.extend(
        [
            "--mmproj",
            &mmproj.display().to_string(),
            "--ctx-size",
            "4096", // enough for 30 s of audio plus its text
            "--ubatch-size",
            "4096", // long clips crash with a smaller audio batch
            "--cache-ram",
            "0", // clips rarely repeat, so the default cache only fills 8 GB of memory
        ]
        .map(String::from),
    );
    args
}

/// Arguments for a server that translates with a local model. Its prompt cache stays on: each
/// request repeats the conversation so far.
pub fn translation_server_args(model: &Path, port: u16) -> Vec<String> {
    let mut args = common(model, port);
    args.extend(["--ctx-size", "8192"].map(String::from));
    args
}

/// The request that transcribes `samples`, with an optional language hint such as "English".
pub fn asr_request(samples: &[f32], language: Option<&str>) -> Value {
    let mut messages = vec![json!({
        "role": "user",
        "content": [{"type": "input_audio", "input_audio": {"data": wav_base64(samples), "format": "wav"}}],
    })];
    if let Some(language) = language.filter(|l| !l.is_empty()) {
        messages.push(json!({"role": "assistant", "content": format!("language {language}{ANSWER_MARKER}")}));
    }
    json!({"messages": messages, "max_tokens": 1024, "temperature": 0})
}

/// Transcribes a clip with the server at `base` (such as `http://127.0.0.1:8080`).
pub async fn transcribe(client: &reqwest::Client, base: &str, samples: &[f32], language: Option<&str>) -> Result<String, BoxError> {
    let reply =
        client.post(format!("{base}/v1/chat/completions")).json(&asr_request(samples, language)).timeout(REQUEST_TIMEOUT).send().await?;
    let status = reply.status();
    let body: Value = reply.json().await?;
    if !status.is_success() {
        let message = body.pointer("/error/message").and_then(Value::as_str).unwrap_or("").to_string();
        return Err(format!("llama-server: HTTP {status} {message}").into());
    }
    let hinted = language.is_some_and(|l| !l.is_empty());
    Ok(answer_text(body.pointer("/choices/0/message").unwrap_or(&Value::Null), hinted))
}

/// The transcript in a reply's message. Recent llama-server builds read `language English<asr_text>`
/// as the model's reasoning: the language goes to `reasoning_content` and `content` is the text
/// alone, without the marker. Older builds leave the whole answer in `content`.
pub fn answer_text(message: &Value, hinted: bool) -> String {
    let content = message["content"].as_str().unwrap_or_default();
    if content.contains(ANSWER_MARKER) {
        return parse_answer(content);
    }
    // With a language hint the reply continues after the marker, so it may not repeat it.
    let split_off = message["reasoning_content"].as_str().is_some_and(|r| !r.trim().is_empty());
    if hinted || split_off {
        return content.trim().to_string();
    }
    // Something other than an answer, such as the model stopping before the marker.
    String::new()
}

/// Whether the server has loaded its model and is ready for requests.
pub async fn is_ready(client: &reqwest::Client, base: &str) -> bool {
    match client.get(format!("{base}/health")).timeout(Duration::from_secs(2)).send().await {
        Ok(reply) => reply.status().is_success(),
        Err(_) => false,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn asr_server_starts_without_the_prompt_cache() {
        let args = asr_server_args(Path::new("/m/a.gguf"), Path::new("/m/mm.gguf"), 4321);
        let value = |flag: &str| args[args.iter().position(|a| a == flag).unwrap() + 1].clone();
        assert_eq!(value("--cache-ram"), "0");
        assert_eq!(value("--mmproj"), "/m/mm.gguf");
        assert_eq!(value("--port"), "4321");
        assert_eq!(value("--host"), "127.0.0.1");
        let translation = translation_server_args(Path::new("/m/q.gguf"), 1);
        assert!(!translation.contains(&"--cache-ram".to_string()));
        assert!(!translation.contains(&"--mmproj".to_string()));
    }

    #[test]
    fn answers_are_read_with_or_without_the_marker() {
        // Older llama-server: everything in the content.
        assert_eq!(answer_text(&json!({"content": "language English<asr_text> Hello."}), false), "Hello.");
        // b12143 and later on Windows: the language is split off as reasoning.
        let split = json!({"content": "Hello.", "reasoning_content": "language English"});
        assert_eq!(answer_text(&split, false), "Hello.");
        assert_eq!(answer_text(&json!({"content": "", "reasoning_content": "language None"}), false), "");
        // A language hint: the reply is the continuation after the marker.
        assert_eq!(answer_text(&json!({"content": " 你好。"}), true), "你好。");
        assert_eq!(answer_text(&json!({"content": "language English"}), false), "");
        assert_eq!(answer_text(&Value::Null, false), "");
    }

    #[test]
    fn the_language_hint_is_an_assistant_prefix() {
        let request = asr_request(&[0.0; 16], Some("English"));
        assert_eq!(request["messages"][1]["content"], "language English<asr_text>");
        assert_eq!(request["messages"][0]["content"][0]["input_audio"]["format"], "wav");
        assert_eq!(asr_request(&[0.0; 16], None)["messages"].as_array().unwrap().len(), 1);
        assert_eq!(asr_request(&[0.0; 16], Some(""))["messages"].as_array().unwrap().len(), 1);
    }
}
