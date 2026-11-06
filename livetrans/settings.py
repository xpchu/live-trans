"""Settings chosen in the subtitle window's menu, remembered between runs."""
import json
import os
import sys
from pathlib import Path

if sys.platform == "win32":
    _SETTINGS_DIR = Path(os.environ.get("APPDATA", Path.home())) / "live-trans"
else:
    _SETTINGS_DIR = Path.home() / "Library" / "Application Support" / "live-trans"
SETTINGS_DIR = _SETTINGS_DIR
SETTINGS_PATH = _SETTINGS_DIR / "settings.json"
CREDENTIALS_PATH = _SETTINGS_DIR / "credentials.json"
APP_VERSION = "1.0.0"

# Local speech recognition models: {backend: {size: (model, download size)}}.
ASR_MODELS = {
    "mlx": {
        "0.6b": ("mlx-community/Qwen3-ASR-0.6B-5bit", "0.8GB"),
        "1.7b": ("mlx-community/Qwen3-ASR-1.7B-5bit", "1.7GB"),
    },
    "llama": {
        "0.6b": ("ggml-org/Qwen3-ASR-0.6B-GGUF:Q8_0", "1GB"),
        "1.7b": ("ggml-org/Qwen3-ASR-1.7B-GGUF:Q8_0", "2.5GB"),
    },
}

# (menu label, value) for every setting that has a fixed list of choices.
OPTIONS = {
    "language": [
        ("自动检测", "auto"),
        ("English", "en"),
        ("中文", "zh"),
        ("日本語", "ja"),
        ("한국어", "ko"),
        ("Français", "fr"),
        ("Deutsch", "de"),
        ("Español", "es"),
        ("Русский", "ru"),
    ],
    "target": [
        ("简体中文", "简体中文"),
        ("繁體中文", "繁體中文"),
        ("English", "English"),
        ("日本語", "日本語"),
        ("한국어", "한국어"),
    ],
    "claude_model": [
        ("Haiku 5.5（最快最省）", "claude-haiku-5-5"),
        ("Sonnet 5.5（居中）", "claude-sonnet-5-5"),
        ("Opus 5.5（最强，较慢）", "claude-opus-5-5"),
    ],
    "asr_size": [("0.6B（更快）", "0.6b"), ("1.7B（更准）", "1.7b")],
    "provider": [("Claude", "claude"), ("OpenAI 兼容接口", "openai")],
    "opacity": [("10%", 0.1), ("30%", 0.3), ("50%", 0.5), ("65%", 0.65), ("80%", 0.8), ("不透明", 1.0)],
    "font_size": [("小", 20), ("较小", 24), ("中", 28), ("大", 34), ("特大", 42)],
    "color": [("白色", "white"), ("黄色", "yellow"), ("青色", "cyan"), ("绿色", "green")],
}

DEFAULTS = {
    "language": "auto",
    "target": "简体中文",
    "claude_model": "claude-haiku-5-5",
    "asr_size": "1.7b",
    "provider": "claude",
    "openai_model": "",
    "openai_base_url": "",
    "mic": True,
    "system_audio": False,
    "device": None,  # the system's default microphone
    "translate": True,
    "live_translate": True,
    "opacity": 0.65,
    "font_size": 28,
    "color": "white",
    "show_source": True,
    "frame": None,  # default position and size
}


def load_settings(path=SETTINGS_PATH):
    """Read saved settings, ignoring anything missing or invalid."""
    settings = dict(DEFAULTS)
    try:
        saved = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return settings
    if not isinstance(saved, dict):
        return settings
    for key, options in OPTIONS.items():
        if saved.get(key) in [value for _, value in options]:
            settings[key] = saved[key]
    for key in ("device", "openai_model", "openai_base_url"):
        if isinstance(saved.get(key), str):
            settings[key] = saved[key]
    for key in ("mic", "system_audio", "translate", "live_translate", "show_source"):
        if isinstance(saved.get(key), bool):
            settings[key] = saved[key]
    frame = saved.get("frame")
    if (
        isinstance(frame, list)
        and len(frame) == 4
        and all(isinstance(n, (int, float)) and not isinstance(n, bool) for n in frame)
    ):
        settings["frame"] = frame
    return settings


def save_settings(settings, path=SETTINGS_PATH):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(settings, ensure_ascii=False), encoding="utf-8")


def load_api_keys(path=CREDENTIALS_PATH):
    """API keys entered in the settings window: {"claude": ..., "openai": ...}."""
    try:
        saved = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(saved, dict):
        return {}
    return {name: key for name, key in saved.items() if isinstance(key, str) and key}


def save_api_key(name, key, path=CREDENTIALS_PATH):
    """Stored apart from the settings, readable only by this user."""
    keys = load_api_keys(path)
    keys[name] = key
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as f:
        os.chmod(path, 0o600)  # the file may predate this mode
        json.dump(keys, f)
