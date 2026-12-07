//! Settings, remembered between runs in a JSON file. API keys are never kept here.

use std::path::Path;

use serde::{Deserialize, Serialize};

use crate::models::{ASR_MODELS, TRANSLATION_PRESETS};
use crate::translation::{ModelInfo, EFFORT_LEVELS, SERVICE_DEFAULT, THINKING_OFF};

/// (label, value) choices. The values are what the recognizer's hint and the prompt understand;
/// an empty source language means the recognizer works it out.
pub const SOURCE_LANGUAGES: &[(&str, &str)] = &[
    ("自动", ""),
    ("English", "English"),
    ("中文", "Chinese"),
    ("日本語", "Japanese"),
    ("한국어", "Korean"),
    ("Français", "French"),
    ("Deutsch", "German"),
    ("Español", "Spanish"),
    ("Русский", "Russian"),
];

pub const TARGET_LANGUAGES: &[(&str, &str)] = &[
    ("简体中文", "Simplified Chinese"),
    ("繁體中文", "Traditional Chinese"),
    ("English", "English"),
    ("日本語", "Japanese"),
    ("한국어", "Korean"),
    ("Français", "French"),
    ("Deutsch", "German"),
    ("Español", "Spanish"),
];

pub const UI_LANGUAGES: &[&str] = &["auto", "zh", "en"];
pub const AUDIO_SOURCES: &[&str] = &["mic", "computer", "both"];
pub const PROVIDERS: &[&str] = &["claude", "openai", "local"];
/// OpenAI's reasoning_effort, which compatible services follow to varying degrees. No service says
/// which values a model accepts, so all are on offer and a refusal is handled when it comes.
pub const OPENAI_THINKING: &[&str] = &[SERVICE_DEFAULT, THINKING_OFF, "minimal", "low", "medium", "high", "xhigh", "max"];
pub const FONT_SIZES: &[u32] = &[20, 24, 28, 34, 42];
/// The floating subtitles' background opacities on offer, as in the Mac app.
pub const OPACITIES: &[f64] = &[0.1, 0.3, 0.5, 0.65, 0.8, 1.0];
pub const COLORS: &[&str] = &["white", "yellow", "cyan", "green"];
pub const CUSTOM_MODEL: &str = "custom";

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct OverlaySettings {
    /// Whether the floating subtitles are shown.
    pub visible: bool,
    pub opacity: f64,
    pub font_size: u32,
    pub color: String,
    /// Position and size in physical pixels: x, y, width, height. None for the default.
    pub frame: Option<[f64; 4]>,
}

impl Default for OverlaySettings {
    fn default() -> Self {
        // Off until asked for, as on the Mac: it sits above everything else.
        OverlaySettings { visible: false, opacity: 0.65, font_size: 28, color: "white".into(), frame: None }
    }
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Settings {
    pub ui_language: String,
    pub source_language: String,
    pub target_language: String,
    pub asr_size: String,
    pub audio_source: String,
    /// None for the system's default microphone.
    pub mic_device: Option<String>,
    pub translate: bool,
    pub live_translate: bool,
    /// The original text above its translation, in the main window and the floating subtitles.
    pub show_source: bool,
    pub provider: String,
    pub claude_model: String,
    /// The list as last seen, so it is there before the service answers.
    pub claude_models: Vec<ModelInfo>,
    pub claude_thinking: String,
    pub openai_model: String,
    pub openai_base_url: String,
    pub openai_thinking: String,
    /// A preset id from `TRANSLATION_PRESETS`, or `CUSTOM_MODEL`.
    pub local_model: String,
    /// A GGUF file on this computer, or a URL to download one from.
    pub local_custom: String,
    /// Download from hf-mirror.com. None until chosen: then it follows the system's region.
    pub use_mirror: Option<bool>,
    /// Where models are kept. None for the default folder.
    pub models_dir: Option<String>,
    pub overlay: OverlaySettings,
}

impl Default for Settings {
    fn default() -> Self {
        Settings {
            ui_language: "auto".into(),
            source_language: String::new(),
            target_language: "Simplified Chinese".into(),
            asr_size: "1.7b".into(),
            audio_source: "mic".into(),
            mic_device: None,
            translate: true,
            live_translate: true,
            show_source: true,
            provider: "claude".into(),
            claude_model: String::new(),
            claude_models: Vec::new(),
            claude_thinking: THINKING_OFF.into(),
            openai_model: String::new(),
            openai_base_url: String::new(),
            openai_thinking: THINKING_OFF.into(),
            local_model: TRANSLATION_PRESETS[0].id.into(),
            local_custom: String::new(),
            use_mirror: None,
            models_dir: None,
            overlay: OverlaySettings::default(),
        }
    }
}

fn one_of(value: &mut String, allowed: &[&str], fallback: &str) {
    if !allowed.contains(&value.as_str()) {
        *value = fallback.to_string();
    }
}

impl Settings {
    /// The default for a system language such as "zh-CN" or "en-US".
    pub fn for_locale(locale: &str) -> Self {
        let mut settings = Settings::default();
        if !locale.to_lowercase().starts_with("zh") {
            settings.target_language = "English".into();
        }
        settings
    }

    /// Read saved settings, ignoring anything missing or invalid. A file that can't be read at all
    /// gives the defaults for this locale.
    pub fn load(path: &Path, locale: &str) -> Self {
        let defaults = Self::for_locale(locale);
        let Ok(bytes) = std::fs::read(path) else { return defaults };
        // Field by field, so one bad value does not lose the rest.
        let Ok(serde_json::Value::Object(saved)) = serde_json::from_slice::<serde_json::Value>(&bytes) else { return defaults };
        let mut merged = serde_json::to_value(&defaults).unwrap();
        for (key, value) in saved {
            if let Some(slot) = merged.get_mut(&key) {
                let previous = slot.clone();
                *slot = value;
                if serde_json::from_value::<Settings>(merged.clone()).is_err() {
                    merged[&key] = previous;
                }
            }
        }
        let mut settings: Settings = serde_json::from_value(merged).unwrap_or(defaults);
        settings.sanitize();
        settings
    }

    pub fn save(&self, path: &Path) -> std::io::Result<()> {
        if let Some(folder) = path.parent() {
            std::fs::create_dir_all(folder)?;
        }
        let temporary = path.with_extension("json.tmp");
        std::fs::write(&temporary, serde_json::to_vec_pretty(self)?)?;
        std::fs::rename(temporary, path)
    }

    /// Replace values that are not among the choices with the defaults.
    pub fn sanitize(&mut self) {
        let defaults = Settings::default();
        one_of(&mut self.ui_language, UI_LANGUAGES, "auto");
        let sources: Vec<&str> = SOURCE_LANGUAGES.iter().map(|(_, v)| *v).collect();
        one_of(&mut self.source_language, &sources, "");
        let targets: Vec<&str> = TARGET_LANGUAGES.iter().map(|(_, v)| *v).collect();
        one_of(&mut self.target_language, &targets, &defaults.target_language);
        let sizes: Vec<&str> = ASR_MODELS.iter().map(|m| m.id).collect();
        one_of(&mut self.asr_size, &sizes, &defaults.asr_size);
        one_of(&mut self.audio_source, AUDIO_SOURCES, "mic");
        one_of(&mut self.provider, PROVIDERS, "claude");
        let mut efforts = vec![THINKING_OFF];
        efforts.extend(EFFORT_LEVELS);
        one_of(&mut self.claude_thinking, &efforts, THINKING_OFF);
        one_of(&mut self.openai_thinking, OPENAI_THINKING, THINKING_OFF);
        let mut presets: Vec<&str> = TRANSLATION_PRESETS.iter().map(|p| p.id).collect();
        presets.push(CUSTOM_MODEL);
        one_of(&mut self.local_model, &presets, TRANSLATION_PRESETS[0].id);
        if self.mic_device.as_deref() == Some("") {
            self.mic_device = None;
        }
        if self.models_dir.as_deref().is_some_and(|d| d.trim().is_empty()) {
            self.models_dir = None;
        }
        let overlay = &mut self.overlay;
        overlay.opacity = if overlay.opacity.is_finite() { overlay.opacity.clamp(0.0, 1.0) } else { 0.65 };
        if !FONT_SIZES.contains(&overlay.font_size) {
            overlay.font_size = 28;
        }
        let mut color = std::mem::take(&mut overlay.color);
        one_of(&mut color, COLORS, "white");
        overlay.color = color;
        if overlay.frame.is_some_and(|f| f.iter().any(|n| !n.is_finite()) || f[2] < 100.0 || f[3] < 60.0) {
            overlay.frame = None;
        }
    }

    /// Whether downloads go through hf-mirror.com: as chosen, or by default in mainland China.
    pub fn mirror(&self, locale: &str) -> bool {
        self.use_mirror.unwrap_or_else(|| default_mirror(locale))
    }
}

/// hf-mirror.com by default where Hugging Face is hard to reach.
pub fn default_mirror(locale: &str) -> bool {
    let locale = locale.replace('_', "-").to_lowercase();
    locale == "zh-cn" || locale == "zh-hans-cn" || locale == "zh-hans" || locale == "zh"
}

#[cfg(test)]
mod tests {
    use super::*;

    fn temporary(name: &str) -> std::path::PathBuf {
        std::env::temp_dir().join(format!("livetrans-settings-{}-{name}", uuid::Uuid::new_v4()))
    }

    #[test]
    fn missing_or_broken_files_give_the_defaults() {
        assert_eq!(Settings::load(Path::new("/does/not/exist.json"), "zh-CN"), Settings::default());
        assert_eq!(Settings::load(Path::new("/does/not/exist.json"), "en-US").target_language, "English");
        let path = temporary("broken.json");
        std::fs::write(&path, "[1, 2").unwrap();
        assert_eq!(Settings::load(&path, "zh-CN"), Settings::default());
        std::fs::remove_file(path).unwrap();
    }

    #[test]
    fn settings_survive_a_round_trip() {
        let path = temporary("round.json");
        let mut settings = Settings {
            provider: "local".into(),
            local_model: CUSTOM_MODEL.into(),
            local_custom: r"C:\models\my.gguf".into(),
            ..Default::default()
        };
        settings.overlay.frame = Some([10.0, 20.0, 800.0, 230.0]);
        settings.claude_models = vec![ModelInfo::new("claude-haiku-5-5", "Claude Haiku 5.5")];
        settings.save(&path).unwrap();
        assert_eq!(Settings::load(&path, "en-US"), settings);
        std::fs::remove_file(path).unwrap();
    }

    #[test]
    fn invalid_values_are_replaced_one_by_one() {
        let path = temporary("invalid.json");
        std::fs::write(
            &path,
            r#"{"provider": "nonsense", "translate": "yes", "asr_size": "0.6b", "audio_source": "both",
                "show_source": false, "overlay": {"opacity": 7, "font_size": 13, "color": "pink"}, "unknown": 1}"#,
        )
        .unwrap();
        let settings = Settings::load(&path, "zh-CN");
        assert_eq!(settings.provider, "claude");
        assert!(settings.translate);
        assert_eq!(settings.asr_size, "0.6b");
        assert_eq!(settings.audio_source, "both");
        assert_eq!(settings.overlay.opacity, 1.0);
        assert_eq!(settings.overlay.font_size, 28);
        assert_eq!(settings.overlay.color, "white");
        assert!(!settings.show_source);
        std::fs::remove_file(path).unwrap();
    }

    #[test]
    fn the_mirror_is_on_by_default_only_in_mainland_china() {
        assert!(Settings::default().mirror("zh-CN"));
        assert!(Settings::default().mirror("zh_CN"));
        assert!(!Settings::default().mirror("zh-TW"));
        assert!(!Settings::default().mirror("en-US"));
        let chosen = Settings { use_mirror: Some(false), ..Settings::default() };
        assert!(!chosen.mirror("zh-CN"));
    }
}
