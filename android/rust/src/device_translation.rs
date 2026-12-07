//! "本机翻译（离线）": translation on the phone with Google ML Kit, which Kotlin runs. The
//! translator in the core still decides what is translated when; only the service is on the device.
//!
//! In the settings this is the provider "local", which on the desktop is a local llama.cpp model:
//! both mean "nothing leaves this machine", and the core's settings accept no other value.

use std::sync::Weak;

use async_trait::async_trait;
use livetrans_core::translation::{HistoryItem, ModelInfo, TranslationError, TranslationService, NOTHING_TO_TRANSLATE};

use crate::engine::Engine;

/// ML Kit's code for a language the recognizer names (its answer, or the source-language setting).
pub fn source_code(language: &str) -> Option<&'static str> {
    Some(match language {
        "Chinese" | "Cantonese" => "zh",
        "English" => "en",
        "Japanese" => "ja",
        "Korean" => "ko",
        "French" => "fr",
        "German" => "de",
        "Spanish" => "es",
        "Russian" => "ru",
        "Italian" => "it",
        "Portuguese" => "pt",
        "Arabic" => "ar",
        "Thai" => "th",
        "Vietnamese" => "vi",
        "Indonesian" => "id",
        "Malay" => "ms",
        "Turkish" => "tr",
        "Hindi" => "hi",
        "Dutch" => "nl",
        "Swedish" => "sv",
        "Danish" => "da",
        "Finnish" => "fi",
        "Polish" => "pl",
        "Czech" => "cs",
        "Greek" => "el",
        "Hungarian" => "hu",
        "Romanian" => "ro",
        "Persian" => "fa",
        "Filipino" => "tl",
        _ => return None,
    })
}

/// ML Kit's code for a target language from the settings. ML Kit has one Chinese, in simplified
/// characters.
pub fn target_code(language: &str) -> Option<&'static str> {
    match language {
        "Simplified Chinese" | "Traditional Chinese" => Some("zh"),
        other => source_code(other),
    }
}

pub struct DeviceTranslation {
    engine: Weak<Engine>,
    source: String,
    target: String,
}

impl DeviceTranslation {
    pub fn new(engine: Weak<Engine>, source: &str, target: &str) -> Self {
        DeviceTranslation { engine, source: source.to_string(), target: target.to_string() }
    }
}

#[async_trait]
impl TranslationService for DeviceTranslation {
    async fn translate(&self, _system: &str, text: &str, _history: &[HistoryItem], _is_final: bool) -> Result<String, TranslationError> {
        let engine = self.engine.upgrade().ok_or_else(|| TranslationError::Service("the app is closing".into()))?;
        let source = if self.source.is_empty() { engine.heard_language() } else { self.source.clone() };
        let target = target_code(&self.target).ok_or_else(|| TranslationError::Rejected(format!("ML Kit cannot translate into {}", self.target)))?;
        let source = source_code(&source).ok_or_else(|| TranslationError::Rejected(format!("ML Kit cannot translate from {source}")))?;
        if source == target {
            // Already in the language asked for: shown once, as the original.
            return Ok(NOTHING_TO_TRANSLATE.to_string());
        }
        engine.translate_on_device(text, source, target).await.map_err(TranslationError::Service)
    }

    async fn list_models(&self) -> Result<Vec<ModelInfo>, TranslationError> {
        Ok(Vec::new())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn every_setting_has_a_code() {
        for (_, value) in livetrans_core::settings::TARGET_LANGUAGES {
            assert!(target_code(value).is_some(), "{value}");
        }
        for (_, value) in livetrans_core::settings::SOURCE_LANGUAGES.iter().filter(|(_, v)| !v.is_empty()) {
            assert!(source_code(value).is_some(), "{value}");
        }
    }
}
