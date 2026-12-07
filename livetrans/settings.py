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
CREDENTIALS_PATH = _SETTINGS_DIR / "credentials.json"  # only where earlier versions kept keys
APP_VERSION = "1.0.0"

THINKING_OFF = "off"
# How hard a Claude model may think, weakest first. Each model supports some of these.
EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")

SERVICE_DEFAULT = "default"
# OpenAI's reasoning_effort, which compatible services follow to varying degrees. No service
# says which values a model accepts, so all are on offer and a refusal is handled when it comes.
OPENAI_THINKING = (SERVICE_DEFAULT, THINKING_OFF, "minimal", *EFFORT_LEVELS)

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
    # Folders in SETTINGS_DIR/ane-models, from ios/tools/convert_all.py. Nothing downloads them yet.
    "ane": {
        "0.6b": ("qwen3-asr-0.6b", "1GB"),
        "1.7b": ("qwen3-asr-1.7b", "2.5GB"),
    },
}
# Where the recognizer runs on an Apple Silicon Mac. Elsewhere it is always llama.cpp.
MAC_ENGINES = ("mlx", "ane")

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
    "ui_language": [("跟随系统", "auto"), ("简体中文", "zh"), ("English", "en")],
    "asr_size": [("0.6B（更快）", "0.6b"), ("1.7B（更准）", "1.7b")],
    "asr_engine": [("GPU（更快）", "mlx"), ("神经网络引擎（省电）", "ane")],
    "provider": [("Claude", "claude"), ("OpenAI 兼容接口", "openai")],
    "system_audio_from": [("所有 app", "all"), ("选中的 app", "chosen")],
    "opacity": [("10%", 0.1), ("30%", 0.3), ("50%", 0.5), ("65%", 0.65), ("80%", 0.8), ("不透明", 1.0)],
    "font_size": [("小", 20), ("较小", 24), ("中", 28), ("大", 34), ("特大", 42)],
    "color": [("白色", "white"), ("黄色", "yellow"), ("青色", "cyan"), ("绿色", "green")],
}

DEFAULTS = {
    "ui_language": "zh",
    "language": "auto",
    "target": "简体中文",
    "claude_model": "claude-haiku-5-5",  # the list to choose from comes from the service
    "claude_models": [],  # that list as last seen, so it is there before the service answers
    "thinking": THINKING_OFF,
    "openai_thinking": THINKING_OFF,
    "asr_size": "1.7b",
    "asr_engine": "mlx",
    "provider": "claude",
    "openai_model": "",
    "openai_base_url": "",
    "mic": True,
    "system_audio": False,
    "system_audio_from": "all",
    "system_audio_apps": {},  # {bundle id: name} to hear when system_audio_from is "chosen"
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
    if saved.get("thinking") in (THINKING_OFF, *EFFORT_LEVELS):
        settings["thinking"] = saved["thinking"]
    if saved.get("openai_thinking") in OPENAI_THINKING:
        settings["openai_thinking"] = saved["openai_thinking"]
    models = saved.get("claude_models")
    if isinstance(models, list) and all(isinstance(m, dict) and isinstance(m.get("id"), str) for m in models):
        settings["claude_models"] = models
    for key in ("device", "claude_model", "openai_model", "openai_base_url"):
        if isinstance(saved.get(key), str):
            settings[key] = saved[key]
    for key in ("mic", "system_audio", "translate", "live_translate", "show_source"):
        if isinstance(saved.get(key), bool):
            settings[key] = saved[key]
    apps = saved.get("system_audio_apps")
    if isinstance(apps, dict) and all(isinstance(k, str) and isinstance(v, str) for k, v in apps.items()):
        settings["system_audio_apps"] = apps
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
