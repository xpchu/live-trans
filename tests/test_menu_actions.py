"""The real menus: choosing an item has to reach the app, not just look right."""
import sys

import pytest

from livetrans.__main__ import State


def state():
    s = State()
    s.can_choose_input = s.can_translate = s.can_choose_asr = True
    s.current = {
        "mic": True, "system_audio": False, "device": None, "paused": False, "translate": True,
        "live_translate": True, "language": "auto", "target": "简体中文", "claude_model": "m",
        "claude_models": [], "thinking": "off", "provider": "claude", "asr_size": "1.7b",
    }
    return s


@pytest.fixture(autouse=True)
def no_devices(monkeypatch):
    monkeypatch.setattr("livetrans.window_model.input_devices", lambda: [])


@pytest.mark.skipif(sys.platform != "darwin", reason="the native Mac menu")
def test_mac_menu_items_still_work_once_the_menu_bar_is_installed(tmp_path):
    from AppKit import NSApplication

    from livetrans.overlay_mac import SubtitleWindow

    NSApplication.sharedApplication()
    window = SubtitleWindow(state(), tmp_path / "settings.json")
    window.install_menu()
    menu = window.build_menu()
    index = menu.indexOfItemWithTitle_("电脑声音")
    assert menu.itemAtIndex_(index).target().respondsToSelector_("choose:")
    menu.performActionForItemAtIndex_(index)
    assert window.state.commands.get_nowait() == ("system_audio", True)
    window.apply_language()  # installs the menu bar again
    menu = window.build_menu()
    fonts = menu.itemWithTitle_("字号").submenu()
    fonts.performActionForItemAtIndex_(fonts.numberOfItems() - 1)
    assert window.settings["font_size"] == 42


def test_qt_menu_items_work(tmp_path):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    from livetrans.overlay_qt import SubtitleWindow

    app = QApplication.instance() or QApplication([])
    window = SubtitleWindow(state(), tmp_path / "settings.json")
    menu = window._render_menu(window.menu_model())
    next(a for a in menu.actions() if a.text() == "电脑声音").trigger()
    assert window.state.commands.get_nowait() == ("system_audio", True)
    fonts = next(a for a in menu.actions() if a.text() == "字号").menu()
    fonts.actions()[-1].trigger()
    assert window.settings["font_size"] == 42
    assert app is not None


@pytest.mark.skipif(sys.platform != "darwin", reason="the native Mac window")
def test_mac_close_button_has_no_resize_handle_on_or_around_it(tmp_path):
    from AppKit import NSApplication

    from livetrans.overlay_mac import CloseButton, ResizeHandle, SubtitleWindow
    from livetrans.window_model import RIGHT, TOP

    NSApplication.sharedApplication()
    window = SubtitleWindow(state(), tmp_path / "settings.json")
    views = window.background.subviews()
    assert TOP | RIGHT not in [v.edges for v in views if isinstance(v, ResizeHandle)]
    size = window.background.bounds().size
    window.close_button.setHidden_(False)
    assert isinstance(window.background.hitTest_((size.width - 16, size.height - 12)), CloseButton)


def test_qt_close_button_has_no_resize_handle_on_or_around_it(tmp_path):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    from livetrans.overlay_qt import SubtitleWindow
    from livetrans.window_model import RIGHT, TOP

    app = QApplication.instance() or QApplication([])
    window = SubtitleWindow(state(), tmp_path / "settings.json")
    assert TOP | RIGHT not in [handle.edges for handle in window.handles]
    assert app is not None
