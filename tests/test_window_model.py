from livetrans.__main__ import State
from livetrans.i18n import set_language
from livetrans.key_store import KeyStoreError
from livetrans.settings import load_settings
from livetrans.window_model import Slider, Action, Header, Separator, Status, SubtitleController, Submenu, merge_short_rows, page_layout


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

    def apply_language(self):
        self.language_changes = getattr(self, "language_changes", 0) + 1

    def open_settings(self, page=None):
        self.opened_settings = page

    def open_url(self, url):
        self.opened_url = url

    def apply_appearance(self):
        self.appearance_changes += 1


MODELS = [
    {"id": "claude-opus-5-5", "name": "Opus 5.5", "efforts": ["low", "high", "max"], "thinking_off": None, "adaptive": True},
    {"id": "claude-haiku-5-5", "name": "Haiku 5.5", "efforts": ["low", "high"], "thinking_off": "disabled", "adaptive": True},
    {"id": "claude-old", "name": "Old", "efforts": [], "thinking_off": "disabled", "adaptive": False},
]


def window(tmp_path, **current):
    state = State()
    state.can_choose_input = True
    state.can_translate = True
    state.current = {
        "mic": True, "system_audio": False, "device": None, "paused": False, "translate": True,
        "live_translate": True, "language": "auto", "target": "简体中文",
        "claude_model": "claude-haiku-5-5", "thinking": "off", "claude_models": MODELS, **current,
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
    assert [a.checked for a in models.actions] == [False, True, False]
    models.actions[0].callback()
    assert w.state.commands.get() == ("claude_model", "claude-opus-5-5")


def test_appearance_change_reaches_the_window(tmp_path):
    w = window(tmp_path)
    item(w, "字号").actions[-1].callback()
    assert w.settings["font_size"] == 42
    assert w.appearance_changes == 1


def test_source_is_shown_anyway_when_translation_is_off(tmp_path):
    w = window(tmp_path, translate=False)
    w.settings["show_source"] = False
    assert w.showing_source() is True


def test_translate_switch_closes_and_reopens_the_subtitles(tmp_path):
    w = window(tmp_path)
    shown = []
    w.set_window_visible = shown.append
    w.choose_translate(False)
    assert shown == [False] and w.subtitles_closed() is True
    assert [w.state.commands.get_nowait() for _ in range(2)] == [("translate", False), ("paused", True)]
    w.choose_translate(True)
    assert shown == [False, True] and w.subtitles_closed() is False
    assert [w.state.commands.get_nowait() for _ in range(2)] == [("translate", True), ("paused", False)]


def test_reopening_stays_paused_if_it_was_paused_by_hand(tmp_path):
    w = window(tmp_path)
    w.state.current["paused"] = True
    w.set_window_visible = lambda _visible: None
    w.choose_translate(False)
    w.choose_translate(True)
    assert [w.state.commands.get_nowait() for _ in range(2)] == [("translate", False), ("translate", True)]
    assert w.state.commands.empty()


def test_subtitles_are_not_closed_when_started_without_translation(tmp_path):
    w = window(tmp_path)
    w.state.can_translate = False
    w.settings["translate"] = False
    assert w.subtitles_closed() is False


def test_starting_with_subtitles_closed_resumes_when_opened(tmp_path):
    w = window(tmp_path, paused=True, translate=False)
    w.set_window_visible = lambda _visible: None
    w.choose_translate(True)
    assert [w.state.commands.get_nowait() for _ in range(2)] == [("translate", True), ("paused", False)]


def test_claude_model_menu_is_disabled_for_other_providers(tmp_path):
    assert item(window(tmp_path), "翻译模型").enabled is True
    assert item(window(tmp_path, provider="openai"), "翻译模型").enabled is False


def row(window_, title):
    rows = [r for page in window_.settings_pages() for group in page.groups for r in group.rows]
    return next(r for r in rows if r.title == title)


def test_api_key_goes_to_the_key_store_and_not_the_settings(tmp_path, backend):
    w = window(tmp_path, provider="claude")
    row(w, "API Key").on_change("  sk-secret  ")
    assert w.state.commands.get() == ("api_key_changed", None)
    assert backend.passwords[("LiveTrans", "claude")] == "sk-secret"
    assert row(w, "API Key").value == "sk-secret"
    w.save()
    assert not [p.name for p in tmp_path.iterdir() if "sk-secret" in p.read_text(encoding="utf-8")]


def test_key_that_cannot_be_stored_is_reported_and_not_kept(tmp_path, monkeypatch):
    w = window(tmp_path, provider="claude")

    def refuse(*_):
        raise KeyStoreError("no")

    monkeypatch.setattr("livetrans.window_model.save_api_key", refuse)
    row(w, "API Key").on_change("sk-secret")
    assert w.state.notice == "no"
    assert w.state.current["service_status"] == "no"
    assert row(w, "API Key").value == ""
    assert w.state.commands.empty()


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


def test_choosing_language_changes_menu_and_pages_and_is_saved(tmp_path):
    w = window(tmp_path, provider="claude")
    item(w, "界面语言").actions[2].callback()
    try:
        assert w.language_changes == 1
        assert "Quit" in [getattr(i, "title", None) for i in w.menu_model()]
        pages = w.settings_pages()
        assert [p.title for p in pages] == ["Sound", "Translation", "Subtitles", "About"]
        titles = [r.title for g in pages[1].groups for r in g.rows]
        assert "Source Language" in titles
        assert load_settings(tmp_path / "settings.json")["ui_language"] == "en"
    finally:
        set_language("zh")


def test_models_come_from_the_service_with_the_newest_haiku_recommended(tmp_path):
    w = window(tmp_path, provider="claude")
    assert [label for label, _ in row(w, "模型").options] == ["Opus 5.5", "Haiku 5.5（推荐）", "Old"]
    assert [a.title for a in item(w, "翻译模型").actions] == ["Opus 5.5", "Haiku 5.5（推荐）", "Old"]


def test_selected_model_is_listed_before_the_service_has_answered(tmp_path):
    w = window(tmp_path, provider="claude", claude_models=[])
    assert row(w, "模型").options == [("claude-haiku-5-5", "claude-haiku-5-5")]
    assert "思考强度" not in [getattr(i, "title", None) for i in w.menu_model()]


def test_thinking_is_a_slider_with_off_recommended(tmp_path):
    w = window(tmp_path, provider="claude")
    slider = row(w, "思考强度")
    assert isinstance(slider, Slider)
    assert slider.options == [("关闭（推荐）", "off"), ("低", "low"), ("高", "high")]
    assert slider.value == "off"
    slider.on_change("high")
    assert w.state.commands.get() == ("thinking", "high")


def test_model_that_cannot_turn_thinking_off_does_not_offer_it(tmp_path):
    w = window(tmp_path, provider="claude", claude_model="claude-opus-5-5")
    slider = row(w, "思考强度")
    assert [value for _, value in slider.options] == ["low", "high", "max"]
    assert slider.options[0][0] == "低（推荐）"
    assert slider.value == "low"  # the saved "off" cannot apply here


def test_model_with_nothing_to_choose_has_no_thinking_control(tmp_path):
    w = window(tmp_path, provider="claude", claude_model="claude-old")
    assert "思考强度" not in [r.title for p in w.settings_pages() for g in p.groups for r in g.rows]
    assert "思考强度" not in [getattr(i, "title", None) for i in w.menu_model()]


def test_models_are_remembered_for_the_next_start(tmp_path):
    w = window(tmp_path)
    w.save()
    assert [m["id"] for m in load_settings(tmp_path / "settings.json")["claude_models"]] == [m["id"] for m in MODELS]


def test_openai_service_offers_its_models_and_a_thinking_slider(tmp_path):
    w = window(tmp_path, provider="openai", openai_model="a", openai_base_url="", openai_models=[{"id": "a", "name": "a"}])
    assert row(w, "服务提供的模型").options == [("a", "a")]
    slider = row(w, "思考强度")
    assert isinstance(slider, Slider)
    assert slider.value == "off"
    assert [value for _, value in slider.options][:3] == ["default", "off", "minimal"]
    slider.on_change("high")
    assert w.state.commands.get() == ("openai_thinking", "high")
    assert w.settings["openai_thinking"] == "high"


def test_both_services_can_fetch_and_test_and_show_the_result(tmp_path):
    for provider in ("claude", "openai"):
        w = window(tmp_path, provider=provider, openai_model="a", openai_base_url="", service_status="")
        assert "结果" not in [r.title for p in w.settings_pages() for g in p.groups for r in g.rows]
        row(w, "模型列表").callback()
        assert w.state.commands.get() == ("refresh_models", None)
        row(w, "模型测试").callback()
        assert w.state.commands.get() == ("test_model", None)
        w.state.current["service_status"] = "可用"
        assert row(w, "结果").value == "可用"


def test_translation_choices_can_be_made_while_translation_is_off(tmp_path):
    w = window(tmp_path, translate=False, provider="claude")
    for title in ("模型", "思考强度", "翻译成", "边说边翻译"):
        assert row(w, title).enabled, title
    assert item(w, "翻译模型").enabled
    assert row(w, "翻译字幕").value is False


def test_translation_choices_are_unavailable_when_started_without_translation(tmp_path):
    w = window(tmp_path, provider="claude")
    w.state.can_translate = False
    assert not row(w, "模型").enabled
    assert not row(w, "API Key").enabled


def test_short_sentences_share_a_line():
    rows = [("Yes.", "是的。"), ("Right.", "对。"), ("OK.", "好。")]
    assert merge_short_rows(rows, 40) == [("Yes. Right. OK.", "是的。对。好。")]


def test_long_sentences_keep_their_own_line():
    long = "A sentence that is much too long to share a line."
    rows = [("Yes.", "是的。"), (long, "很长的一句话"), ("OK.", "好。")]
    assert merge_short_rows(rows, 40) == rows


def test_merging_stops_when_either_language_would_not_fit():
    rows = [("Yes.", "这是一句已经相当长的中文翻译。"), ("OK.", "这也是一句相当长的中文翻译。")]
    assert merge_short_rows(rows, 40) == rows


def test_short_lines_within_one_translation_are_merged():
    assert merge_short_rows([("Yes. OK.", "是的。\n好。")], 40) == [("Yes. OK.", "是的。好。")]


def test_sentence_still_being_translated_does_not_join_another():
    rows = [("Yes.", "是的。"), ("OK.", "")]
    assert merge_short_rows(rows, 40) == rows


def test_sources_are_merged_when_nothing_is_being_translated():
    assert merge_short_rows([("Yes.", ""), ("OK.", "")], 40, translating=False) == [("Yes. OK.", "")]


def test_source_length_does_not_matter_when_it_is_hidden():
    rows = [("A very long source sentence, far past the limit.", "是的。"), ("OK.", "好。")]
    merged = merge_short_rows(rows, 40, show_source=False)
    assert [translation for _, translation in merged] == ["是的。好。"]


def test_narrow_window_limits_merging(tmp_path):
    w = window(tmp_path)
    w.settings["font_size"] = 28
    entries = [{"source": "Yes.", "translation": "是的。"}, {"source": "OK.", "translation": "好。"}]
    assert len(w.display_rows(entries, 1000)) == 1
    assert len(w.display_rows(entries, 90)) == 2


def apps_group(w):
    sound = w.settings_pages()[0]
    return next((g for g in sound.groups if g.title == "电脑声音"), None)


def test_app_choice_is_offered_only_with_process_taps(tmp_path):
    w = window(tmp_path, system_audio_from="all", system_audio_apps={})
    assert apps_group(w) is None
    w.state.can_choose_apps = True
    group = apps_group(w)
    assert [row.title for row in group.rows] == ["听哪些 app"]  # no app list while hearing them all


def test_chosen_apps_list_running_and_saved_apps(tmp_path, monkeypatch):
    monkeypatch.setattr("livetrans.window_model.audio_apps", lambda: [
        {"bundle": "com.apple.Safari", "name": "Safari", "playing": True},
        {"bundle": "com.apple.mail", "name": "Mail", "playing": False},
    ])
    w = window(tmp_path, system_audio_from="chosen", system_audio_apps={"com.closed.App": "Closed"})
    w.state.can_choose_apps = True
    w.refresh_audio_apps()
    rows = apps_group(w).rows
    assert [(row.title, getattr(row, "value", None)) for row in rows[1:-1]] == [
        ("Closed", True), ("Mail", False), ("Safari（正在出声）", False),
    ]
    rows[3].on_change(True)
    assert w.state.commands.get() == ("system_audio_apps", {"com.closed.App": "Closed", "com.apple.Safari": "Safari"})
    assert load_settings(tmp_path / "settings.json")["system_audio_apps"]["com.apple.Safari"] == "Safari"
