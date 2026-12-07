//! The parts of LiveTrans that do not touch the operating system, so they can be tested anywhere:
//! how speech becomes sentences, how sentences are translated, sessions, settings and strings.
//!
//! Ported from the first, Python app (`livetrans/` at the tag `python-final`) and the Swift core
//! (`ios/LiveTransCore`), which stays the reference for behaviour.

pub mod audio;
pub mod download;
pub mod i18n;
pub mod layout;
pub mod llama;
pub mod models;
pub mod recognition;
pub mod sessions;
pub mod settings;
pub mod translation;

/// Sample rate of everything the recognizer hears.
pub const SAMPLE_RATE: usize = 16_000;
/// The only block size Silero VAD accepts at 16 kHz.
pub const BLOCK_SIZE: usize = 512;

pub type BoxError = Box<dyn std::error::Error + Send + Sync>;
