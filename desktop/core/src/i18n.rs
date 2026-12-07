//! The interface language. As in the Python app, the Chinese text in the code doubles as the key
//! to its English translation, and the interface follows the system language unless chosen.

use std::collections::HashMap;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::LazyLock;

static ENGLISH_ON: AtomicBool = AtomicBool::new(false);

/// `choice` is "zh", "en", or "auto" to follow `system_locale`, such as "zh-CN" or "en-US".
pub fn set_language(choice: &str, system_locale: &str) {
    let english = match choice {
        "zh" => false,
        "en" => true,
        _ => !system_locale.to_lowercase().starts_with("zh"),
    };
    ENGLISH_ON.store(english, Ordering::Relaxed);
}

pub fn is_english() -> bool {
    ENGLISH_ON.load(Ordering::Relaxed)
}

static TABLE: LazyLock<HashMap<&'static str, &'static str>> = LazyLock::new(|| ENGLISH.iter().copied().collect());

/// `text` in the interface language.
pub fn tr(text: &'static str) -> &'static str {
    if is_english() {
        TABLE.get(text).copied().unwrap_or(text)
    } else {
        text
    }
}

/// `text` in the interface language, with each `{name}` filled in.
pub fn trf(text: &'static str, values: &[(&str, &str)]) -> String {
    let mut result = tr(text).to_string();
    for (name, value) in values {
        result = result.replace(&format!("{{{name}}}"), value);
    }
    result
}

/// Every string, for the web pages of the interface: Chinese key to the text to show.
pub fn ui_strings() -> HashMap<&'static str, &'static str> {
    ENGLISH.iter().map(|(zh, en)| (*zh, if is_english() { *en } else { *zh })).collect()
}

include!("i18n_table.rs");

#[cfg(test)]
mod tests {
    use super::*;

    fn placeholders(text: &str) -> Vec<String> {
        let mut found: Vec<String> =
            text.split('{').skip(1).filter_map(|part| part.split_once('}').map(|(name, _)| name.to_string())).collect();
        found.sort();
        found
    }

    #[test]
    fn every_translation_keeps_its_placeholders_and_keys_are_unique() {
        let mut seen = std::collections::HashSet::new();
        for (zh, en) in ENGLISH {
            assert!(seen.insert(zh), "twice: {zh}");
            assert_eq!(placeholders(zh), placeholders(en), "{zh}");
            assert!(!en.is_empty(), "{zh}");
        }
    }

    /// Every Chinese string the code shows has an English translation.
    #[test]
    fn every_string_in_the_code_is_translated() {
        let sources = [
            include_str!("translation/mod.rs"),
            include_str!("download.rs"),
            include_str!("models.rs"),
            include_str!("sessions.rs"),
            include_str!("../../app/src/main.rs"),
            include_str!("../../app/src/engine.rs"),
            include_str!("../../app/src/audio_input.rs"),
            include_str!("../../app/src/servers.rs"),
            include_str!("../../app/src/keys.rs"),
            include_str!("../../app/ui/common.js"),
            include_str!("../../app/ui/main.js"),
            include_str!("../../app/ui/settings.js"),
            include_str!("../../app/ui/overlay.js"),
            include_str!("../../app/ui/index.html"),
            include_str!("../../app/ui/settings.html"),
            include_str!("../../app/ui/overlay.html"),
        ];
        let chinese = regex::Regex::new(r#"\b(?:tr|trf|t|tf)\(\s*["'`]([^"'`]*[\p{Han}][^"'`]*)["'`]"#).unwrap();
        let attribute = regex::Regex::new(r#"data-t(?:-title|-placeholder)?="([^"]+)""#).unwrap();
        let mut missing = Vec::new();
        for source in sources {
            let found = chinese.captures_iter(source).chain(attribute.captures_iter(source));
            for capture in found {
                let text = capture[1].replace("\\n", "\n");
                if !TABLE.contains_key(text.as_str()) {
                    missing.push(text);
                }
            }
        }
        missing.sort();
        missing.dedup();
        assert!(missing.is_empty(), "no English for: {missing:#?}");
    }

    #[test]
    fn the_language_follows_the_system_unless_chosen() {
        set_language("auto", "en-US");
        assert_eq!(tr("翻译"), "Translation");
        assert_eq!(trf("找不到模型：{model}", &[("model", "m")]), "Model not found: m");
        set_language("auto", "zh-Hans-CN");
        assert_eq!(tr("翻译"), "翻译");
        set_language("en", "zh-CN");
        assert!(is_english());
        set_language("zh", "en-US");
        assert!(!is_english());
    }
}
