//! Where Qwen3-ASR runs: the Snapdragon NPU (Hexagon, through FastRPC), a GPU (OpenCL on Adreno,
//! Vulkan on others), or the processor; and what to try next when one fails.
//!
//! libltasr says what the phone has (`lt_asr_devices`, read into [`Inventory`]). The choice in
//! Settings ([`Saved::preference`]: auto, npu, gpu or cpu) becomes a list of devices to try in
//! turn ([`plan`]), which always ends with the processor. A device that fails to load or to run a
//! first transcription is remembered in compute.json with why, and left out until it is chosen in
//! Settings again. One that brings the whole app down (a driver's abort cannot be caught) is
//! found the same way: compute.json names the device being tried until it has worked, so at the
//! next start the name still there is the one that crashed.

use std::collections::BTreeMap;
use std::path::Path;

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};

pub const PREFERENCES: [&str; 4] = ["auto", "npu", "gpu", "cpu"];
/// What [`Saved::failed`] says about a device the app died trying.
pub const CRASHED: &str = "crashed";

#[derive(Clone, Debug, Default, Deserialize, Serialize, PartialEq)]
pub struct Device {
    /// llama.cpp's name: HTP0, GPUOpenCL, Vulkan0, CPU.
    pub name: String,
    #[serde(default)]
    pub description: String,
    /// The backend: HTP, OpenCL, Vulkan, CPU.
    #[serde(default)]
    pub backend: String,
    /// npu, gpu or cpu.
    #[serde(default)]
    pub kind: String,
}

/// The JSON of `lt_asr_devices`.
#[derive(Clone, Debug, Default, Deserialize)]
pub struct Inventory {
    /// Backend module (cpu, hexagon, opencl, vulkan) → "loaded", "absent" (not in this build), or
    /// why it could not load.
    #[serde(default)]
    pub modules: BTreeMap<String, String>,
    #[serde(default)]
    pub devices: Vec<Device>,
    /// The NPU's Hexagon version, such as "v79".
    #[serde(default)]
    pub htp: String,
    #[serde(default)]
    pub error: Option<String>,
}

impl Inventory {
    /// The devices of a kind in the order to try them: for GPUs, OpenCL (tuned for Adreno) before
    /// Vulkan.
    pub fn of_kind(&self, kind: &str) -> Vec<&Device> {
        let mut devices: Vec<&Device> = self.devices.iter().filter(|d| d.kind == kind).collect();
        devices.sort_by_key(|d| if d.backend == "OpenCL" { 0 } else { 1 });
        devices
    }

    /// How a device is shown: "Hexagon v79 (HTP0)", "QUALCOMM Adreno(TM) 750 (OpenCL)".
    pub fn describe(&self, device: &Device) -> String {
        match device.kind.as_str() {
            "npu" if !self.htp.is_empty() => format!("Hexagon {} ({})", self.htp, device.name),
            "npu" => format!("Hexagon ({})", device.name),
            "gpu" => format!("{} ({})", device.description.trim(), device.backend),
            _ => device.description.trim().to_string(),
        }
    }
}

/// compute.json.
#[derive(Clone, Debug, Deserialize, Serialize, PartialEq)]
pub struct Saved {
    #[serde(default = "auto")]
    pub preference: String,
    /// Devices that failed, by name, with why.
    #[serde(default)]
    pub failed: BTreeMap<String, String>,
    /// The device being tried, until it has run a first transcription.
    #[serde(default)]
    pub trying: Option<String>,
    /// The NPU or GPU the model is loaded on, so that a native crash the next start hears about
    /// (Android's ApplicationExitInfo) can be laid at its door.
    #[serde(default)]
    pub in_use: Option<String>,
}

fn auto() -> String {
    "auto".into()
}

impl Default for Saved {
    fn default() -> Self {
        Saved { preference: auto(), failed: BTreeMap::new(), trying: None, in_use: None }
    }
}

impl Saved {
    /// Reads compute.json; a device still being tried there is one the app died trying.
    pub fn load(path: &Path) -> Saved {
        let mut saved: Saved = std::fs::read(path).ok().and_then(|b| serde_json::from_slice(&b).ok()).unwrap_or_default();
        if !PREFERENCES.contains(&saved.preference.as_str()) {
            saved.preference = auto();
        }
        if let Some(name) = saved.trying.take() {
            saved.failed.insert(name, CRASHED.into());
        }
        saved
    }

    pub fn save(&self, path: &Path) {
        if let Ok(bytes) = serde_json::to_vec_pretty(self) {
            let _ = std::fs::write(path, bytes);
        }
    }

    /// Chosen in Settings: the devices of that kind get another chance.
    pub fn choose(&mut self, preference: &str, inventory: &Inventory) {
        self.preference = if PREFERENCES.contains(&preference) { preference.into() } else { auto() };
        if self.preference == "npu" || self.preference == "gpu" {
            for device in inventory.of_kind(&self.preference) {
                self.failed.remove(&device.name);
            }
        }
    }
}

/// The devices to try in turn, None being the processor, which is always last.
pub fn plan(preference: &str, inventory: &Inventory, failed: &BTreeMap<String, String>) -> Vec<Option<Device>> {
    let kinds: &[&str] = match preference {
        "npu" => &["npu"],
        "gpu" => &["gpu"],
        "cpu" => &[],
        _ => &["npu", "gpu"],
    };
    let mut plan: Vec<Option<Device>> = kinds
        .iter()
        .flat_map(|kind| inventory.of_kind(kind))
        .filter(|d| !failed.contains_key(&d.name))
        .map(|d| Some(d.clone()))
        .collect();
    plan.push(None);
    plan
}

/// For Settings: for npu, gpu and cpu, whether it can be chosen, and if not, why (a code the app
/// words: notBuilt, unavailable, noDevice, failed, crashed, checking) and the details.
pub fn options(inventory: Option<&Inventory>, saved: &Saved) -> Value {
    let Some(inventory) = inventory else {
        let checking = json!({"available": false, "reason": "checking", "detail": "", "description": ""});
        return json!({"npu": checking, "gpu": checking, "cpu": {"available": true, "reason": "", "detail": "", "description": ""}});
    };
    let option = |kind: &str, modules: &[&str]| -> Value {
        let devices = inventory.of_kind(kind);
        if devices.is_empty() {
            let states: Vec<(&str, &str)> =
                modules.iter().map(|m| (*m, inventory.modules.get(*m).map(String::as_str).unwrap_or("absent"))).collect();
            let (reason, detail) = if states.iter().all(|(_, s)| *s == "absent") {
                ("notBuilt", String::new())
            } else if states.iter().any(|(_, s)| *s == "loaded") {
                ("noDevice", String::new())
            } else {
                let detail = states.iter().filter(|(_, s)| *s != "absent").map(|(m, s)| format!("{m}: {s}")).collect::<Vec<_>>().join("; ");
                ("unavailable", detail)
            };
            return json!({"available": false, "reason": reason, "detail": detail, "description": ""});
        }
        let description = devices.iter().map(|d| inventory.describe(d)).collect::<Vec<_>>().join(", ");
        let working: Vec<&&Device> = devices.iter().filter(|d| !saved.failed.contains_key(&d.name)).collect();
        if working.is_empty() {
            let crashed = devices.iter().any(|d| saved.failed.get(&d.name).is_some_and(|w| w == CRASHED));
            let detail = devices
                .iter()
                .filter_map(|d| saved.failed.get(&d.name).map(|why| format!("{}: {why}", d.name)))
                .collect::<Vec<_>>()
                .join("; ");
            // Still possible to choose: choosing it gives it another chance.
            return json!({"available": true, "reason": if crashed { "crashed" } else { "failed" }, "detail": detail, "description": description});
        }
        json!({"available": true, "reason": "", "detail": "", "description": description})
    };
    let cpu = inventory.of_kind("cpu").first().map(|d| inventory.describe(d)).unwrap_or_default();
    json!({
        "npu": option("npu", &["hexagon"]),
        "gpu": option("gpu", &["opencl", "vulkan"]),
        "cpu": {"available": true, "reason": "", "detail": "", "description": cpu},
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn snapdragon() -> Inventory {
        serde_json::from_value(json!({
            "modules": {"cpu": "loaded", "hexagon": "loaded", "opencl": "loaded", "vulkan": "loaded"},
            "devices": [
                {"name": "Vulkan0", "description": "Adreno (TM) 750", "backend": "Vulkan", "kind": "gpu"},
                {"name": "GPUOpenCL", "description": "QUALCOMM Adreno(TM) 750", "backend": "OpenCL", "kind": "gpu"},
                {"name": "HTP0", "description": "Hexagon", "backend": "HTP", "kind": "npu"},
                {"name": "CPU", "description": "ARMv8", "backend": "CPU", "kind": "cpu"}
            ],
            "htp": "v75"
        }))
        .unwrap()
    }

    fn names(plan: &[Option<Device>]) -> Vec<String> {
        plan.iter().map(|d| d.as_ref().map(|d| d.name.clone()).unwrap_or("CPU".into())).collect()
    }

    #[test]
    fn auto_tries_the_npu_then_gpus_then_the_processor() {
        let inventory = snapdragon();
        assert_eq!(names(&plan("auto", &inventory, &BTreeMap::new())), ["HTP0", "GPUOpenCL", "Vulkan0", "CPU"]);
        assert_eq!(names(&plan("gpu", &inventory, &BTreeMap::new())), ["GPUOpenCL", "Vulkan0", "CPU"]);
        assert_eq!(names(&plan("cpu", &inventory, &BTreeMap::new())), ["CPU"]);
        let failed = BTreeMap::from([("HTP0".to_string(), CRASHED.to_string())]);
        assert_eq!(names(&plan("auto", &inventory, &failed)), ["GPUOpenCL", "Vulkan0", "CPU"]);
        assert_eq!(names(&plan("npu", &inventory, &failed)), ["CPU"]);
    }

    #[test]
    fn options_say_why_not() {
        let emulator: Inventory = serde_json::from_value(json!({
            "modules": {"cpu": "loaded", "hexagon": "no FastRPC (libcdsprpc.so) or no NPU", "opencl": "dlopen failed: libOpenCL.so not found", "vulkan": "loaded"},
            "devices": [{"name": "CPU", "description": "ARMv8", "backend": "CPU", "kind": "cpu"}],
        }))
        .unwrap();
        let options = options(Some(&emulator), &Saved::default());
        assert_eq!(options["npu"]["reason"], "unavailable");
        assert_eq!(options["gpu"]["reason"], "noDevice");
        let plain: Inventory = serde_json::from_value(json!({"modules": {"cpu": "loaded", "hexagon": "absent", "opencl": "absent", "vulkan": "absent"}})).unwrap();
        assert_eq!(super::options(Some(&plain), &Saved::default())["gpu"]["reason"], "notBuilt");
        let inventory = snapdragon();
        let mut saved = Saved::default();
        saved.failed.insert("HTP0".into(), CRASHED.into());
        let options = super::options(Some(&inventory), &saved);
        assert_eq!(options["npu"]["reason"], "crashed");
        assert_eq!(options["npu"]["description"], "Hexagon v75 (HTP0)");
        assert_eq!(options["gpu"]["available"], true);
    }

    #[test]
    fn a_device_left_trying_crashed_and_choosing_it_retries() {
        let path = std::env::temp_dir().join(format!("livetrans-compute-{}.json", std::process::id()));
        Saved { preference: "npu".into(), trying: Some("HTP0".into()), ..Saved::default() }.save(&path);
        let mut saved = Saved::load(&path);
        let _ = std::fs::remove_file(&path);
        assert_eq!(saved.failed.get("HTP0").map(String::as_str), Some(CRASHED));
        assert_eq!(saved.trying, None);
        saved.choose("npu", &snapdragon());
        assert!(saved.failed.is_empty());
    }
}
