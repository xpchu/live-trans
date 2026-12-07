//! Qwen3-ASR in llama.cpp, in this process, through libltasr (`android/native/ltasr.h`).
//!
//! The library is opened at run time rather than linked, so it is built by CMake on its own and
//! the Rust library needs nothing from llama.cpp to build. On Android the app has already loaded
//! it (System.loadLibrary), so opening it by name finds the same copy.

use std::ffi::{c_char, CStr, CString};
use std::path::Path;

use libloading::{Library, Symbol};
use livetrans_core::recognition::ANSWER_MARKER;

type LoadOn = unsafe extern "C" fn(*const c_char, *const c_char, i32, *const c_char, *mut c_char, usize) -> *mut Handle;
type Devices = unsafe extern "C" fn() -> *const c_char;
type Transcribe = unsafe extern "C" fn(*mut Handle, *const f32, usize, *const c_char, i32, *mut c_char, usize) -> *mut c_char;
type FreeString = unsafe extern "C" fn(*mut c_char);
type Free = unsafe extern "C" fn(*mut Handle);
type SystemInfo = unsafe extern "C" fn() -> *const c_char;

#[repr(C)]
pub struct Handle {
    _private: [u8; 0],
}

/// As llama-server is asked in `livetrans_core::llama::asr_request`.
const MAX_TOKENS: i32 = 1024;

pub struct Asr {
    library: Library,
    handle: *mut Handle,
}

// libltasr allows one transcription at a time and takes a lock for it.
unsafe impl Send for Asr {}
unsafe impl Sync for Asr {}

/// What the model heard: the text, and the language it says it was in (such as "Chinese").
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Heard {
    pub text: String,
    pub language: String,
}

fn error_text(buffer: &[u8]) -> String {
    let end = buffer.iter().position(|&b| b == 0).unwrap_or(buffer.len());
    String::from_utf8_lossy(&buffer[..end]).into_owned()
}

impl Asr {
    /// `library` is "libltasr.so" on Android, or a path to the library. `device` is a device's
    /// name from [`devices`], such as "HTP0" or "GPUOpenCL"; None for the processor.
    pub fn load(library: &str, model: &Path, mmproj: &Path, threads: i32, device: Option<&str>) -> Result<Asr, String> {
        let library = unsafe { Library::new(library) }.map_err(|e| format!("{library}: {e}"))?;
        let model = CString::new(model.display().to_string()).map_err(|e| e.to_string())?;
        let mmproj = CString::new(mmproj.display().to_string()).map_err(|e| e.to_string())?;
        let device = CString::new(device.unwrap_or("")).map_err(|e| e.to_string())?;
        let mut error = vec![0u8; 512];
        let handle = unsafe {
            let load: Symbol<LoadOn> = library.get(b"lt_asr_load_on\0").map_err(|e| e.to_string())?;
            load(model.as_ptr(), mmproj.as_ptr(), threads, device.as_ptr(), error.as_mut_ptr().cast(), error.len())
        };
        if handle.is_null() {
            return Err(error_text(&error));
        }
        Ok(Asr { library, handle })
    }

    pub fn system_info(&self) -> String {
        unsafe {
            match self.library.get::<SystemInfo>(b"lt_asr_system_info\0") {
                Ok(info) => CStr::from_ptr(info()).to_string_lossy().into_owned(),
                Err(_) => String::new(),
            }
        }
    }

    /// The model's whole reply, such as "language Chinese<asr_text>你好。", given an optional
    /// language hint such as "English", which goes in front of the reply as llama-server does.
    pub fn reply(&self, samples: &[f32], language: Option<&str>) -> Result<String, String> {
        let prefix = language.filter(|l| !l.is_empty()).map(|l| format!("language {l}{ANSWER_MARKER}")).unwrap_or_default();
        self.reply_after(samples, prefix, MAX_TOKENS)
    }

    /// A first transcription of a second of near silence, to see that the device the model was
    /// loaded on really runs it, and runs it right: the reply must start as Qwen3-ASR's replies do
    /// ("language …"). A GPU driver that computes nonsense fails here rather than in the subtitles.
    pub fn probe(&self) -> Result<String, String> {
        let mut seed = 1u32;
        let samples: Vec<f32> = (0..16_000)
            .map(|_| {
                seed = seed.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
                ((seed >> 9) as f32 / (1u32 << 23) as f32 - 0.5) * 0.002
            })
            .collect();
        let reply = self.reply_after(&samples, String::new(), 12)?;
        if reply.trim_start().starts_with("language") {
            Ok(reply)
        } else {
            Err(format!("unexpected output {:?}", reply.chars().take(40).collect::<String>()))
        }
    }

    fn reply_after(&self, samples: &[f32], prefix: String, max_tokens: i32) -> Result<String, String> {
        let c_prefix = CString::new(prefix.clone()).map_err(|e| e.to_string())?;
        let mut error = vec![0u8; 512];
        unsafe {
            let transcribe: Symbol<Transcribe> = self.library.get(b"lt_asr_transcribe\0").map_err(|e| e.to_string())?;
            let free: Symbol<FreeString> = self.library.get(b"lt_asr_free_string\0").map_err(|e| e.to_string())?;
            let text = transcribe(
                self.handle,
                samples.as_ptr(),
                samples.len(),
                c_prefix.as_ptr(),
                max_tokens,
                error.as_mut_ptr().cast(),
                error.len(),
            );
            if text.is_null() {
                return Err(error_text(&error));
            }
            let reply = CStr::from_ptr(text).to_string_lossy().into_owned();
            free(text);
            Ok(prefix + &reply)
        }
    }

    pub fn transcribe(&self, samples: &[f32], language: Option<&str>) -> Result<Heard, String> {
        Ok(parse_reply(&self.reply(samples, language)?))
    }
}

/// What llama.cpp in `library` can run on: the JSON of `lt_asr_devices` (see ltasr.h). On Android
/// the first call loads the backend modules, which can take a moment.
pub fn devices(library: &str) -> Result<serde_json::Value, String> {
    let library = unsafe { Library::new(library) }.map_err(|e| format!("{library}: {e}"))?;
    let text = unsafe {
        let devices: Symbol<Devices> = library.get(b"lt_asr_devices\0").map_err(|e| e.to_string())?;
        CStr::from_ptr(devices()).to_string_lossy().into_owned()
    };
    serde_json::from_str(&text).map_err(|e| format!("{e}: {text}"))
}

/// Splits "language Chinese<asr_text>你好。" into its text and language.
pub fn parse_reply(reply: &str) -> Heard {
    let text = livetrans_core::recognition::parse_answer(reply);
    let language = reply
        .split_once(ANSWER_MARKER)
        .map(|(head, _)| head.trim().trim_start_matches("language").trim().to_string())
        .filter(|l| l != "None")
        .unwrap_or_default();
    Heard { text, language }
}

impl Drop for Asr {
    fn drop(&mut self) {
        unsafe {
            if let Ok(free) = self.library.get::<Free>(b"lt_asr_free\0") {
                free(self.handle);
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_reply_gives_text_and_language() {
        assert_eq!(
            parse_reply("language Chinese<asr_text>你好。"),
            Heard { text: "你好。".into(), language: "Chinese".into() }
        );
        assert_eq!(parse_reply("language None<asr_text>"), Heard { text: "".into(), language: "".into() });
        assert_eq!(parse_reply("nothing"), Heard { text: "".into(), language: "".into() });
    }
}
