from livetrans.__main__ import State
from types import SimpleNamespace

from livetrans.translator import Translator, build_messages, extract_text, remember


def test_cache_marker_is_on_newest_finished_translation():
    messages = build_messages("new", [("a", "甲"), ("b", "乙")])
    assert [m["role"] for m in messages] == ["user", "assistant", "user", "assistant", "user"]
    assert messages[1]["content"] == "甲"
    assert messages[3]["content"] == [
        {"type": "text", "text": "乙", "cache_control": {"type": "ephemeral"}}
    ]
    assert messages[4]["content"] == "<transcript>\nnew\n</transcript>"


def test_first_request_has_no_history():
    assert build_messages("new", []) == [
        {"role": "user", "content": "<transcript>\nnew\n</transcript>"}
    ]


def test_history_grows_until_limit_then_keeps_newest_fifth():
    history = []
    for i in range(49):
        remember(history, str(i), str(i))
    assert len(history) == 49
    remember(history, "49", "49")
    assert [source for source, _ in history] == [str(i) for i in range(40, 50)]


def test_empty_translation_is_not_remembered():
    history = []
    remember(history, "a", "")
    assert history == []


REAL_RUN = Translator._run


def _idle_translator(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setattr(Translator, "_run", lambda self: None)
    return Translator("claude-haiku-5-5", "简体中文", State())


def test_short_partial_is_not_translated(monkeypatch):
    translator = _idle_translator(monkeypatch)
    translator.update_partial("hi")
    assert translator.partial == ""


def test_final_replaces_pending_partial(monkeypatch):
    translator = _idle_translator(monkeypatch)
    translator.update_partial("this sentence is unfinished")
    assert translator.partial == "this sentence is unfinished"
    entry = {"source": "this sentence is finished.", "translation": ""}
    translator.submit(entry)
    assert translator.partial == ""
    assert translator.finals == [entry]


def test_segment_keeps_partial_translation_until_final():
    state = State()
    state.set_live_translation("半句")
    entry = state.add_segment("half a sentence.")
    assert entry["translation"] == "半句"
    assert state.live_translation == ""
    state.finish_segment(entry, "整句。")
    assert state.snapshot()[0] == [{"source": "half a sentence.", "translation": "整句。"}]


def _text(text):
    return SimpleNamespace(type="text", text=text)


def test_extract_text_removes_blank_lines():
    message = SimpleNamespace(content=[_text("第一句。\n\n 第二句。 \n")])
    assert extract_text(message) == "第一句。\n第二句。"


def test_extract_text_discards_partial_answer_before_fallback():
    message = SimpleNamespace(content=[_text("半"), SimpleNamespace(type="fallback"), _text("完整。")])
    assert extract_text(message) == "完整。"


def _translator_whose_request_raises(monkeypatch, error):
    translator = _idle_translator(monkeypatch)

    def stream(**_):
        raise error

    translator.client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(stream=stream)))
    return translator


def test_missing_credentials_are_reported(monkeypatch):
    error = TypeError("Could not resolve authentication method. Expected one of api_key")
    translator = _translator_whose_request_raises(monkeypatch, error)
    translator._translate("hello", [{"source": "hello", "translation": ""}])
    assert "ANTHROPIC_API_KEY" in translator.state.error


def test_programming_error_is_not_reported_as_credentials(monkeypatch):
    translator = _translator_whose_request_raises(monkeypatch, TypeError("unexpected argument"))
    translator._translate_until_closed = lambda: translator._translate(
        "hello", [{"source": "hello", "translation": ""}]
    )
    REAL_RUN(translator)
    assert "unexpected argument" in translator.state.error
    assert "ANTHROPIC_API_KEY" not in translator.state.error


def test_changing_target_clears_history_and_changes_prompt(monkeypatch):
    translator = _idle_translator(monkeypatch)
    translator.history.append(("a", "甲"))
    translator.configure(target="English")
    translator._apply_config()
    assert translator.history == []
    assert "into English" in translator.system


def test_changing_model_keeps_history_and_updates_request(monkeypatch):
    translator = _idle_translator(monkeypatch)
    assert translator.request["thinking"] == {"type": "disabled"}
    translator.history.append(("a", "甲"))
    translator.configure(model="claude-sonnet-5-5")
    translator._apply_config()
    assert translator.history == [("a", "甲")]
    assert translator.request["model"] == "claude-sonnet-5-5"
    assert "thinking" not in translator.request
    assert translator.request["fallbacks"] == "default"


def test_transcript_for_copying():
    state = State()
    state.finish_segment(state.add_segment("one."), "一。")
    state.add_segment("two.")
    assert state.transcript() == "one.\n一。\ntwo."
    state.clear_entries()
    assert state.transcript() == ""
