//! Messages for logcat (tag "LiveTrans"), or standard error elsewhere.

#[cfg(target_os = "android")]
mod platform {
    use std::ffi::{c_char, c_int, CString};

    extern "C" {
        fn __android_log_write(priority: c_int, tag: *const c_char, text: *const c_char) -> c_int;
    }

    pub fn write(priority: c_int, text: &str) {
        let text = CString::new(text.replace('\0', " ")).unwrap_or_default();
        unsafe {
            __android_log_write(priority, c"LiveTrans".as_ptr(), text.as_ptr());
        }
    }
}

pub fn info(text: &str) {
    #[cfg(target_os = "android")]
    platform::write(4, text);
    #[cfg(not(target_os = "android"))]
    eprintln!("{text}");
}

pub fn error(text: &str) {
    #[cfg(target_os = "android")]
    platform::write(6, text);
    #[cfg(not(target_os = "android"))]
    eprintln!("error: {text}");
}
