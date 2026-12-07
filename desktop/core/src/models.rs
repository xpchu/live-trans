//! The models LiveTrans can download from Hugging Face, and where they are kept.
//!
//! The file names and sizes were checked against the Hugging Face API in December 2026. To offer
//! another model, add an entry: nothing else needs to change.

use std::path::{Path, PathBuf};

use crate::settings::{Settings, CUSTOM_MODEL};

pub const HUGGING_FACE: &str = "huggingface.co";
pub const MIRROR: &str = "hf-mirror.com";

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct ModelFile {
    pub repo: &'static str,
    pub file: &'static str,
    /// Bytes, for the progress bar before the server says.
    pub size: u64,
}

/// Qwen3-ASR for llama.cpp: the language model and its audio encoder.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct AsrModel {
    pub id: &'static str,
    pub name: &'static str,
    pub model: ModelFile,
    pub mmproj: ModelFile,
    /// Rough graphics memory needed while it runs.
    pub memory_gb: f32,
}

pub const ASR_MODELS: &[AsrModel] = &[
    AsrModel {
        id: "0.6b",
        name: "Qwen3-ASR 0.6B",
        model: ModelFile { repo: "ggml-org/Qwen3-ASR-0.6B-GGUF", file: "Qwen3-ASR-0.6B-Q8_0.gguf", size: 804_749_536 },
        mmproj: ModelFile { repo: "ggml-org/Qwen3-ASR-0.6B-GGUF", file: "mmproj-Qwen3-ASR-0.6B-Q8_0.gguf", size: 214_392_544 },
        memory_gb: 1.5,
    },
    AsrModel {
        id: "1.7b",
        name: "Qwen3-ASR 1.7B",
        model: ModelFile { repo: "ggml-org/Qwen3-ASR-1.7B-GGUF", file: "Qwen3-ASR-1.7B-Q8_0.gguf", size: 2_165_035_232 },
        mmproj: ModelFile { repo: "ggml-org/Qwen3-ASR-1.7B-GGUF", file: "mmproj-Qwen3-ASR-1.7B-Q8_0.gguf", size: 355_709_376 },
        memory_gb: 3.0,
    },
];

/// Local translation models. Qwen3.5's small models answer without thinking by default, which
/// is what live subtitles need.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct TranslationPreset {
    pub id: &'static str,
    pub name: &'static str,
    pub file: ModelFile,
    pub memory_gb: f32,
}

pub const TRANSLATION_PRESETS: &[TranslationPreset] = &[
    TranslationPreset {
        id: "qwen3.5-2b",
        name: "Qwen3.5 2B (Q4_K_M)",
        file: ModelFile { repo: "unsloth/Qwen3.5-2B-GGUF", file: "Qwen3.5-2B-Q4_K_M.gguf", size: 1_280_835_840 },
        memory_gb: 2.0,
    },
    TranslationPreset {
        id: "qwen3.5-4b",
        name: "Qwen3.5 4B (Q4_K_M)",
        file: ModelFile { repo: "unsloth/Qwen3.5-4B-GGUF", file: "Qwen3.5-4B-Q4_K_M.gguf", size: 2_740_937_888 },
        memory_gb: 3.5,
    },
];

pub fn asr_model(id: &str) -> &'static AsrModel {
    ASR_MODELS.iter().find(|m| m.id == id).unwrap_or(&ASR_MODELS[ASR_MODELS.len() - 1])
}

pub fn translation_preset(id: &str) -> Option<&'static TranslationPreset> {
    TRANSLATION_PRESETS.iter().find(|p| p.id == id)
}

/// The download address of a file in a Hugging Face repository.
pub fn hf_url(file: &ModelFile, mirror: bool) -> String {
    format!("https://{}/{}/resolve/main/{}?download=true", if mirror { MIRROR } else { HUGGING_FACE }, file.repo, file.file)
}

/// Where a file from Hugging Face is kept: a folder per repository.
pub fn local_path(models_dir: &Path, file: &ModelFile) -> PathBuf {
    models_dir.join(file.repo.replace('/', "__")).join(file.file)
}

/// Something to download, or a file that is already here.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Needed {
    pub url: Option<String>,
    pub path: PathBuf,
    pub size: Option<u64>,
}

impl Needed {
    fn from_hf(models_dir: &Path, file: &ModelFile, mirror: bool) -> Self {
        Needed { url: Some(hf_url(file, mirror)), path: local_path(models_dir, file), size: Some(file.size) }
    }

    pub fn is_present(&self) -> bool {
        match std::fs::metadata(&self.path) {
            Ok(meta) => meta.is_file() && self.size.is_none_or(|size| meta.len() == size),
            Err(_) => false,
        }
    }
}

/// The two files of a speech recognition model.
pub fn asr_files(models_dir: &Path, id: &str, mirror: bool) -> [Needed; 2] {
    let model = asr_model(id);
    [Needed::from_hf(models_dir, &model.model, mirror), Needed::from_hf(models_dir, &model.mmproj, mirror)]
}

/// The translation model the settings choose, or why there is none.
pub fn translation_file(models_dir: &Path, settings: &Settings, mirror: bool) -> Result<Needed, &'static str> {
    if let Some(preset) = translation_preset(&settings.local_model) {
        return Ok(Needed::from_hf(models_dir, &preset.file, mirror));
    }
    debug_assert_eq!(settings.local_model, CUSTOM_MODEL);
    custom_file(models_dir, &settings.local_custom, mirror)
}

/// A GGUF file given as a path on this computer, or as an http(s) URL to download it from.
pub fn custom_file(models_dir: &Path, custom: &str, mirror: bool) -> Result<Needed, &'static str> {
    let custom = custom.trim().trim_matches('"');
    if custom.is_empty() {
        return Err("还没有选择本地翻译模型文件。");
    }
    if custom.starts_with("http://") || custom.starts_with("https://") {
        let url = reqwest::Url::parse(custom).map_err(|_| "模型地址无效。")?;
        let name = url.path_segments().and_then(|mut s| s.next_back()).filter(|n| !n.is_empty()).ok_or("模型地址无效。")?;
        let name = percent_decode(name);
        if !name.to_lowercase().ends_with(".gguf") {
            return Err("模型文件必须是 .gguf 格式。");
        }
        let mut url = url.to_string();
        if mirror {
            url = url.replacen(&format!("://{HUGGING_FACE}/"), &format!("://{MIRROR}/"), 1);
        }
        // A link to a file's page on Hugging Face downloads nothing; its file is under /resolve/.
        url = url.replacen("/blob/", "/resolve/", 1);
        return Ok(Needed { url: Some(url), path: models_dir.join("custom").join(name), size: None });
    }
    if !custom.to_lowercase().ends_with(".gguf") {
        return Err("模型文件必须是 .gguf 格式。");
    }
    Ok(Needed { url: None, path: PathBuf::from(custom), size: None })
}

fn percent_decode(text: &str) -> String {
    let bytes = text.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0;
    while i < bytes.len() {
        if bytes[i] == b'%' && i + 2 < bytes.len() {
            if let Ok(byte) = u8::from_str_radix(&text[i + 1..i + 3], 16) {
                out.push(byte);
                i += 3;
                continue;
            }
        }
        out.push(bytes[i]);
        i += 1;
    }
    String::from_utf8_lossy(&out).into_owned()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn urls_go_through_the_mirror_when_asked() {
        let file = &ASR_MODELS[0].model;
        assert_eq!(
            hf_url(file, false),
            "https://huggingface.co/ggml-org/Qwen3-ASR-0.6B-GGUF/resolve/main/Qwen3-ASR-0.6B-Q8_0.gguf?download=true"
        );
        assert!(hf_url(file, true).starts_with("https://hf-mirror.com/ggml-org/"));
    }

    #[test]
    fn files_are_kept_per_repository() {
        let [model, mmproj] = asr_files(Path::new("/m"), "1.7b", false);
        assert_eq!(model.path, Path::new("/m/ggml-org__Qwen3-ASR-1.7B-GGUF/Qwen3-ASR-1.7B-Q8_0.gguf"));
        assert!(mmproj.path.ends_with("mmproj-Qwen3-ASR-1.7B-Q8_0.gguf"));
        assert!(!model.is_present());
        // An unknown size falls back to the largest model rather than failing.
        assert_eq!(asr_model("9b").id, "1.7b");
    }

    #[test]
    fn a_custom_model_is_a_path_or_a_url() {
        let dir = Path::new("/m");
        assert_eq!(
            custom_file(dir, r#" "C:\models\x.gguf" "#, false).unwrap(),
            Needed { url: None, path: PathBuf::from(r"C:\models\x.gguf"), size: None }
        );
        let from_web = custom_file(dir, "https://huggingface.co/a/b/blob/main/My%20Model.gguf", true).unwrap();
        assert_eq!(from_web.url.as_deref(), Some("https://hf-mirror.com/a/b/resolve/main/My%20Model.gguf"));
        assert_eq!(from_web.path, Path::new("/m/custom/My Model.gguf"));
        assert!(custom_file(dir, "", false).is_err());
        assert!(custom_file(dir, "model.bin", false).is_err());
        assert!(custom_file(dir, "https://example.com/", false).is_err());
    }

    #[test]
    fn presets_are_offered_by_id() {
        let mut settings = Settings::default();
        let needed = translation_file(Path::new("/m"), &settings, false).unwrap();
        assert!(needed.url.unwrap().contains("unsloth/Qwen3.5-2B-GGUF"));
        settings.local_model = CUSTOM_MODEL.into();
        assert!(translation_file(Path::new("/m"), &settings, false).is_err());
    }
}
