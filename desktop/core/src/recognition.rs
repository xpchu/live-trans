//! From blocks of audio to sentences: voice detection, a streaming window over a recognizer that
//! only transcribes whole clips, and grouping the text into sentences worth translating.
//!
//! Follows `ios/LiveTransCore/Sources/LiveTransCore/Recognition.swift`, and the Python app's
//! `livetrans/asr.py`, `asr_llama.py` and `segmenter.py` (tag `python-final`).

use std::collections::VecDeque;
use std::sync::{Arc, LazyLock};

use regex::Regex;

use crate::{BoxError, SAMPLE_RATE};

/// A longer utterance is transcribed in pieces of this length. Qwen3-ASR handles 30 s well.
pub const MAX_WINDOW_SECONDS: usize = 30;
/// About 0.3 s, since the voice detector reports speech slightly late.
pub const PREROLL_BLOCKS: usize = 10;
pub const ANSWER_MARKER: &str = "<asr_text>";
const CUT_LOOKBACK_SECONDS: usize = 2; // how far back from the end of a full window to look for a pause
const CUT_FRAME_SAMPLES: usize = SAMPLE_RATE / 50; // 20 ms
const CUT_QUIET_RATIO: f32 = 0.5; // a frame is quiet at this fraction of the window's median level
const CUT_MIN_PAUSE_SAMPLES: usize = SAMPLE_RATE * 120 / 1000; // shorter dips are usually a consonant

/// The recognizer: audio in, text out. Errors end listening.
pub type Transcribe<'a> = dyn FnMut(&[f32]) -> Result<String, BoxError> + 'a;
/// Seconds from any fixed point, to measure how long a transcription took.
pub type Clock = Arc<dyn Fn() -> f64 + Send + Sync>;

pub fn monotonic_clock() -> Clock {
    let start = std::time::Instant::now();
    Arc::new(move || start.elapsed().as_secs_f64())
}

fn is_latin_word_char(c: char) -> bool {
    c.is_ascii_alphanumeric()
}

/// The transcript from a reply like `language English<asr_text>Hello.`
pub fn parse_answer(content: &str) -> String {
    match content.split_once(ANSWER_MARKER) {
        Some((_, text)) => text.trim().to_string(),
        None => String::new(),
    }
}

/// The longest common start of two transcripts, not ending partway through a word.
pub fn agreed_prefix(a: &str, b: &str) -> String {
    let left: Vec<char> = a.chars().collect();
    let right: Vec<char> = b.chars().collect();
    let mut end = left.iter().zip(&right).take_while(|(x, y)| x == y).count();
    let in_word = |text: &[char], index: usize| index < text.len() && is_latin_word_char(text[index]);
    if end > 0 && is_latin_word_char(left[end - 1]) && (in_word(&left, end) || in_word(&right, end)) {
        while end > 0 && is_latin_word_char(left[end - 1]) {
            end -= 1;
        }
    }
    left[..end].iter().collect()
}

/// The part of `text` not yet covered by `emitted`. The recognizer may rewrite earlier words, so
/// `emitted` is not always a prefix of `text`. Then cut at the same length, moved forward to a
/// word boundary so that a Latin word is not split in two.
pub fn new_text_after(emitted: &str, text: &str) -> String {
    if let Some(rest) = text.strip_prefix(emitted) {
        return rest.to_string();
    }
    if emitted.chars().next() != text.chars().next() {
        return String::new();
    }
    let characters: Vec<char> = text.chars().collect();
    let mut cut = emitted.chars().count();
    while cut < characters.len() && is_latin_word_char(characters[cut]) {
        cut += 1;
    }
    characters.get(cut..).map(|rest| rest.iter().collect()).unwrap_or_default()
}

fn frame_levels(samples: &[f32], frame: usize, hop: usize) -> Vec<f32> {
    if samples.len() < frame {
        return Vec::new();
    }
    (0..=samples.len() - frame)
        .step_by(hop)
        .map(|start| {
            let total: f32 = samples[start..start + frame].iter().map(|s| s * s).sum();
            (total / frame as f32).sqrt()
        })
        .collect()
}

fn median(values: &[f32]) -> f32 {
    let mut sorted = values.to_vec();
    sorted.sort_by(f32::total_cmp);
    let middle = sorted.len() / 2;
    if sorted.len().is_multiple_of(2) {
        (sorted[middle - 1] + sorted[middle]) / 2.0
    } else {
        sorted[middle]
    }
}

/// Where to end a full window: the middle of the quietest pause near its end, or its end if there
/// is none. Ties go to the latest pause, which carries over less audio.
pub fn quiet_cut(audio: &[f32]) -> usize {
    let frame = CUT_FRAME_SAMPLES;
    let hop = frame / 2;
    let search_start = audio.len().saturating_sub(CUT_LOOKBACK_SECONDS * SAMPLE_RATE);
    if audio.len() - search_start < frame {
        return audio.len();
    }
    let middle = median(&frame_levels(audio, frame, hop));
    if middle <= 1e-8 {
        return audio.len();
    }
    let levels = frame_levels(&audio[search_start..], frame, hop);
    let min_frames = CUT_MIN_PAUSE_SAMPLES.div_ceil(hop);
    let mut best: Option<(f32, usize, usize)> = None; // mean level, first frame, one past the last
    let mut start: Option<usize> = None;
    for index in 0..=levels.len() {
        if index < levels.len() && levels[index] <= middle * CUT_QUIET_RATIO {
            start.get_or_insert(index);
        } else if let Some(first) = start.take() {
            if index - first >= min_frames {
                let level = levels[first..index].iter().sum::<f32>() / (index - first) as f32;
                if best.is_none_or(|(lowest, _, _)| level <= lowest) {
                    best = Some((level, first, index));
                }
            }
        }
    }
    match best {
        None => audio.len(),
        Some((_, first, end)) => search_start + (first * hop + (end - 1) * hop + frame) / 2,
    }
}

/// Makes a recognizer that only transcribes whole clips look like a streaming one: the current
/// utterance is sent again as it grows, and text counts as stable once two results agree on it.
pub struct UtteranceWindow {
    chunk_samples: usize,
    max_window_samples: usize,
    clock: Clock,
    window: Vec<f32>,
    pub next_decode_at: usize,
    committed: String, // text of earlier windows of a very long utterance
    window_text: String,
    stable_window_text: String,
}

impl UtteranceWindow {
    pub fn new(chunk_seconds: f64, max_window_seconds: usize, clock: Clock) -> Self {
        let chunk_samples = (chunk_seconds * SAMPLE_RATE as f64) as usize;
        UtteranceWindow {
            chunk_samples,
            max_window_samples: max_window_seconds * SAMPLE_RATE,
            clock,
            window: Vec::new(),
            next_decode_at: chunk_samples,
            committed: String::new(),
            window_text: String::new(),
            stable_window_text: String::new(),
        }
    }

    fn joined(&self, later: &str) -> String {
        match later.chars().next() {
            Some(first) if !self.committed.is_empty() && first.is_ascii() => format!("{} {later}", self.committed),
            _ => format!("{}{later}", self.committed),
        }
    }

    /// The best guess so far.
    pub fn text(&self) -> String {
        self.joined(&self.window_text)
    }

    /// The part that will not change any more.
    pub fn stable_text(&self) -> String {
        self.joined(&self.stable_window_text)
    }

    pub fn samples_in_window(&self) -> usize {
        self.window.len()
    }

    pub fn committed(&self) -> &str {
        &self.committed
    }

    /// With `decoding` off, the audio only waits for `finish`, unless the window is full.
    pub fn feed(&mut self, block: &[f32], decoding: bool, transcribe: &mut Transcribe) -> Result<(), BoxError> {
        self.window.extend_from_slice(block);
        if self.window.len() >= self.max_window_samples {
            self.close_window(transcribe)
        } else if decoding && self.window.len() >= self.next_decode_at {
            self.decode(transcribe)
        } else {
            Ok(())
        }
    }

    /// Commit the window up to a pause, and start the next one with what follows it.
    fn close_window(&mut self, transcribe: &mut Transcribe) -> Result<(), BoxError> {
        let audio = std::mem::take(&mut self.window);
        let cut = quiet_cut(&audio);
        self.window = audio[..cut].to_vec();
        self.decode(transcribe)?;
        self.committed = self.text();
        self.window = audio[cut..].to_vec();
        self.window_text.clear();
        self.stable_window_text.clear();
        self.next_decode_at = self.window.len() + self.chunk_samples;
        Ok(())
    }

    fn decode(&mut self, transcribe: &mut Transcribe) -> Result<(), BoxError> {
        let started = (self.clock)();
        let new_text = transcribe(&self.window)?;
        let agreed = agreed_prefix(&self.window_text, &new_text);
        if agreed.chars().count() > self.stable_window_text.chars().count() {
            self.stable_window_text = agreed;
        }
        self.window_text = new_text;
        // On a slow machine, decode less often rather than fall further and further behind.
        let elapsed = (((self.clock)() - started) * SAMPLE_RATE as f64).max(0.0) as usize;
        self.next_decode_at = self.window.len() + self.chunk_samples.max(2 * elapsed);
        Ok(())
    }

    pub fn finish(&mut self, transcribe: &mut Transcribe) -> Result<String, BoxError> {
        if !self.window.is_empty() {
            self.decode(transcribe)?;
        }
        Ok(self.text())
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum VoiceEvent {
    Start,
    End,
}

/// Says when speech starts and ends, given the speech probability of each block.
#[derive(Debug, Clone)]
pub struct VoiceDetector {
    min_silence_samples: usize,
    speaking: bool,
    samples: usize,
    silence_started: Option<usize>,
}

impl VoiceDetector {
    pub const THRESHOLD: f32 = 0.5;
    /// Lower, so that speech doesn't flicker on and off.
    pub const END_THRESHOLD: f32 = Self::THRESHOLD - 0.15;

    pub fn new(min_silence_ms: usize) -> Self {
        VoiceDetector { min_silence_samples: SAMPLE_RATE * min_silence_ms / 1000, speaking: false, samples: 0, silence_started: None }
    }

    pub fn reset(&mut self) {
        self.speaking = false;
        self.samples = 0;
        self.silence_started = None;
    }

    pub fn update(&mut self, probability: f32, block_length: usize) -> Option<VoiceEvent> {
        self.samples += block_length;
        if probability >= Self::THRESHOLD {
            self.silence_started = None;
            if !self.speaking {
                self.speaking = true;
                return Some(VoiceEvent::Start);
            }
        } else if probability < Self::END_THRESHOLD && self.speaking {
            let started = *self.silence_started.get_or_insert(self.samples);
            if self.samples - started >= self.min_silence_samples {
                self.speaking = false;
                self.silence_started = None;
                return Some(VoiceEvent::End);
            }
        }
        None
    }
}

impl Default for VoiceDetector {
    fn default() -> Self {
        Self::new(500)
    }
}

// Sentence end: CJK punctuation anywhere, Latin punctuation only before whitespace or the end of
// the text, so "3.5" and "example.com" stay in one piece.
static SENTENCE_END: LazyLock<Regex> = LazyLock::new(|| Regex::new(r#"[。！？…]+["'”’）)]*\s*|[.!?]+["'”’)]*(?:\s+|$)"#).unwrap());

fn has_words(text: &str) -> bool {
    text.chars().any(char::is_alphanumeric)
}

/// Groups the text committed by the recognizer into units worth translating.
#[derive(Debug, Clone)]
pub struct Segmenter {
    pub pending: String,
    max_bytes: usize,
}

impl Default for Segmenter {
    fn default() -> Self {
        Self::new(150)
    }
}

impl Segmenter {
    /// Measured in UTF-8 bytes so the limit is about 50 CJK or 150 Latin characters, which is a
    /// similar amount of speech.
    pub fn new(max_bytes: usize) -> Self {
        Segmenter { pending: String::new(), max_bytes }
    }

    /// Append committed text; return the segments that are now complete.
    pub fn add(&mut self, text: &str) -> Vec<String> {
        if text.is_empty() {
            return Vec::new();
        }
        self.pending.push_str(text);
        let mut segments = Vec::new();
        let mut start = 0;
        for found in SENTENCE_END.find_iter(&self.pending) {
            segments.push(self.pending[start..found.end()].trim().to_string());
            start = found.end();
        }
        self.pending = self.pending[start..].to_string();
        if self.pending.len() > self.max_bytes {
            segments.push(self.pending.trim().to_string());
            self.pending.clear();
        }
        segments.retain(|segment| has_words(segment));
        segments
    }

    /// Return whatever is pending as a final segment, if anything.
    pub fn flush(&mut self) -> Vec<String> {
        let text = self.pending.trim().to_string();
        self.pending.clear();
        if has_words(&text) {
            vec![text]
        } else {
            Vec::new()
        }
    }
}

#[derive(Debug, Clone, Default, PartialEq)]
pub struct Update {
    /// Complete sentences, ready to translate.
    pub finished: Vec<String>,
    /// The sentence in progress; it may still change.
    pub live: String,
}

/// Voice detection, the current utterance and its sentences, fed one block at a time.
pub struct SpeechPipeline {
    chunk_seconds: f64,
    max_window_seconds: usize,
    clock: Clock,
    detector: VoiceDetector,
    segmenter: Segmenter,
    preroll: VecDeque<Vec<f32>>,
    utterance: Option<UtteranceWindow>,
    emitted: String,
}

impl SpeechPipeline {
    pub fn new(chunk_seconds: f64, clock: Clock) -> Self {
        SpeechPipeline {
            chunk_seconds,
            max_window_seconds: MAX_WINDOW_SECONDS,
            clock,
            detector: VoiceDetector::default(),
            segmenter: Segmenter::default(),
            preroll: VecDeque::new(),
            utterance: None,
            emitted: String::new(),
        }
    }

    pub fn with_max_window_seconds(mut self, seconds: usize) -> Self {
        self.max_window_seconds = seconds;
        self
    }

    pub fn is_speaking(&self) -> bool {
        self.utterance.is_some()
    }

    /// Feed one block and its speech probability. Turn off `decoding` to catch up on audio without
    /// showing every step along the way.
    pub fn push(&mut self, block: &[f32], probability: f32, decoding: bool, transcribe: &mut Transcribe) -> Result<Update, BoxError> {
        let event = self.detector.update(probability, block.len());
        let mut audio = block.to_vec();
        if self.utterance.is_none() {
            self.preroll.push_back(block.to_vec());
            if self.preroll.len() > PREROLL_BLOCKS {
                self.preroll.pop_front();
            }
            if event != Some(VoiceEvent::Start) {
                return Ok(Update::default());
            }
            self.utterance = Some(UtteranceWindow::new(self.chunk_seconds, self.max_window_seconds, self.clock.clone()));
            self.emitted.clear();
            audio = self.preroll.drain(..).flatten().collect();
        }
        let current = self.utterance.as_mut().expect("an utterance is in progress");
        current.feed(&audio, decoding, transcribe)?;
        let mut update = Update::default();
        if event == Some(VoiceEvent::End) {
            let text = current.finish(transcribe)?;
            update.finished = self.segmenter.add(&new_text_after(&self.emitted, &text));
            update.finished.extend(self.segmenter.flush());
            self.utterance = None;
            return Ok(update);
        }
        let stable = new_text_after(&self.emitted, &current.stable_text());
        self.emitted.push_str(&stable);
        update.finished = self.segmenter.add(&stable);
        let interim = new_text_after(&self.emitted, &current.text());
        update.live = format!("{}{interim}", self.segmenter.pending).trim().to_string();
        Ok(update)
    }

    /// Stop listening: return what was still being said.
    pub fn close(&mut self, transcribe: &mut Transcribe) -> Result<Vec<String>, BoxError> {
        let mut finished = Vec::new();
        if let Some(mut current) = self.utterance.take() {
            let text = current.finish(transcribe)?;
            finished = self.segmenter.add(&new_text_after(&self.emitted, &text));
        }
        finished.extend(self.segmenter.flush());
        self.detector.reset();
        self.preroll.clear();
        Ok(finished)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::cell::RefCell;
    use std::rc::Rc;

    #[test]
    fn parse_answer_reads_after_the_marker() {
        assert_eq!(parse_answer("language English<asr_text>Hello there."), "Hello there.");
        assert_eq!(parse_answer("language None<asr_text>"), "");
        assert_eq!(parse_answer("no marker"), "");
    }

    #[test]
    fn agreed_prefix_does_not_end_inside_a_word() {
        assert_eq!(agreed_prefix("the cat sat", "the car sat"), "the ");
        assert_eq!(agreed_prefix("the cat", "the cat sat"), "the cat");
        assert_eq!(agreed_prefix("今天天气", "今天天汽"), "今天天");
        assert_eq!(agreed_prefix("", "anything"), "");
    }

    #[test]
    fn new_text_after_handles_appends_and_rewrites() {
        assert_eq!(new_text_after("Hello", "Hello world"), " world");
        assert_eq!(new_text_after("the cat sat", "the car sits down"), " down");
        assert_eq!(new_text_after("今天天汽", "今天天气很好"), "很好");
        assert_eq!(new_text_after("abc", "xyz"), "");
        assert_eq!(new_text_after("", "new"), "new");
        assert_eq!(new_text_after("longer than", "long"), "");
    }

    struct Fake {
        answers: VecDeque<String>,
        calls: Vec<usize>,
    }

    fn fake(answers: &[&str]) -> Rc<RefCell<Fake>> {
        Rc::new(RefCell::new(Fake { answers: answers.iter().map(|s| s.to_string()).collect(), calls: Vec::new() }))
    }

    fn recognizer(fake: &Rc<RefCell<Fake>>) -> impl FnMut(&[f32]) -> Result<String, BoxError> + '_ {
        move |samples| {
            let mut fake = fake.borrow_mut();
            fake.calls.push(samples.len());
            Ok(fake.answers.pop_front().unwrap_or_default())
        }
    }

    fn still() -> Clock {
        Arc::new(|| 0.0)
    }

    fn block(seconds: f64) -> Vec<f32> {
        vec![0.0; (seconds * SAMPLE_RATE as f64) as usize]
    }

    fn window(chunk: f64) -> UtteranceWindow {
        UtteranceWindow::new(chunk, MAX_WINDOW_SECONDS, still())
    }

    #[test]
    fn text_is_stable_only_once_two_results_agree() {
        let f = fake(&["Good morning", "Good morning every", "Good morning everyone."]);
        let mut r = recognizer(&f);
        let mut u = window(1.0);
        u.feed(&block(1.0), true, &mut r).unwrap();
        assert_eq!((u.text().as_str(), u.stable_text().as_str()), ("Good morning", ""));
        u.feed(&block(1.0), true, &mut r).unwrap();
        assert_eq!(u.stable_text(), "Good morning");
        u.feed(&block(1.0), true, &mut r).unwrap();
        assert_eq!(u.stable_text(), "Good morning ");
        assert_eq!(u.text(), "Good morning everyone.");
    }

    #[test]
    fn stable_text_never_shrinks() {
        let f = fake(&["one two", "one two three", "one"]);
        let mut r = recognizer(&f);
        let mut u = window(1.0);
        for _ in 0..3 {
            u.feed(&block(1.0), true, &mut r).unwrap();
        }
        assert_eq!(u.stable_text(), "one two");
        assert_eq!(u.text(), "one");
    }

    #[test]
    fn no_decode_before_a_chunk_of_new_audio() {
        let f = fake(&["a", "b"]);
        let mut u = window(1.0);
        u.feed(&block(0.5), true, &mut recognizer(&f)).unwrap();
        assert!(f.borrow().calls.is_empty());
        u.feed(&block(0.5), true, &mut recognizer(&f)).unwrap();
        assert_eq!(f.borrow().calls.len(), 1);
    }

    #[test]
    fn without_decoding_audio_waits_for_finish() {
        let f = fake(&["all of it"]);
        let mut u = window(1.0);
        u.feed(&block(3.0), false, &mut recognizer(&f)).unwrap();
        assert!(f.borrow().calls.is_empty());
        assert_eq!(u.finish(&mut recognizer(&f)).unwrap(), "all of it");
    }

    #[test]
    fn finish_decodes_the_tail() {
        let f = fake(&["Hello", "Hello world."]);
        let mut r = recognizer(&f);
        let mut u = window(1.0);
        u.feed(&block(1.0), true, &mut r).unwrap();
        u.feed(&block(0.3), true, &mut r).unwrap();
        assert_eq!(u.finish(&mut r).unwrap(), "Hello world.");
        drop(r);
        assert_eq!(*f.borrow().calls.last().unwrap(), (1.3 * SAMPLE_RATE as f64) as usize);
    }

    #[test]
    fn long_utterance_is_committed_in_windows() {
        let f = fake(&["first part", "second part"]);
        let mut r = recognizer(&f);
        let mut u = window(MAX_WINDOW_SECONDS as f64);
        u.feed(&block(MAX_WINDOW_SECONDS as f64), true, &mut r).unwrap();
        assert_eq!(u.samples_in_window(), 0);
        assert_eq!(u.committed(), "first part");
        u.feed(&block(MAX_WINDOW_SECONDS as f64), true, &mut r).unwrap();
        assert_eq!(u.committed(), "first part second part");
    }

    /// Loud noise with quieter stretches, given as (start, length, level) in seconds.
    fn speech(seconds: f64, pauses: &[(f64, f64, f32)]) -> Vec<f32> {
        let mut state: u64 = 0x2545F4914F6CDD1D;
        let mut audio: Vec<f32> = (0..(seconds * SAMPLE_RATE as f64) as usize)
            .map(|_| {
                state ^= state << 13;
                state ^= state >> 7;
                state ^= state << 17;
                ((state >> 11) as f64 / (1u64 << 53) as f64 * 0.7 - 0.35) as f32
            })
            .collect();
        for &(start, length, level) in pauses {
            let from = (start * SAMPLE_RATE as f64) as usize;
            let to = ((start + length) * SAMPLE_RATE as f64) as usize;
            audio[from..to].iter_mut().for_each(|s| *s *= level);
        }
        audio
    }

    fn near(cut: usize, seconds: f64) -> bool {
        (cut as f64 - seconds * SAMPLE_RATE as f64).abs() < 0.02 * SAMPLE_RATE as f64
    }

    #[test]
    fn cut_is_in_the_middle_of_a_pause_near_the_end() {
        assert!(near(quiet_cut(&speech(30.0, &[(29.0, 0.2, 0.0)])), 29.1));
    }

    #[test]
    fn cut_prefers_the_quietest_pause() {
        assert!(near(quiet_cut(&speech(30.0, &[(28.5, 0.2, 0.3), (29.3, 0.2, 0.0)])), 29.4));
    }

    #[test]
    fn no_cut_without_a_long_enough_pause_near_the_end() {
        let audio = speech(30.0, &[]);
        assert_eq!(quiet_cut(&audio), audio.len());
        let consonant = speech(30.0, &[(29.0, 0.05, 0.0)]);
        assert_eq!(quiet_cut(&consonant), consonant.len());
        let too_early = speech(30.0, &[(20.0, 1.0, 0.0)]);
        assert_eq!(quiet_cut(&too_early), too_early.len());
        assert_eq!(quiet_cut(&block(30.0)), 30 * SAMPLE_RATE);
        assert_eq!(quiet_cut(&[0.5; 100]), 100);
    }

    #[test]
    fn window_ends_at_the_pause_and_the_rest_carries_over() {
        let f = fake(&["Good morning everyone", "today we", "today we begin."]);
        let mut r = recognizer(&f);
        let mut u = window(1.0);
        u.next_decode_at = MAX_WINDOW_SECONDS * SAMPLE_RATE + 1; // no decodes before the window fills
        let audio = speech(MAX_WINDOW_SECONDS as f64, &[(29.0, 0.2, 0.0)]);
        u.feed(&audio, true, &mut r).unwrap();
        let cut = f.borrow().calls[0];
        assert!(near(cut, 29.1));
        assert_eq!(u.committed(), "Good morning everyone");
        assert_eq!(u.samples_in_window(), audio.len() - cut);
        assert_eq!(u.next_decode_at, u.samples_in_window() + SAMPLE_RATE);
        u.feed(&block(1.0), true, &mut r).unwrap();
        assert_eq!(f.borrow().calls[1], audio.len() - cut + SAMPLE_RATE);
        assert_eq!(u.text(), "Good morning everyone today we");
        assert_eq!(u.finish(&mut r).unwrap(), "Good morning everyone today we begin.");
    }

    #[test]
    fn words_after_the_cut_are_not_emitted_twice() {
        // "today" was stable before the cut moved it to the next window.
        let emitted = "Good morning everyone today";
        let f = fake(&["Good morning everyone", "today we", "today we begin"]);
        let mut r = recognizer(&f);
        let mut u = window(1.0);
        u.next_decode_at = MAX_WINDOW_SECONDS * SAMPLE_RATE + 1;
        u.feed(&speech(MAX_WINDOW_SECONDS as f64, &[(29.0, 0.2, 0.0)]), true, &mut r).unwrap();
        assert_eq!(new_text_after(emitted, &u.stable_text()), "");
        u.feed(&block(1.0), true, &mut r).unwrap();
        u.feed(&block(1.0), true, &mut r).unwrap();
        assert_eq!(u.stable_text(), "Good morning everyone today we");
        assert_eq!(new_text_after(emitted, &u.stable_text()), " we");
    }

    #[test]
    fn slow_recognizer_decodes_less_often() {
        let times = std::sync::Mutex::new(vec![3.0, 0.0]);
        let clock: Clock = Arc::new(move || times.lock().unwrap().pop().unwrap_or(3.0));
        let f = fake(&["a"]);
        let mut u = UtteranceWindow::new(1.0, MAX_WINDOW_SECONDS, clock);
        u.feed(&block(1.0), true, &mut recognizer(&f)).unwrap();
        assert_eq!(u.next_decode_at, SAMPLE_RATE + 2 * 3 * SAMPLE_RATE);
    }

    #[test]
    fn voice_detector_needs_half_a_second_of_silence_to_end() {
        let mut detector = VoiceDetector::default();
        assert_eq!(detector.update(0.9, 512), Some(VoiceEvent::Start));
        assert_eq!(detector.update(0.9, 512), None);
        assert_eq!(detector.update(0.4, 512), None); // between the thresholds: still speech
        let mut ended_after = 0;
        for index in 1..=20 {
            if detector.update(0.1, 512) == Some(VoiceEvent::End) {
                ended_after = index;
                break;
            }
        }
        // The first quiet block starts the count, so 500 ms takes 16 more blocks of 32 ms.
        assert_eq!(ended_after, 17);
        assert_eq!(detector.update(0.1, 512), None);
    }

    #[test]
    fn splits_on_sentence_end_across_fragments() {
        let mut s = Segmenter::default();
        assert!(s.add(" Hello there").is_empty());
        assert_eq!(s.add(" world. How are"), vec!["Hello there world."]);
        assert_eq!(s.pending, "How are");
    }

    #[test]
    fn keeps_decimals_and_domains_together() {
        assert!(Segmenter::default().add("Version 3.5 of example.com").is_empty());
    }

    #[test]
    fn cjk_sentence_end_without_space() {
        assert_eq!(Segmenter::default().add("你好。今天怎么样？还"), vec!["你好。", "今天怎么样？"]);
    }

    #[test]
    fn long_text_without_punctuation_is_cut() {
        assert_eq!(Segmenter::new(10).add("一二三四五"), vec!["一二三四五"]);
    }

    #[test]
    fn punctuation_alone_is_not_a_segment() {
        let mut s = Segmenter::default();
        assert!(s.add(".").is_empty());
        assert!(s.add("，").is_empty());
        assert!(s.flush().is_empty());
    }

    #[test]
    fn sentence_continues_across_a_pause_in_new_text() {
        let mut s = Segmenter::default();
        assert!(s.add("The main challenge is latency").is_empty());
        assert_eq!(s.add(", because it matters."), vec!["The main challenge is latency, because it matters."]);
    }

    #[test]
    fn pipeline_turns_speech_into_sentences() {
        let f = fake(&["Hello", "Hello world. And", "Hello world. And more.", "Hello world. And more."]);
        let mut r = recognizer(&f);
        let mut pipeline = SpeechPipeline::new(1.0, still());
        let quiet = vec![0.0; 512];
        // Silence only fills the preroll.
        for _ in 0..20 {
            assert_eq!(pipeline.push(&quiet, 0.0, true, &mut r).unwrap(), Update::default());
        }
        let mut finished = Vec::new();
        let mut lives = Vec::new();
        for _ in 0..100 {
            let update = pipeline.push(&quiet, 0.9, true, &mut r).unwrap();
            finished.extend(update.finished);
            lives.push(update.live);
        }
        assert!(lives.contains(&"Hello".to_string()));
        assert_eq!(finished, vec!["Hello world."]);
        for _ in 0..20 {
            finished.extend(pipeline.push(&quiet, 0.0, true, &mut r).unwrap().finished);
        }
        assert_eq!(finished, vec!["Hello world.", "And more."]);
        assert!(!pipeline.is_speaking());
        drop(r);
        // The first decode had the preroll as well as a second of speech.
        assert_eq!(f.borrow().calls[0], PREROLL_BLOCKS * 512 + 22 * 512);
    }

    #[test]
    fn closing_returns_what_was_still_being_said() {
        let f = fake(&["unfinished thought"]);
        let mut r = recognizer(&f);
        let mut pipeline = SpeechPipeline::new(10.0, still());
        let quiet = vec![0.0; 512];
        for _ in 0..5 {
            pipeline.push(&quiet, 0.9, true, &mut r).unwrap();
        }
        assert_eq!(pipeline.close(&mut r).unwrap(), vec!["unfinished thought"]);
        assert!(pipeline.close(&mut r).unwrap().is_empty());
    }
}
