import numpy as np

from livetrans.asr_llama import (
    LlamaBackend,
    MAX_WINDOW_SECONDS,
    LlamaUtterance,
    agreed_prefix,
    parse_answer,
    wav_base64,
)
from livetrans.audio import SAMPLE_RATE


def test_parse_answer():
    assert parse_answer("language English<asr_text>Hello there.") == "Hello there."
    assert parse_answer("language None<asr_text>") == ""
    assert parse_answer("no marker") == ""


def test_agreed_prefix_does_not_end_inside_a_word():
    assert agreed_prefix("the cat sat", "the car sat") == "the "
    assert agreed_prefix("the cat", "the cat sat") == "the cat"
    assert agreed_prefix("今天天气", "今天天汽") == "今天天"
    assert agreed_prefix("", "anything") == ""


def test_wav_encoding_survives_out_of_range_samples():
    assert wav_base64(np.array([2.0, -2.0, 0.0], dtype=np.float32))


class FakeRecognizer:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    def __call__(self, samples, language):
        self.calls.append(len(samples))
        return self.answers.pop(0)


def block(seconds):
    return np.zeros(int(seconds * SAMPLE_RATE), dtype=np.float32)


def utterance(recognizer, chunk=1.0):
    return LlamaUtterance(recognizer, "en", chunk, clock=lambda: 0)


def test_text_is_stable_only_once_two_results_agree():
    u = utterance(FakeRecognizer("Good morning", "Good morning every", "Good morning everyone."))
    u.feed(block(1))
    assert u.text == "Good morning" and u.stable_text == ""
    u.feed(block(1))
    assert u.stable_text == "Good morning"
    u.feed(block(1))
    assert u.stable_text == "Good morning "
    assert u.text == "Good morning everyone."


def test_stable_text_never_shrinks():
    u = utterance(FakeRecognizer("one two", "one two three", "one"))
    for _ in range(3):
        u.feed(block(1))
    assert u.stable_text == "one two"
    assert u.text == "one"


def test_no_decode_before_a_chunk_of_new_audio():
    recognizer = FakeRecognizer("a", "b")
    u = utterance(recognizer)
    u.feed(block(0.5))
    assert recognizer.calls == []
    u.feed(block(0.5))
    assert len(recognizer.calls) == 1


def test_finish_decodes_the_tail():
    recognizer = FakeRecognizer("Hello", "Hello world.")
    u = utterance(recognizer)
    u.feed(block(1))
    u.feed(block(0.3))
    assert u.finish() == "Hello world."
    assert recognizer.calls[-1] == int(1.3 * SAMPLE_RATE)


def test_long_utterance_is_committed_in_windows():
    recognizer = FakeRecognizer("first part", "second part")
    u = utterance(recognizer, chunk=MAX_WINDOW_SECONDS)
    u.feed(block(MAX_WINDOW_SECONDS))
    assert u.window_samples == 0 and u.committed == "first part"
    u.feed(block(MAX_WINDOW_SECONDS))
    assert u.committed == "first part second part"


def test_slow_recognizer_decodes_less_often():
    times = iter([0.0, 3.0])
    u = LlamaUtterance(FakeRecognizer("a"), "en", 1.0, clock=lambda: next(times))
    u.feed(block(1))
    assert u.next_decode_at == SAMPLE_RATE + 2 * 3 * SAMPLE_RATE


def test_server_starts_without_the_prompt_cache(monkeypatch, tmp_path):
    commands = []

    class FakeProcess:
        def poll(self):
            return None

    def fake_popen(command, **kwargs):
        commands.append(command)
        return FakeProcess()

    monkeypatch.setattr("livetrans.asr_llama.subprocess.Popen", fake_popen)
    monkeypatch.setattr("livetrans.asr_llama.tempfile.gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr("livetrans.asr_llama.LlamaBackend._wait_until_ready", lambda self: None)

    LlamaBackend("some/model", "llama-server")

    arguments = commands[0]
    assert arguments[arguments.index("--cache-ram") + 1] == "0"
