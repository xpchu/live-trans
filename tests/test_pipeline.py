import threading
from types import SimpleNamespace

import numpy as np

from livetrans.__main__ import Pipeline, State
from livetrans.audio import BLOCK_SIZE, AudioError, Mixer
from livetrans.segmenter import Segmenter
from livetrans.translation_providers import TranslationFailed, TranslationUnavailable


class FakeSource:
    def __init__(self, fails=False):
        self.running = False
        self.fails = fails
        self.starts = 0
        self.stops = 0

    def start(self):
        if self.fails:
            raise AudioError("打不开")
        self.running = True
        self.starts += 1

    def stop(self):
        self.running = False
        self.stops += 1


class FakeEngine:
    def __init__(self):
        self.closes = 0

    def close(self):
        self.closes += 1
        return ""


def pipeline(mic=True, system_audio=False, system_fails=False):
    p = Pipeline.__new__(Pipeline)
    p.args = SimpleNamespace(file=None)
    p.state = State()
    p.state.current = {"mic": mic, "system_audio": system_audio, "paused": False, "device": None}
    p.translator = None
    p.engine = FakeEngine()
    p.segmenter = Segmenter()
    p.mixer = Mixer()
    p.mic = FakeSource()
    p.system_audio = FakeSource(fails=system_fails)
    p._apply_sources()
    return p


def test_turning_one_source_on_leaves_the_other_running():
    p = pipeline()
    p._carry_out("system_audio", True)
    assert p.mic.starts == 1 and p.mic.stops == 0
    assert sorted(p.mixer.buffers) == ["mic", "system"]


def test_sentence_carries_on_while_a_source_remains():
    p = pipeline(system_audio=True)
    p._carry_out("mic", False)
    assert p.engine.closes == 0
    assert list(p.mixer.buffers) == ["system"]
    assert p.system_audio.starts == 1 and p.system_audio.stops == 0


def test_turning_off_the_last_source_ends_the_sentence_and_says_so():
    p = pipeline()
    p._carry_out("mic", False)
    assert p.engine.closes == 1
    assert "没有在听" in p.state.notice


def test_pause_stops_everything_and_resume_restarts_it():
    p = pipeline(system_audio=True)
    p._carry_out("paused", True)
    assert not p.mic.running and not p.system_audio.running
    assert p.engine.closes == 1
    assert p.state.notice == "已暂停"
    p._carry_out("paused", False)
    assert p.mic.running and p.system_audio.running
    assert p.state.notice == ""


def test_start_failure_turns_source_off_and_notice_expires(monkeypatch):
    p = pipeline(mic=False)
    monkeypatch.setattr(p.system_audio, "fails", True)
    p._carry_out("system_audio", True)
    assert p.state.current["system_audio"] is False
    assert p.state.notice == "打不开"
    assert not p.state.expire_notice()  # still within its time

    p.state.notice_expires = 0
    assert p.state.expire_notice()
    p._show_status()
    assert "没有在听" in p.state.notice


def test_status_notice_does_not_expire():
    p = pipeline(mic=False)
    assert "没有在听" in p.state.notice
    assert not p.state.expire_notice()


class FakeBackend:
    def __init__(self):
        self.stopped = False

    def shutdown(self):
        self.stopped = True


def model_pipeline(monkeypatch, make_backend):
    monkeypatch.setattr("livetrans.asr.make_backend", make_backend)
    p = pipeline()
    p.args = SimpleNamespace(file=None, asr_model=None, llama_server=None)
    p.state.current["asr_size"] = "1.7b"
    p.state.current["asr_engine"] = "mlx"
    p.backend = p.engine.backend = FakeBackend()
    return p


def test_switching_model_replaces_the_backend_and_drops_old_audio(monkeypatch):
    new = FakeBackend()
    loaded = []

    def make_backend(_kind, name, _server, _on_started):
        loaded.append(name)
        return new

    p = model_pipeline(monkeypatch, make_backend)
    old = p.backend
    p.mixer.put("mic", np.zeros(BLOCK_SIZE * 3, dtype=np.float32))
    p._carry_out("asr_size", "0.6b")
    assert loaded == ["mlx-community/Qwen3-ASR-0.6B-5bit"]
    assert old.stopped and p.backend is new and p.engine.backend is new
    assert p.state.current["asr_size"] == "0.6b"
    assert p.engine.closes == 1
    assert p.state.live_translation == ""
    assert p.mixer.read(timeout=0) == []


def test_model_that_fails_to_load_leaves_the_current_one_working(monkeypatch):
    def make_backend(*_):
        raise OSError("no network")

    p = model_pipeline(monkeypatch, make_backend)
    old = p.backend
    p._carry_out("asr_size", "0.6b")
    assert p.backend is old and not old.stopped
    assert p.state.current["asr_size"] == "1.7b"
    assert "no network" in p.state.notice
    assert p.state.live_translation == ""


def test_switching_engine_loads_the_same_size_on_the_neural_engine(monkeypatch):
    loaded = []

    def make_backend(kind, name, _server, _on_started):
        loaded.append((kind, name))
        return FakeBackend()

    p = model_pipeline(monkeypatch, make_backend)
    p._carry_out("asr_engine", "ane")
    assert loaded == [("ane", "qwen3-asr-1.7b")]
    assert p.state.current["asr_engine"] == "ane"
    assert "Neural Engine" in p.state.current["asr"]


def test_engine_that_fails_to_load_is_not_kept(monkeypatch):
    def make_backend(*_):
        raise RuntimeError("no models")

    p = model_pipeline(monkeypatch, make_backend)
    old = p.backend
    p._carry_out("asr_engine", "ane")
    assert p.backend is old and p.state.current["asr_engine"] == "mlx"
    assert "no models" in p.state.notice


class RecordingTranslator:
    def __init__(self):
        self.config = {}

    def configure(self, **config):
        self.config.update(config)

    def update_partial(self, _text):
        pass


def test_turning_translation_off_does_not_send_the_unfinished_sentence():
    p = pipeline()
    p.state.current["translate"] = True
    submitted = []
    p.translator = SimpleNamespace(submit=submitted.append, update_partial=lambda _: None)
    p.segmenter.add("This sentence never gets to finish")
    p._carry_out("translate", False)
    assert submitted == []
    assert p.state.current["translate"] is False
    assert [e["source"] for e in p.state.entries] == ["This sentence never gets to finish"]


def test_model_that_no_longer_exists_is_replaced():
    p = pipeline()
    p.translator = RecordingTranslator()
    p.state.current["claude_model"] = "claude-retired"
    p._carry_out("models", ("claude", [{"id": "claude-opus-9"}, {"id": "claude-haiku-9"}]))
    assert p.state.current["claude_model"] == "claude-haiku-9"
    assert p.translator.config == {"model": "claude-haiku-9"}
    assert len(p.state.current["claude_models"]) == 2


def test_existing_model_is_kept_when_the_list_arrives():
    p = pipeline()
    p.translator = RecordingTranslator()
    p.state.current["claude_model"] = "claude-opus-9"
    p._carry_out("models", ("claude", [{"id": "claude-opus-9"}, {"id": "claude-haiku-9"}]))
    assert p.state.current["claude_model"] == "claude-opus-9"
    assert p.translator.config == {}


def test_choosing_thinking_reaches_the_translator():
    p = pipeline()
    p.translator = RecordingTranslator()
    p._carry_out("thinking", "high")
    assert p.translator.config == {"thinking": "high"}
    assert p.state.current["thinking"] == "high"


class FakeProvider:
    def __init__(self, translate=None, models=None):
        self.translate_result = translate
        self.models = models

    def translate(self, *_):
        if isinstance(self.translate_result, Exception):
            raise self.translate_result
        return self.translate_result

    def list_models(self):
        if isinstance(self.models, Exception):
            raise self.models
        return self.models


def service_pipeline(monkeypatch, provider):
    p = pipeline()
    p.translator = SimpleNamespace(system="system", configure=lambda **_: None, update_partial=lambda _: None)
    p.state.current.update(provider="openai", openai_model="", openai_base_url="", service_status="", translate=True)
    monkeypatch.setattr("livetrans.translation_providers.make_provider", lambda *_, **__: provider)
    threads = []
    real_thread = threading.Thread
    monkeypatch.setattr("livetrans.__main__.threading.Thread", lambda **k: threads.append(real_thread(**k)) or threads[-1])
    p.finish_threads = lambda: [t.join() for t in threads]
    return p


def test_model_test_reports_success(monkeypatch):
    p = service_pipeline(monkeypatch, FakeProvider(translate="你好"))
    p._carry_out("test_model", None)
    p.finish_threads()
    assert p.state.current["service_status"].startswith("可用")
    assert "你好" in p.state.current["service_status"]


def test_model_test_reports_failure(monkeypatch):
    p = service_pipeline(monkeypatch, FakeProvider(translate=TranslationFailed("Key 无效")))
    p._carry_out("test_model", None)
    p.finish_threads()
    assert p.state.current["service_status"] == "不可用：Key 无效"


def test_fetching_on_request_reports_the_count(monkeypatch):
    p = service_pipeline(monkeypatch, FakeProvider(models=[{"id": "a"}]))
    p._carry_out("refresh_models", None)
    p.finish_threads()
    assert p.state.current["service_status"] == "已获取 1 个模型"
    assert p.state.commands.get() == ("models", ("openai", [{"id": "a"}]))


def test_fetching_on_request_reports_failure(monkeypatch):
    p = service_pipeline(monkeypatch, FakeProvider(models=TranslationUnavailable("404")))
    p._carry_out("refresh_models", None)
    p.finish_threads()
    assert p.state.current["service_status"] == "获取模型失败：404"


def test_fetching_at_startup_says_nothing(monkeypatch):
    p = service_pipeline(monkeypatch, FakeProvider(models=TranslationUnavailable("no key")))
    p._fetch_models()
    p.finish_threads()
    assert p.state.current["service_status"] == ""


def test_new_key_is_used_and_checked_at_once(monkeypatch):
    p = service_pipeline(monkeypatch, FakeProvider(models=[{"id": "a"}]))
    configured = {}
    p.translator = SimpleNamespace(system="s", configure=lambda **c: configured.update(c), update_partial=lambda _: None)
    p.state.current["translate"] = True
    p.state.problem_reported = True
    p._carry_out("api_key_changed", None)
    p.finish_threads()
    assert "provider" in configured
    assert p.state.problem_reported is False
    assert p.state.current["service_status"] == "已获取 1 个模型"


def test_new_key_reminds_that_translation_is_still_off(monkeypatch):
    p = service_pipeline(monkeypatch, FakeProvider(models=[{"id": "a"}]))
    p.state.current["translate"] = False
    p._carry_out("api_key_changed", None)
    p.finish_threads()
    assert "翻译字幕" in p.state.current["service_status"]



def test_choosing_apps_reaches_the_system_audio():
    p = pipeline()
    p.state.can_choose_apps = True
    chosen = []
    p.system_audio.choose_apps = chosen.append
    p.state.current.update(system_audio_from="all", system_audio_apps={"com.apple.Safari": "Safari"})
    p._carry_out("system_audio_from", "chosen")
    p._carry_out("system_audio_apps", {})
    p._carry_out("system_audio_from", "all")
    assert chosen == [["com.apple.Safari"], [], None]
