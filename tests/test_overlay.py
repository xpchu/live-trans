from livetrans.window_model import BOTTOM, LEFT, RIGHT, TOP, resized_frame
from livetrans.settings import DEFAULTS, load_settings, save_settings

FRAME = (100, 100, 800, 200)


def test_right_and_top_grow_without_moving_origin():
    assert resized_frame(FRAME, 50, 30, RIGHT | TOP, 300, 60) == (100, 100, 850, 230)


def test_left_and_bottom_keep_opposite_edges_fixed():
    assert resized_frame(FRAME, 50, 30, LEFT | BOTTOM, 300, 60) == (150, 130, 750, 170)


def test_cannot_shrink_below_minimum():
    x, y, width, height = resized_frame(FRAME, 5000, 5000, LEFT | BOTTOM, 300, 60)
    assert (width, height) == (300, 60)
    assert x + width == 900 and y + height == 300


def test_settings_round_trip(tmp_path):
    path = tmp_path / "sub" / "settings.json"
    settings = {
        **DEFAULTS,
        "language": "ja",
        "target": "English",
        "claude_model": "claude-sonnet-5-5",
        "device": "麦克风",
        "opacity": 0.3,
        "show_source": False,
        "frame": [1, 2, 3, 4],
    }
    save_settings(settings, path)
    assert load_settings(path) == settings


def test_invalid_settings_fall_back_to_defaults(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(
        '{"opacity": 7, "font_size": "big", "color": "pink", "frame": [1, "x"],'
        ' "language": "xx", "claude_model": 5, "thinking": "lots", "claude_models": "x", "device": 3, "show_source": "no",'
        ' "system_audio_from": "some", "system_audio_apps": {"a": 1}}'
    )
    assert load_settings(path) == DEFAULTS
    path.write_text("not json")
    assert load_settings(path) == DEFAULTS
    assert load_settings(tmp_path / "missing.json") == DEFAULTS
