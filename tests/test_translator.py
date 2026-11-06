import pytest
from livetrans.translation_providers import (
    default_model,
    describe_model,
    thinking_request,
)
from livetrans.__main__ import State
from types import SimpleNamespace

from livetrans.translation_providers import ClaudeProvider, build_messages, extract_text
from livetrans.translator import Translator, remember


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


MODELS = {
    "claude-haiku-5-5": {"id": "claude-haiku-5-5", "efforts": ["low", "high"], "thinking_off": "disabled", "adaptive": True},
    "claude-sonnet-5-5": {"id": "claude-sonnet-5-5", "efforts": ["low", "high"], "thinking_off": "between_tools", "adaptive": True},
    "claude-opus-5-5": {"id": "claude-opus-5-5", "efforts": ["low", "high"], "thinking_off": None, "adaptive": True},
    "old-no-effort": {"id": "old-no-effort", "efforts": [], "thinking_off": "disabled", "adaptive": False},
    "old-no-adaptive": {"id": "old-no-adaptive", "efforts": ["low"], "thinking_off": "disabled", "adaptive": False},
}


def _idle_translator(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setattr(Translator, "_run", lambda self: None)
    provider = ClaudeProvider("claude-haiku-5-5")
    provider.described.update(MODELS)
    return Translator(provider, "简体中文", State())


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

    translator.provider.client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(stream=stream)))
    return translator


def test_missing_credentials_are_reported(monkeypatch):
    error = TypeError("Could not resolve authentication method. Expected one of api_key")
    translator = _translator_whose_request_raises(monkeypatch, error)
    entry = {"source": "hello", "translation": ""}
    translator._translate("hello", [entry])
    assert "API Key" in translator.state.notice
    assert translator.state.wants_settings
    assert translator.state.error is None
    assert entry["translation"] == "[未翻译]"


def test_missing_credentials_stop_the_app_when_nothing_can_fix_them(monkeypatch):
    error = TypeError("Could not resolve authentication method. Expected one of api_key")
    translator = _translator_whose_request_raises(monkeypatch, error)
    translator.state.interactive = False
    translator._translate("hello", [{"source": "hello", "translation": ""}])
    assert "API Key" in translator.state.error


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
    assert translator.provider._request()["thinking"] == {"type": "disabled"}
    assert "fallbacks" not in translator.provider._request()
    translator.history.append(("a", "甲"))
    translator.configure(model="claude-sonnet-5-5")
    translator._apply_config()
    assert translator.history == [("a", "甲")]
    assert translator.provider._request()["model"] == "claude-sonnet-5-5"
    assert translator.provider._request()["thinking"] == {"type": "between_tools"}
    assert translator.provider._request()["fallbacks"] == "default"


def test_changing_thinking_applies_to_the_next_request(monkeypatch):
    translator = _idle_translator(monkeypatch)
    translator.configure(thinking="high")
    translator._apply_config()
    request = translator.provider._request()
    assert request["thinking"] == {"type": "adaptive"}
    assert request["output_config"] == {"effort": "high"}


@pytest.mark.parametrize("name, choice, expected", [
    ("claude-haiku-5-5", "off", {"thinking": {"type": "disabled"}, "output_config": {"effort": "low"}}),
    ("claude-sonnet-5-5", "off", {"thinking": {"type": "between_tools"}, "output_config": {"effort": "low"}}),
    # Cannot turn thinking off, so the least thinking it can do, and no field it would reject.
    ("claude-opus-5-5", "off", {"thinking": {"type": "adaptive"}, "output_config": {"effort": "low"}}),
    ("claude-opus-5-5", "high", {"thinking": {"type": "adaptive"}, "output_config": {"effort": "high"}}),
    # A level saved for another model that this one lacks.
    ("claude-opus-5-5", "max", {"thinking": {"type": "adaptive"}, "output_config": {"effort": "low"}}),
    ("old-no-effort", "high", {"thinking": {"type": "disabled"}}),
    ("old-no-adaptive", "low", {"output_config": {"effort": "low"}}),
])
def test_requests_fit_what_each_model_can_do(name, choice, expected):
    assert thinking_request(MODELS[name], choice) == expected


def test_describe_model_reads_the_capabilities():
    capabilities = {
        "effort": {"low": {"supported": True}, "max": {"supported": False}, "high": {"supported": True}},
        "thinking": {"types": {
            "disabled": {"supported": False}, "between_tools": {"supported": True}, "adaptive": {"supported": True},
        }},
    }
    model = SimpleNamespace(
        id="m", display_name="M", model_dump=lambda mode: {"capabilities": capabilities}
    )
    assert describe_model(model) == {
        "id": "m", "name": "M", "efforts": ["low", "high"], "thinking_off": "between_tools", "adaptive": True,
    }


def test_describe_model_without_capabilities_sends_nothing_special():
    model = SimpleNamespace(id="m", display_name="M", model_dump=lambda mode: {})
    assert thinking_request(describe_model(model), "off") == {}


def test_default_model_prefers_the_newest_haiku():
    assert default_model([{"id": "claude-opus-9"}, {"id": "claude-haiku-9"}, {"id": "claude-haiku-8"}]) == "claude-haiku-9"
    assert default_model([{"id": "claude-opus-9"}]) == "claude-opus-9"
    assert default_model([]) is None


def test_transcript_for_copying():
    state = State()
    state.finish_segment(state.add_segment("one."), "一。")
    state.add_segment("two.")
    assert state.transcript() == "one.\n一。\ntwo."
    state.clear_entries()
    assert state.transcript() == ""


class _ScriptedProvider:
    def __init__(self, answer):
        self.answer = answer

    def translate(self, system, text, history, final, should_cancel):
        return self.answer


def test_nothing_to_translate_leaves_no_subtitle_or_history(monkeypatch):
    monkeypatch.setattr(Translator, "_run", lambda self: None)
    state = State()
    translator = Translator(_ScriptedProvider("…"), "简体中文", state)
    entry = state.add_segment("Um, uh.")
    translator._translate("Um, uh.", [entry])
    assert entry["translation"] == ""
    assert translator.history == []


def test_is_configured_knows_what_each_service_needs():
    from livetrans.translation_providers import is_configured

    claude = {"provider": "claude", "openai_model": "", "openai_base_url": ""}
    assert not is_configured(claude, {}, {})
    assert is_configured(claude, {"claude": "k"}, {})
    assert is_configured(claude, {}, {"ANTHROPIC_API_KEY": "k"})
    openai = {"provider": "openai", "openai_model": "m", "openai_base_url": ""}
    assert not is_configured(openai, {}, {})
    assert is_configured(openai, {"openai": "k"}, {})
    assert is_configured({**openai, "openai_base_url": "http://x/v1"}, {}, {})
    assert not is_configured({**openai, "openai_model": ""}, {"openai": "k"}, {})


def test_make_provider_reports_a_missing_model_when_used():
    from livetrans.translation_providers import TranslationFailed, make_provider

    provider = make_provider({"provider": "openai", "openai_model": "", "openai_base_url": ""}, {})
    with pytest.raises(TranslationFailed, match="模型名"):
        provider.translate("", "", [], True, lambda: False)
