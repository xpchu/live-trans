//! OpenSSL on Android does not know where the system's certificate authorities are, and their file
//! names there use an older hash than OpenSSL looks up. So they are gathered into one file, which
//! OpenSSL is pointed at before the first connection.

use std::path::Path;

/// Where Android keeps them: the updatable Conscrypt module from Android 14 on, else the system.
const FOLDERS: &[&str] = &["/apex/com.android.conscrypt/cacerts", "/system/etc/security/cacerts"];

pub fn install(cache: &Path) {
    let Some(folder) = FOLDERS.iter().map(Path::new).find(|f| f.is_dir()) else { return };
    let Ok(entries) = std::fs::read_dir(folder) else { return };
    let mut bundle = String::new();
    for entry in entries.flatten() {
        let Ok(text) = std::fs::read_to_string(entry.path()) else { continue };
        // Each file is the certificate in PEM, followed by a description of it.
        if let (Some(start), Some(end)) = (text.find("-----BEGIN CERTIFICATE-----"), text.find("-----END CERTIFICATE-----")) {
            bundle.push_str(&text[start..end + "-----END CERTIFICATE-----".len()]);
            bundle.push('\n');
        }
    }
    let file = cache.join("certificates.pem");
    if !bundle.is_empty() && std::fs::write(&file, bundle).is_ok() {
        // Before the engine starts, so before the first connection.
        std::env::set_var("SSL_CERT_FILE", &file);
    }
}
