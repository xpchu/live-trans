//! How the floating subtitles are laid out: short sentences share a line. Follows
//! `ios/LiveTransCore/Sources/LiveTransCore/SubtitleLayout.swift` and the Python app's `livetrans/window_model.py`
//! (tag `python-final`).

use serde::{Deserialize, Serialize};

/// Short sentences share a line up to this many columns, where a CJK character takes two.
pub const SHORT_LINE_COLUMNS: usize = 40;

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct SubtitleRow {
    pub source: String,
    pub translation: String,
}

impl SubtitleRow {
    pub fn new(source: impl Into<String>, translation: impl Into<String>) -> Self {
        SubtitleRow { source: source.into(), translation: translation.into() }
    }
}

/// Whether a character takes two columns, as Chinese, Japanese and Korean ones do.
fn is_wide(c: char) -> bool {
    matches!(c as u32,
        0x1100..=0x115F | 0x2E80..=0x303E | 0x3041..=0x33FF | 0x3400..=0x4DBF | 0x4E00..=0x9FFF
        | 0xA000..=0xA4CF | 0xAC00..=0xD7A3 | 0xF900..=0xFAFF | 0xFE30..=0xFE4F | 0xFF00..=0xFF60
        | 0xFFE0..=0xFFE6 | 0x20000..=0x3FFFD)
}

pub fn columns(text: &str) -> usize {
    text.chars().map(|c| if is_wide(c) { 2 } else { 1 }).sum()
}

fn fits(first: &str, second: &str, limit: usize) -> bool {
    columns(first) + 1 + columns(second) <= limit
}

/// Chinese and Japanese run on without a space; other languages need one.
fn joined(first: &str, second: &str) -> String {
    match first.chars().last() {
        None => second.to_string(),
        Some(last) if is_wide(last) => format!("{first}{second}"),
        Some(_) => format!("{first} {second}"),
    }
}

fn merged_lines(text: &str, limit: usize) -> String {
    let mut lines: Vec<String> = Vec::new();
    for line in text.split('\n') {
        match lines.last_mut() {
            Some(previous) if fits(previous, line, limit) => *previous = joined(previous, line),
            _ => lines.push(line.to_string()),
        }
    }
    lines.join("\n")
}

/// Puts short neighbouring sentences on one line, as long as what is on screen still fits. While
/// translating, a sentence waits for its translation before it joins another, so that the lines do
/// not jump around when it arrives.
pub fn merge_short_rows(rows: &[SubtitleRow], limit: usize, translating: bool, show_source: bool) -> Vec<SubtitleRow> {
    let mut merged: Vec<SubtitleRow> = Vec::new();
    for row in rows {
        let translation = merged_lines(&row.translation, limit);
        if let Some(last) = merged.last_mut() {
            let sources_fit = !show_source || fits(&last.source, &row.source, limit);
            let translations_fit = if translating && !last.translation.is_empty() && !translation.is_empty() {
                let last_line = last.translation.split('\n').next_back().unwrap_or_default();
                let first_line = translation.split('\n').next().unwrap_or_default();
                fits(last_line, first_line, limit)
            } else {
                !translating
            };
            if sources_fit && translations_fit {
                let text = format!("{}\n{}", last.translation, translation).trim().to_string();
                *last = SubtitleRow::new(joined(&last.source, &row.source), merged_lines(&text, limit));
                continue;
            }
        }
        merged.push(SubtitleRow::new(row.source.clone(), translation));
    }
    merged
}

#[cfg(test)]
mod tests {
    use super::*;

    fn rows(pairs: &[(&str, &str)]) -> Vec<SubtitleRow> {
        pairs.iter().map(|(s, t)| SubtitleRow::new(*s, *t)).collect()
    }

    #[test]
    fn wide_characters_take_two_columns() {
        assert_eq!(columns("abc"), 3);
        assert_eq!(columns("你好"), 4);
        assert_eq!(columns("こんにちは"), 10);
    }

    #[test]
    fn short_translated_rows_share_a_line() {
        let merged = merge_short_rows(&rows(&[("Hi.", "你好。"), ("Thanks.", "谢谢。")]), 40, true, true);
        assert_eq!(merged, rows(&[("Hi. Thanks.", "你好。谢谢。")]));
    }

    #[test]
    fn a_row_waits_for_its_translation_before_joining() {
        assert_eq!(merge_short_rows(&rows(&[("Hi.", "你好。"), ("Thanks.", "")]), 40, true, true).len(), 2);
    }

    #[test]
    fn long_rows_stay_apart() {
        let long = "word ".repeat(8);
        assert_eq!(merge_short_rows(&rows(&[(&long, "甲"), (&long, "乙")]), 40, true, true).len(), 2);
        // Without the source on screen, only the translations need to fit.
        assert_eq!(merge_short_rows(&rows(&[(&long, "甲"), (&long, "乙")]), 40, true, false).len(), 1);
    }

    #[test]
    fn without_translation_sources_join_with_spaces() {
        assert_eq!(merge_short_rows(&rows(&[("One.", ""), ("Two.", "")]), 40, false, true), rows(&[("One. Two.", "")]));
    }
}
