//! Claude over HTTP: there is no official Anthropic SDK for Rust.

use std::collections::HashMap;
use std::sync::Mutex;

use async_trait::async_trait;
use serde_json::{json, Map, Value};

use super::{
    clean_lines, conversation, http_client, merge, request_timeout, send, HistoryItem, ModelInfo, Reply, TranslationError,
    TranslationService, EFFORT_LEVELS, THINKING_OFF,
};

pub struct ClaudeService {
    key: String,
    model: String,
    thinking: String,
    base: String,
    client: reqwest::Client,
    described: Mutex<HashMap<String, ModelInfo>>,
}

impl ClaudeService {
    pub const API_VERSION: &'static str = "2026-10-21";

    pub fn new(key: &str, model: &str, thinking: &str) -> Self {
        Self::with_base(key, model, thinking, "https://api.anthropic.com")
    }

    pub fn with_base(key: &str, model: &str, thinking: &str, base: &str) -> Self {
        ClaudeService {
            key: key.trim().to_string(),
            model: model.to_string(),
            thinking: thinking.to_string(),
            base: base.trim_end_matches('/').to_string(),
            client: http_client(),
            described: Mutex::new(HashMap::new()),
        }
    }

    fn request(&self, builder: reqwest::RequestBuilder) -> reqwest::RequestBuilder {
        builder.header("x-api-key", &self.key).header("anthropic-version", Self::API_VERSION)
    }

    pub fn describe(json: &Value) -> ModelInfo {
        let id = json["id"].as_str().unwrap_or_default();
        let mut info = ModelInfo::new(id, json["display_name"].as_str().unwrap_or(id));
        let capabilities = &json["capabilities"];
        let supported = |path: &[&str]| {
            let mut node = capabilities;
            for key in path {
                node = &node[*key];
            }
            node["supported"].as_bool().unwrap_or(false)
        };
        info.efforts = EFFORT_LEVELS.iter().filter(|level| supported(&["effort", level])).map(|l| l.to_string()).collect();
        info.adaptive = supported(&["thinking", "types", "adaptive"]);
        // Some models refuse "disabled" and turn thinking off with "between_tools" instead.
        info.thinking_off =
            ["disabled", "between_tools"].iter().find(|kind| supported(&["thinking", "types", kind])).map(|k| k.to_string());
        info
    }

    /// The closest thing to `choice` that this model supports: off or an effort.
    pub fn effective_thinking(model: &ModelInfo, choice: &str) -> String {
        if choice == THINKING_OFF && (model.thinking_off.is_some() || model.efforts.is_empty()) {
            return THINKING_OFF.to_string();
        }
        if model.efforts.iter().any(|e| e == choice) {
            return choice.to_string();
        }
        model.efforts.first().cloned().unwrap_or_else(|| THINKING_OFF.to_string())
    }

    /// The request fields that give this model the chosen amount of thinking.
    pub fn thinking_fields(model: Option<&ModelInfo>, choice: &str) -> Map<String, Value> {
        let mut fields = Map::new();
        let Some(model) = model else { return fields };
        let level = Self::effective_thinking(model, choice);
        if level == THINKING_OFF {
            if let Some(off) = &model.thinking_off {
                fields.insert("thinking".into(), json!({"type": off}));
            }
            if let Some(lowest) = model.efforts.first() {
                fields.insert("output_config".into(), json!({"effort": lowest}));
            }
        } else {
            if model.adaptive {
                fields.insert("thinking".into(), json!({"type": "adaptive"}));
            }
            fields.insert("output_config".into(), json!({"effort": level}));
        }
        fields
    }

    /// The cache marker goes on the newest finished translation, not on the new text, so partial
    /// requests read the cache without writing short-lived text into it.
    pub fn messages(text: &str, history: &[HistoryItem]) -> Vec<Value> {
        let mut messages = conversation(text, history);
        if !history.is_empty() {
            let index = messages.len() - 2;
            let translation = messages[index]["content"].as_str().unwrap_or_default().to_string();
            messages[index]["content"] = json!([{"type": "text", "text": translation, "cache_control": {"type": "ephemeral"}}]);
        }
        messages
    }

    /// Final text of a response. A fallback block marks a model switch mid-stream, so text before
    /// the last one is a discarded partial answer.
    pub fn extract_text(json: &Value) -> Result<String, TranslationError> {
        if json["stop_reason"].as_str() == Some("refusal") {
            return Err(TranslationError::Refused);
        }
        let mut parts: Vec<&str> = Vec::new();
        for block in json["content"].as_array().into_iter().flatten() {
            match block["type"].as_str() {
                Some("fallback") => parts.clear(),
                Some("text") => parts.push(block["text"].as_str().unwrap_or_default()),
                _ => {}
            }
        }
        Ok(clean_lines(&parts.concat()))
    }

    fn check(&self, reply: &Reply) -> Result<(), TranslationError> {
        match reply.status {
            200..=299 => Ok(()),
            401 | 403 => Err(TranslationError::BadKey),
            404 => Err(TranslationError::ModelNotFound(self.model.clone())),
            400 | 413 | 422 => Err(TranslationError::Rejected(reply.error_message())),
            _ => Err(TranslationError::Service(reply.error_message())),
        }
    }

    async fn model_info(&self) -> Result<Option<ModelInfo>, TranslationError> {
        if let Some(known) = self.described.lock().unwrap().get(&self.model) {
            return Ok(Some(known.clone()));
        }
        self.list_models().await?;
        Ok(self.described.lock().unwrap().get(&self.model).cloned())
    }
}

#[async_trait]
impl TranslationService for ClaudeService {
    async fn list_models(&self) -> Result<Vec<ModelInfo>, TranslationError> {
        if self.key.is_empty() {
            return Err(TranslationError::NotConfigured);
        }
        let url = format!("{}/v1/models?limit=100", self.base);
        let reply = send(self.request(self.client.get(url)).timeout(std::time::Duration::from_secs(20))).await?;
        self.check(&reply)?;
        let models: Vec<ModelInfo> = reply.json()["data"].as_array().into_iter().flatten().map(Self::describe).collect();
        let mut described = self.described.lock().unwrap();
        for model in &models {
            described.insert(model.id.clone(), model.clone());
        }
        Ok(models)
    }

    async fn translate(&self, system: &str, text: &str, history: &[HistoryItem], is_final: bool) -> Result<String, TranslationError> {
        if self.key.is_empty() || self.model.is_empty() {
            return Err(TranslationError::NotConfigured);
        }
        let mut body = Map::new();
        body.insert("model".into(), json!(self.model));
        body.insert("max_tokens".into(), json!(4096));
        body.insert("system".into(), json!(system));
        body.insert("messages".into(), Value::Array(Self::messages(text, history)));
        merge(&mut body, Self::thinking_fields(self.model_info().await?.as_ref(), &self.thinking));
        let request = self.request(self.client.post(format!("{}/v1/messages", self.base))).json(&body).timeout(request_timeout(is_final));
        let reply = send(request).await?;
        self.check(&reply)?;
        Self::extract_text(&reply.json())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn cache_marker_is_on_the_newest_finished_translation() {
        let messages = ClaudeService::messages("new", &[HistoryItem::new("a", "A"), HistoryItem::new("b", "B")]);
        assert_eq!(messages.len(), 5);
        assert_eq!(messages[1]["content"], "A");
        assert_eq!(messages[3]["content"][0]["text"], "B");
        assert_eq!(messages[3]["content"][0]["cache_control"]["type"], "ephemeral");
        assert_eq!(messages[4]["content"], "<transcript>\nnew\n</transcript>");
        assert_eq!(ClaudeService::messages("new", &[]).len(), 1);
    }

    #[test]
    fn thinking_is_turned_off_as_far_as_the_model_allows() {
        let model = ClaudeService::describe(&json!({
            "id": "m", "display_name": "M",
            "capabilities": {
                "effort": {"low": {"supported": false}, "medium": {"supported": true}, "high": {"supported": true}},
                "thinking": {"types": {"disabled": {"supported": false}, "between_tools": {"supported": true}}},
            },
        }));
        assert_eq!(model.name, "M");
        let fields = ClaudeService::thinking_fields(Some(&model), THINKING_OFF);
        assert_eq!(fields["thinking"]["type"], "between_tools");
        assert_eq!(fields["output_config"]["effort"], "medium");
        assert!(ClaudeService::thinking_fields(Some(&ModelInfo::new("plain", "plain")), "high").is_empty());
        assert!(ClaudeService::thinking_fields(None, "high").is_empty());
    }

    #[test]
    fn the_chosen_effort_is_used_or_the_nearest_the_model_has() {
        let model = ClaudeService::describe(&json!({
            "id": "m",
            "capabilities": {
                "effort": {"low": {"supported": true}, "high": {"supported": true}},
                "thinking": {"types": {"adaptive": {"supported": true}}},
            },
        }));
        assert_eq!(model.efforts, vec!["low", "high"]);
        assert_eq!(model.name, "m");
        let high = ClaudeService::thinking_fields(Some(&model), "high");
        assert_eq!(high["thinking"]["type"], "adaptive");
        assert_eq!(high["output_config"]["effort"], "high");
        // This model can't turn thinking off, so "off" means its lowest level.
        assert_eq!(ClaudeService::thinking_fields(Some(&model), THINKING_OFF)["output_config"]["effort"], "low");
        assert_eq!(ClaudeService::thinking_fields(Some(&model), "max")["output_config"]["effort"], "low");
    }

    #[test]
    fn only_text_after_the_last_fallback_counts() {
        let reply = json!({"content": [
            {"type": "text", "text": "discarded"}, {"type": "fallback"}, {"type": "thinking", "thinking": "hm"},
            {"type": "text", "text": " 第一句\n\n 第二句 "},
        ]});
        assert_eq!(ClaudeService::extract_text(&reply).unwrap(), "第一句\n第二句");
        assert_eq!(ClaudeService::extract_text(&json!({"stop_reason": "refusal"})), Err(TranslationError::Refused));
    }

    #[tokio::test]
    async fn claude_needs_a_key_and_a_model() {
        let no_key = ClaudeService::new("", "m", THINKING_OFF);
        assert_eq!(no_key.translate("", "", &[], true).await, Err(TranslationError::NotConfigured));
        let no_model = ClaudeService::new("k", "", THINKING_OFF);
        assert_eq!(no_model.translate("", "", &[], true).await, Err(TranslationError::NotConfigured));
    }
}
