//! Sessions: each has its subtitles, which are also the context for translating what comes next.
//!
//! The JSON on disk matches `ios/LiveTransCore/Sources/LiveTransCore/Sessions.swift` field for
//! field: uppercase UUIDs, and dates as seconds since 2001-01-01, as Swift's JSONEncoder writes them.

use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

use serde::{Deserialize, Deserializer, Serialize, Serializer};
use uuid::Uuid;

use crate::i18n::tr;
use crate::translation::{HistoryItem, MAX_HISTORY_SEGMENTS};

/// Seconds between 1970-01-01 and 2001-01-01, Apple's reference date.
const REFERENCE_DATE: f64 = 978_307_200.0;
const TITLE_LENGTH: usize = 24;

/// Now, in seconds since 2001-01-01.
pub fn now() -> f64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs_f64()).unwrap_or(0.0) - REFERENCE_DATE
}

pub fn unix_seconds(date: f64) -> f64 {
    date + REFERENCE_DATE
}

fn upper<S: Serializer>(id: &Uuid, serializer: S) -> Result<S::Ok, S::Error> {
    serializer.serialize_str(id.as_hyphenated().encode_upper(&mut Uuid::encode_buffer()))
}

fn parse_id<'de, D: Deserializer<'de>>(deserializer: D) -> Result<Uuid, D::Error> {
    let text = String::deserialize(deserializer)?;
    Uuid::parse_str(&text).map_err(serde::de::Error::custom)
}

/// Shown when translating failed, in the interface language. Never context for later translations.
pub fn untranslated_mark() -> &'static str {
    tr("[未翻译]")
}

fn is_untranslated_mark(text: &str) -> bool {
    matches!(text, "[未翻译]" | "[Not translated]" | "[not translated]")
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Subtitle {
    #[serde(serialize_with = "upper", deserialize_with = "parse_id")]
    pub id: Uuid,
    pub source: String,
    #[serde(default)]
    pub translation: String,
    #[serde(default)]
    pub translating: bool,
}

impl Subtitle {
    pub fn new(source: impl Into<String>, translation: impl Into<String>, translating: bool) -> Self {
        Subtitle { id: Uuid::new_v4(), source: source.into(), translation: translation.into(), translating }
    }
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Session {
    #[serde(serialize_with = "upper", deserialize_with = "parse_id")]
    pub id: Uuid,
    pub created_at: f64,
    pub updated_at: f64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub custom_title: Option<String>,
    #[serde(default)]
    pub subtitles: Vec<Subtitle>,
}

impl Default for Session {
    fn default() -> Self {
        Self::new()
    }
}

impl Session {
    pub fn new() -> Self {
        let created = now();
        Session { id: Uuid::new_v4(), created_at: created, updated_at: created, custom_title: None, subtitles: Vec::new() }
    }

    /// The name given to it, or else how it begins. None until there is anything to show.
    pub fn title(&self) -> Option<String> {
        if let Some(title) = self.custom_title.as_ref().filter(|t| !t.is_empty()) {
            return Some(title.clone());
        }
        let first = self.subtitles.first()?;
        let text = if first.translation.is_empty() { &first.source } else { &first.translation };
        let line = text.lines().next().unwrap_or_default();
        Some(if line.chars().count() > TITLE_LENGTH {
            format!("{}…", line.chars().take(TITLE_LENGTH).collect::<String>())
        } else {
            line.to_string()
        })
    }

    pub fn all_text(&self) -> String {
        self.subtitles
            .iter()
            .map(|s| if s.translation.is_empty() { s.source.clone() } else { format!("{}\n{}", s.source, s.translation) })
            .collect::<Vec<_>>()
            .join("\n\n")
    }

    /// Earlier subtitles as translation context. Merged sentences share one translation, kept on
    /// the last of them, so sources add up until a row has a translation.
    pub fn context_history(&self) -> Vec<HistoryItem> {
        let mut items = Vec::new();
        let mut sources: Vec<&str> = Vec::new();
        for subtitle in &self.subtitles {
            sources.push(&subtitle.source);
            if subtitle.translation.is_empty() || subtitle.translating || is_untranslated_mark(&subtitle.translation) {
                if is_untranslated_mark(&subtitle.translation) {
                    sources.clear();
                }
                continue;
            }
            items.push(HistoryItem::new(sources.join(" "), subtitle.translation.clone()));
            sources.clear();
        }
        let keep = MAX_HISTORY_SEGMENTS - 1;
        if items.len() > keep {
            items.drain(..items.len() - keep);
        }
        items
    }
}

/// One file per session, so saving a long list of sessions never rewrites all of them.
#[derive(Debug, Clone)]
pub struct SessionStore {
    directory: PathBuf,
}

impl SessionStore {
    pub fn new(directory: impl Into<PathBuf>) -> Self {
        let directory = directory.into();
        let _ = std::fs::create_dir_all(&directory);
        SessionStore { directory }
    }

    pub fn directory(&self) -> &Path {
        &self.directory
    }

    fn file(&self, id: Uuid) -> PathBuf {
        self.directory.join(format!("{}.json", id.as_hyphenated().encode_upper(&mut Uuid::encode_buffer())))
    }

    /// Newest first. A file that can't be read is left alone rather than deleted. Translations
    /// that were on their way when the app last ended are never coming.
    pub fn load(&self) -> Vec<Session> {
        let Ok(entries) = std::fs::read_dir(&self.directory) else { return Vec::new() };
        let mut sessions: Vec<Session> = entries
            .flatten()
            .map(|entry| entry.path())
            .filter(|path| path.extension().is_some_and(|e| e == "json"))
            .filter_map(|path| serde_json::from_slice::<Session>(&std::fs::read(path).ok()?).ok())
            .map(|mut session| {
                session.subtitles.iter_mut().for_each(|s| s.translating = false);
                session
            })
            .collect();
        sessions.sort_by(|a, b| b.updated_at.total_cmp(&a.updated_at));
        sessions
    }

    /// Written to a temporary file first, so a crash never leaves half a session.
    pub fn save(&self, session: &Session) -> std::io::Result<()> {
        let path = self.file(session.id);
        let temporary = path.with_extension("json.tmp");
        std::fs::write(&temporary, serde_json::to_vec(session)?)?;
        std::fs::rename(&temporary, &path)
    }

    pub fn delete(&self, id: Uuid) {
        let _ = std::fs::remove_file(self.file(id));
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn session(rows: &[(&str, &str)]) -> Session {
        let mut session = Session::new();
        session.subtitles = rows.iter().map(|(s, t)| Subtitle::new(*s, *t, false)).collect();
        session
    }

    #[test]
    fn the_title_comes_from_the_first_subtitle() {
        assert_eq!(Session::new().title(), None);
        assert_eq!(session(&[("Hello", "你好")]).title().unwrap(), "你好");
        assert_eq!(session(&[("Hello", "")]).title().unwrap(), "Hello");
        assert_eq!(session(&[("x", "第一行\n第二行")]).title().unwrap(), "第一行");
        let long = "长".repeat(30);
        assert_eq!(session(&[("x", &long)]).title().unwrap(), format!("{}…", "长".repeat(24)));
        let mut named = session(&[("Hello", "你好")]);
        named.custom_title = Some("周会".into());
        assert_eq!(named.title().unwrap(), "周会");
        named.custom_title = Some(String::new());
        assert_eq!(named.title().unwrap(), "你好");
    }

    #[test]
    fn context_adds_up_merged_sentences_and_skips_unfinished_ones() {
        let mut s = session(&[("one", ""), ("two", "一二"), ("three", "三"), ("bad", "[未翻译]"), ("four", "四"), ("five", "")]);
        s.subtitles.push(Subtitle::new("waiting", "临时", true));
        assert_eq!(
            s.context_history(),
            vec![HistoryItem::new("one two", "一二"), HistoryItem::new("three", "三"), HistoryItem::new("four", "四")]
        );
    }

    #[test]
    fn context_is_limited() {
        let rows: Vec<(String, String)> = (0..80).map(|i| (format!("s{i}"), format!("t{i}"))).collect();
        let refs: Vec<(&str, &str)> = rows.iter().map(|(a, b)| (a.as_str(), b.as_str())).collect();
        let history = session(&refs).context_history();
        assert_eq!(history.len(), MAX_HISTORY_SEGMENTS - 1);
        assert_eq!(history.last().unwrap(), &HistoryItem::new("s79", "t79"));
    }

    #[test]
    fn sessions_are_saved_loaded_newest_first_and_deleted() {
        let directory = std::env::temp_dir().join(format!("livetrans-test-{}", Uuid::new_v4()));
        let store = SessionStore::new(&directory);
        let mut old = session(&[("a", "A")]);
        old.updated_at = 100.0;
        let mut new = session(&[("b", "B")]);
        new.subtitles[0].translating = true;
        new.updated_at = 200.0;
        store.save(&old).unwrap();
        store.save(&new).unwrap();
        std::fs::write(directory.join("broken.json"), "not json").unwrap();
        let loaded = store.load();
        assert_eq!(loaded.iter().map(|s| s.id).collect::<Vec<_>>(), vec![new.id, old.id]);
        assert!(!loaded[0].subtitles[0].translating);
        store.delete(new.id);
        assert_eq!(store.load().iter().map(|s| s.id).collect::<Vec<_>>(), vec![old.id]);
        assert!(directory.join("broken.json").exists());
        std::fs::remove_dir_all(directory).unwrap();
    }

    #[test]
    fn reads_what_the_swift_app_writes() {
        // As Swift's JSONEncoder writes a Session: uppercase UUIDs, dates since 2001, no nil title.
        let json = r#"{"id":"E621E1F8-C36C-495A-93FC-0C247A3E6E5F","createdAt":786000000.5,"updatedAt":786000100,
            "subtitles":[{"id":"0D2E5A6C-1B7A-4E0C-9E8F-3C4D5E6F7A8B","source":"Hello","translation":"你好","translating":false}]}"#;
        let session: Session = serde_json::from_str(json).unwrap();
        assert_eq!(session.title().unwrap(), "你好");
        assert_eq!(session.custom_title, None);
        let written = serde_json::to_string(&session).unwrap();
        assert!(written.contains(r#""id":"E621E1F8-C36C-495A-93FC-0C247A3E6E5F""#));
        assert!(written.contains(r#""createdAt":786000000.5"#));
        assert!(!written.contains("customTitle"));
        assert!((unix_seconds(now()) - SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_secs_f64()).abs() < 1.0);
    }
}
