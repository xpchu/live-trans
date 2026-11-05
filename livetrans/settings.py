"""Settings chosen in the subtitle window's menu, remembered between runs."""
import json
from pathlib import Path

SETTINGS_PATH = Path.home() / "Library" / "Application Support" / "live-trans" / "settings.json"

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
    "opacity": [("10%", 0.1), ("30%", 0.3), ("50%", 0.5), ("65%", 0.65), ("80%", 0.8), ("不透明", 1.0)],
    "font_size": [("小", 20), ("较小", 24), ("中", 28), ("大", 34), ("特大", 42)],
    "color": [("白色", "white"), ("黄色", "yellow"), ("青色", "cyan"), ("绿色", "green")],
}

DEFAULTS = {
    "language": "auto",
    "target": "简体中文",
    "claude_model": "claude-haiku-5-5",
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
        saved = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return settings
    if not isinstance(saved, dict):
        return settings
    for key, options in OPTIONS.items():
        if saved.get(key) in [value for _, value in options]:
            settings[key] = saved[key]
    if isinstance(saved.get("device"), str):
        settings["device"] = saved["device"]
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
    path.write_text(json.dumps(settings, ensure_ascii=False))
