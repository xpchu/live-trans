from types import SimpleNamespace

import numpy as np

from livetrans.__main__ import Pipeline, State
from livetrans.audio import BLOCK_SIZE, AudioError, Mixer
from livetrans.segmenter import Segmenter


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
    p.args = SimpleNamespace(file=None, asr_backend="mlx", asr_model=None, llama_server=None)
    p.state.current["asr_size"] = "1.7b"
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
