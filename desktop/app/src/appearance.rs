//! How the main window fits in with the system: Windows 11's Mica backdrop behind its sidebar,
//! much as the Mac app's sidebar shows the desktop through it.

use serde_json::{json, Value};

/// Whether the main window has the backdrop. The colours are the Mac app's, not the system's.
pub fn appearance() -> Value {
    json!({"backdrop": backdrop_supported()})
}

/// Mica needs Windows 11 (build 22000). Elsewhere the window is drawn opaque by the page itself,
/// since a transparent window with nothing behind it would show the desktop through it.
pub fn backdrop_supported() -> bool {
    #[cfg(windows)]
    {
        registry::string(r"SOFTWARE\Microsoft\Windows NT\CurrentVersion", "CurrentBuildNumber")
            .and_then(|build| build.trim().parse::<u32>().ok())
            .is_some_and(|build| build >= 22000)
    }
    #[cfg(not(windows))]
    {
        false
    }
}

#[cfg(windows)]
mod registry {
    use windows_sys::Win32::System::Registry::{RegGetValueW, HKEY_LOCAL_MACHINE, RRF_RT_REG_SZ};

    fn wide(text: &str) -> Vec<u16> {
        text.encode_utf16().chain(std::iter::once(0)).collect()
    }

    fn read(key: &str, name: &str, flags: u32) -> Option<Vec<u8>> {
        let (key, name) = (wide(key), wide(name));
        let root = HKEY_LOCAL_MACHINE;
        let mut buffer = vec![0u8; 256];
        let mut size = buffer.len() as u32;
        // SAFETY: the strings end in a zero, and `size` is the buffer's length in bytes.
        let status =
            unsafe { RegGetValueW(root, key.as_ptr(), name.as_ptr(), flags, std::ptr::null_mut(), buffer.as_mut_ptr().cast(), &mut size) };
        (status == 0).then(|| {
            buffer.truncate(size as usize);
            buffer
        })
    }

    /// A text value under HKEY_LOCAL_MACHINE.
    pub fn string(key: &str, name: &str) -> Option<String> {
        let bytes = read(key, name, RRF_RT_REG_SZ)?;
        let units: Vec<u16> = bytes.as_chunks::<2>().0.iter().map(|pair| u16::from_le_bytes(*pair)).take_while(|&unit| unit != 0).collect();
        Some(String::from_utf16_lossy(&units))
    }
}
