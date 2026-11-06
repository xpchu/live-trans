import sys

from livetrans.__main__ import State
from livetrans.settings import load_settings
from livetrans.window_model import Action, Header, Separator, Status, SubtitleController, Submenu, page_layout


class FakeWindow(SubtitleController):
    def __init__(self, state, path):
        super().__init__(state, path)
        self.appearance_changes = 0
        self.copied = None

    def frame_tuple(self):
        return (1, 2, 3, 4)

    def copy_text(self, text):
        self.copied = text

    def reset_frame(self):
        pass

    def open_settings(self, page=None):
        self.opened_settings = page

    def open_url(self, url):
        self.opened_url = url

    def apply_appearance(self):
        self.appearance_changes += 1


def window(tmp_path, **current):
    state = State()
    state.can_choose_input = True
    state.can_translate = True
    state.current = {
        "mic": True, "system_audio": False, "device": None, "paused": False, "translate": True,
        "live_translate": True, "language": "auto", "target": "简体中文",
        "claude_model": "claude-haiku-5-5", **current,
    }
    return FakeWindow(state, tmp_path / "settings.json")


def item(window_, title):
    return next(i for i in window_.menu_model() if getattr(i, "title", None) == title)


def test_menu_has_status_sections_and_quit_last(tmp_path):
    model = window(tmp_path).menu_model()
    assert isinstance(model[0], Status) and "麦克风" in model[0].title
    assert [i.title for i in model if isinstance(i, Header)] == ["听什么", "翻译", "字幕"]
    assert isinstance(model[-3], Separator)
    assert isinstance(model[-1], Action) and model[-1].title == "退出"


def test_toggle_sends_command_and_saves(tmp_path):
    w = window(tmp_path)
    item(w, "电脑声音").callback()
    assert w.state.commands.get() == ("system_audio", True)
    assert w.settings["system_audio"] is True
    assert (tmp_path / "settings.json").exists()


def test_submenu_marks_selection_and_choosing_works(tmp_path):
    w = window(tmp_path)
    models = item(w, "翻译模型")
    assert isinstance(models, Submenu)
    assert [a.checked for a in models.actions] == [True, False, False]
    models.actions[1].callback()
    assert w.state.commands.get() == ("claude_model", "claude-sonnet-5-5")


def test_translation_controls_disabled_when_translation_off(tmp_path):
    w = window(tmp_path, translate=False)
    assert item(w, "边说边翻译").enabled is False
    assert item(w, "翻译成").enabled is False
    assert item(w, "源语言").enabled is True


def test_appearance_change_reaches_the_window(tmp_path):
    w = window(tmp_path)
    item(w, "字号").actions[-1].callback()
    assert w.settings["font_size"] == 42
    assert w.appearance_changes == 1


def test_source_is_shown_anyway_when_translation_is_off(tmp_path):
    w = window(tmp_path, translate=False)
    w.settings["show_source"] = False
    assert w.showing_source() is True


def test_claude_model_menu_is_disabled_for_other_providers(tmp_path):
    assert item(window(tmp_path), "翻译模型").enabled is True
    assert item(window(tmp_path, provider="openai"), "翻译模型").enabled is False


def row(window_, title):
    rows = [r for page in window_.settings_pages() for group in page.groups for r in group.rows]
    return next(r for r in rows if r.title == title)


def test_api_key_is_saved_apart_from_settings_and_only_for_this_user(tmp_path):
    w = window(tmp_path, provider="claude")
    row(w, "API Key").on_change("  sk-secret  ")
    assert w.state.commands.get() == ("service", {})
    credentials = tmp_path / "credentials.json"
    assert "sk-secret" in credentials.read_text()
    if sys.platform != "win32":  # %APPDATA% is what keeps it private on Windows
        assert credentials.stat().st_mode & 0o077 == 0
    assert row(w, "API Key").value == "sk-secret"
    w.save()
    assert "sk-secret" not in (tmp_path / "settings.json").read_text()


def test_unchanged_key_sends_nothing(tmp_path):
    w = window(tmp_path, provider="claude")
    row(w, "API Key").on_change("")
    assert w.state.commands.empty()


def test_service_page_follows_the_provider(tmp_path):
    w = window(tmp_path, provider="openai", openai_model="m", openai_base_url="http://x/v1")
    assert row(w, "模型名").value == "m"
    assert row(w, "接口地址").value == "http://x/v1"
    row(w, "模型名").on_change("other")
    assert w.state.commands.get() == ("service", {"openai_model": "other"})
    assert w.settings["openai_model"] == "other"


def test_switching_provider_changes_the_layout_of_the_page(tmp_path):
    w = window(tmp_path, provider="claude")
    page = lambda: next(p for p in w.settings_pages() if p.title == "翻译")
    before = page_layout(page())
    w.state.current["provider"] = "openai"
    assert page_layout(page()) != before


def test_values_changing_keeps_the_layout(tmp_path):
    w = window(tmp_path, provider="claude")
    page = lambda: next(p for p in w.settings_pages() if p.title == "声音")
    before = page_layout(page())
    w.state.current["mic"] = False
    assert page_layout(page()) == before


def test_menu_opens_settings(tmp_path):
    w = window(tmp_path)
    item(w, "设置…").callback()
    assert w.opened_settings is None


def test_model_can_be_chosen_in_menu_and_settings(tmp_path):
    w = window(tmp_path, asr_size="1.7b")
    w.state.can_choose_asr = True
    assert row(w, "本地模型").enabled
    assert [a.title for a in item(w, "识别模型").actions] == ["0.6B（更快）", "1.7B（更准）"]
    row(w, "本地模型").on_change("0.6b")
    assert w.state.commands.get() == ("asr_size", "0.6b")


def test_model_named_on_the_command_line_cannot_be_changed(tmp_path):
    w = window(tmp_path, asr_size="1.7b")
    w.state.can_choose_asr = False
    assert not row(w, "本地模型").enabled
    assert not item(w, "识别模型").enabled


def test_failed_model_is_not_remembered(tmp_path):
    w = window(tmp_path, asr_size="1.7b")
    w.choose_runtime("asr_size", "0.6b")  # the worker then failed and kept 1.7b
    w.save()
    assert load_settings(tmp_path / "settings.json")["asr_size"] == "1.7b"


def test_settings_are_stored_as_utf8(tmp_path):
    path = tmp_path / "settings.json"
    w = window(tmp_path)
    w.settings["target"] = "繁體中文"
    w.save()
    assert path.read_bytes().decode("utf-8")
    assert load_settings(path)["target"] == "繁體中文"
