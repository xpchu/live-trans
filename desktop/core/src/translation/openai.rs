//! OpenAI itself, any compatible service such as DeepSeek, Ollama or vLLM, and the local
//! llama-server that runs a translation model on this computer.

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::LazyLock;

use async_trait::async_trait;
use regex::Regex;
use serde_json::{json, Map, Value};

use super::{
    clean_lines, conversation, http_client, merge, request_timeout, send, HistoryItem, ModelInfo, TranslationError, TranslationService,
    SERVICE_DEFAULT, THINKING_OFF,
};

// Reasoning models on these services often put their reasoning in the text.
static THINK: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"(?s)<think>.*?(</think>|$)").unwrap());
static REASONING_REFUSED: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"(?i)reasoning|thinking|effort").unwrap());

pub struct OpenAICompatibleService {
    key: String,
    model: String,
    base: String,
    thinking: String,
    /// Fields every request carries, such as a local model's sampling settings.
    extra: Map<String, Value>,
    client: reqwest::Client,
    no_reasoning: AtomicBool, // this model turned down the reasoning fields
}

impl OpenAICompatibleService {
    pub fn new(key: &str, model: &str, base_url: &str, thinking: &str) -> Result<Self, TranslationError> {
        let trimmed = base_url.trim();
        let base = if trimmed.is_empty() { "https://api.openai.com/v1" } else { trimmed };
        match reqwest::Url::parse(base) {
            Ok(url) if url.scheme() == "http" || url.scheme() == "https" => {}
            _ => return Err(TranslationError::Rejected(trimmed.to_string())),
        }
        Ok(OpenAICompatibleService {
            key: key.trim().to_string(),
            model: model.to_string(),
            base: base.trim_end_matches('/').to_string(),
            thinking: thinking.to_string(),
            extra: Map::new(),
            client: http_client(),
            no_reasoning: AtomicBool::new(false),
        })
    }

    /// A llama-server on this computer running a Qwen3.5 model, which must not think: subtitles
    /// need to be quick, and these models translate well without it.
    pub fn local(base_url: &str) -> Self {
        let mut service = Self::new("", "local", base_url, SERVICE_DEFAULT).expect("a local URL");
        service.extra = json!({
            "chat_template_kwargs": {"enable_thinking": false},
            // Qwen's suggested non-thinking settings, a little cooler, since a translation should
            // stay close to what was said.
            "temperature": 0.3,
            "top_p": 0.8,
            "top_k": 20,
        })
        .as_object()
        .cloned()
        .unwrap();
        service
    }

    fn authorize(&self, builder: reqwest::RequestBuilder) -> reqwest::RequestBuilder {
        if self.key.is_empty() {
            builder
        } else {
            builder.bearer_auth(&self.key)
        }
    }

    pub fn reasoning_fields(&self) -> Map<String, Value> {
        let mut fields = Map::new();
        if self.thinking == SERVICE_DEFAULT || self.no_reasoning.load(Ordering::Relaxed) {
            return fields;
        }
        if self.thinking != THINKING_OFF {
            fields.insert("reasoning_effort".into(), json!(self.thinking));
        } else if self.base.contains("deepseek.com") {
            fields.insert("thinking".into(), json!({"type": "disabled"})); // its documented way
        } else {
            fields.insert("reasoning_effort".into(), json!("none"));
        }
        fields
    }

    pub fn cleaned(reply: &str) -> String {
        clean_lines(&THINK.replace_all(reply, ""))
    }
}

#[async_trait]
impl TranslationService for OpenAICompatibleService {
    async fn list_models(&self) -> Result<Vec<ModelInfo>, TranslationError> {
        let request = self.authorize(self.client.get(format!("{}/models", self.base))).timeout(std::time::Duration::from_secs(20));
        let reply = send(request).await?;
        if !(200..300).contains(&reply.status) {
            if reply.status == 401 {
                return Err(TranslationError::BadKey);
            }
            return Err(TranslationError::Service(reply.error_message()));
        }
        Ok(reply.json()["data"]
            .as_array()
            .into_iter()
            .flatten()
            .filter_map(|model| model["id"].as_str().map(|id| ModelInfo::new(id, id)))
            .collect())
    }

    async fn translate(&self, system: &str, text: &str, history: &[HistoryItem], is_final: bool) -> Result<String, TranslationError> {
        if self.model.is_empty() {
            return Err(TranslationError::NotConfigured);
        }
        let mut messages = vec![json!({"role": "system", "content": system})];
        messages.extend(conversation(text, history));
        let mut body = Map::new();
        body.insert("model".into(), json!(self.model));
        body.insert("messages".into(), Value::Array(messages));
        merge(&mut body, self.extra.clone());
        let reasoning = self.reasoning_fields();
        merge(&mut body, reasoning.clone());
        let url = format!("{}/chat/completions", self.base);
        let timeout = request_timeout(is_final);
        let mut reply = send(self.authorize(self.client.post(&url)).json(&body).timeout(timeout)).await?;
        if reply.status == 400 && !reasoning.is_empty() && REASONING_REFUSED.is_match(&reply.error_message()) {
            // Better subtitles at the default thinking level than no subtitles at all.
            self.no_reasoning.store(true, Ordering::Relaxed);
            for key in reasoning.keys() {
                body.remove(key);
            }
            reply = send(self.authorize(self.client.post(&url)).json(&body).timeout(timeout)).await?;
        }
        match reply.status {
            200..=299 => {}
            401 | 403 => return Err(TranslationError::BadKey),
            404 => return Err(TranslationError::ModelNotFound(self.model.clone())),
            400 | 413 | 422 => return Err(TranslationError::Rejected(reply.error_message())),
            _ => return Err(TranslationError::Service(reply.error_message())),
        }
        let json = reply.json();
        let choice = &json["choices"][0];
        if choice["finish_reason"].as_str() == Some("content_filter") {
            return Err(TranslationError::Refused);
        }
        Ok(Self::cleaned(choice["message"]["content"].as_str().unwrap_or_default()))
    }

    fn dropped_reasoning(&self) -> bool {
        self.no_reasoning.load(Ordering::Relaxed)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn service(thinking: &str, url: &str) -> OpenAICompatibleService {
        OpenAICompatibleService::new("", "m", url, thinking).unwrap()
    }

    #[test]
    fn compatible_services_get_the_chosen_effort() {
        assert_eq!(service("high", "https://example.com/v1").reasoning_fields()["reasoning_effort"], "high");
        assert_eq!(service(THINKING_OFF, "https://example.com/v1").reasoning_fields()["reasoning_effort"], "none");
        assert!(service(SERVICE_DEFAULT, "https://example.com/v1").reasoning_fields().is_empty());
        assert!(service(THINKING_OFF, "https://api.deepseek.com").reasoning_fields().contains_key("thinking"));
        assert_eq!(service("high", "https://api.deepseek.com").reasoning_fields()["reasoning_effort"], "high");
    }

    #[test]
    fn a_bad_address_is_rejected() {
        assert!(OpenAICompatibleService::new("", "m", "not a url", THINKING_OFF).is_err());
        assert!(OpenAICompatibleService::new("", "m", "ftp://example.com", THINKING_OFF).is_err());
        assert!(OpenAICompatibleService::new("", "m", "  ", THINKING_OFF).is_ok());
    }

    #[test]
    fn reasoning_is_removed_from_replies() {
        assert_eq!(OpenAICompatibleService::cleaned("<think>why\nnot</think>\n你好"), "你好");
        assert_eq!(OpenAICompatibleService::cleaned("<think>never closed"), "");
    }

    #[test]
    fn a_local_model_is_told_not_to_think() {
        let local = OpenAICompatibleService::local("http://127.0.0.1:1234/v1");
        assert!(local.reasoning_fields().is_empty());
        assert_eq!(local.extra["chat_template_kwargs"]["enable_thinking"], false);
    }
}
