//! API keys, kept encrypted by the system: Credential Manager on Windows, the Secret Service on
//! Linux. If that fails, a key is not saved rather than saved in plain text.
//!
//! A macOS build is only for development (the Mac has its own native app). It keeps keys in memory
//! and never touches the Keychain, which would ask the person to approve every access. Setting
//! `LIVETRANS_KEY_STORE=memory` does the same on any system, for tests.

use std::collections::HashMap;
use std::sync::Mutex;

use livetrans_core::i18n::trf;

pub const NAMES: [&str; 2] = ["claude", "openai"];
#[cfg(any(windows, target_os = "linux"))]
const SERVICE: &str = "LiveTrans";

/// Environment variables that stand in for a key nobody entered.
pub fn environment_variable(name: &str) -> &'static str {
    if name == "claude" {
        "ANTHROPIC_API_KEY"
    } else {
        "OPENAI_API_KEY"
    }
}

pub struct KeyStore {
    system: bool,
    /// Asked for once, because reading may be slow or ask the person.
    cache: Mutex<Option<HashMap<String, String>>>,
}

impl KeyStore {
    pub fn new() -> Self {
        let memory_only = std::env::var("LIVETRANS_KEY_STORE").is_ok_and(|v| v == "memory");
        KeyStore { system: cfg!(any(windows, target_os = "linux")) && !memory_only, cache: Mutex::new(None) }
    }

    /// Whether keys survive a restart.
    pub fn is_persistent(&self) -> bool {
        self.system
    }

    fn load(&self) -> HashMap<String, String> {
        let mut keys = HashMap::new();
        if self.system {
            for name in NAMES {
                match system::get(name) {
                    Ok(Some(key)) => {
                        keys.insert(name.to_string(), key);
                    }
                    Ok(None) => {}
                    Err(error) => eprintln!("cannot read the {name} key: {error}"),
                }
            }
        }
        keys
    }

    /// The key entered in the settings, or else the one in the environment.
    pub fn get(&self, name: &str) -> String {
        let mut cache = self.cache.lock().unwrap();
        let keys = cache.get_or_insert_with(|| self.load());
        keys.get(name).cloned().filter(|k| !k.is_empty()).unwrap_or_else(|| std::env::var(environment_variable(name)).unwrap_or_default())
    }

    /// The key entered in the settings only.
    pub fn entered(&self, name: &str) -> String {
        let mut cache = self.cache.lock().unwrap();
        cache.get_or_insert_with(|| self.load()).get(name).cloned().unwrap_or_default()
    }

    /// Store a key, or forget it if `key` is empty.
    pub fn set(&self, name: &str, key: &str) -> Result<(), String> {
        let key = key.trim();
        if self.system {
            system::set(name, key).map_err(|error| trf("无法加密保存 API Key，这次没有保存：{error}", &[("error", &error)]))?;
        }
        let mut cache = self.cache.lock().unwrap();
        let keys = cache.get_or_insert_with(HashMap::new);
        if key.is_empty() {
            keys.remove(name);
        } else {
            keys.insert(name.to_string(), key.to_string());
        }
        Ok(())
    }
}

#[cfg(any(windows, target_os = "linux"))]
mod system {
    use super::SERVICE;

    pub fn get(name: &str) -> Result<Option<String>, String> {
        let entry = keyring::Entry::new(SERVICE, name).map_err(|e| e.to_string())?;
        match entry.get_password() {
            Ok(key) => Ok(Some(key)),
            Err(keyring::Error::NoEntry) => Ok(None),
            Err(error) => Err(error.to_string()),
        }
    }

    pub fn set(name: &str, key: &str) -> Result<(), String> {
        let entry = keyring::Entry::new(SERVICE, name).map_err(|e| e.to_string())?;
        if key.is_empty() {
            match entry.delete_credential() {
                Ok(()) | Err(keyring::Error::NoEntry) => Ok(()),
                Err(error) => Err(error.to_string()),
            }
        } else {
            entry.set_password(key).map_err(|e| e.to_string())
        }
    }
}

#[cfg(not(any(windows, target_os = "linux")))]
mod system {
    pub fn get(_name: &str) -> Result<Option<String>, String> {
        Ok(None)
    }

    pub fn set(_name: &str, _key: &str) -> Result<(), String> {
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn keys_in_memory_are_remembered_and_forgotten() {
        let store = KeyStore { system: false, cache: Mutex::new(None) };
        store.set("openai", "  sk-test  ").unwrap();
        assert_eq!(store.entered("openai"), "sk-test");
        store.set("openai", "").unwrap();
        assert_eq!(store.entered("openai"), "");
    }
}
