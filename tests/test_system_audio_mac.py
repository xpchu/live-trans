import threading

import numpy as np

from livetrans.audio import Mixer
from livetrans.system_audio_mac import TapAudio


class FakeOutput:
    def __init__(self, chunks):
        self.chunks = list(chunks)

    def readline(self):
        return self.chunks.pop(0)

    def read1(self, _size):
        return self.chunks.pop(0) if self.chunks else b""


class FakeProcess:
    def __init__(self, chunks):
        self.stdout = FakeOutput(chunks)

    def wait(self):
        return 1


def test_samples_split_between_reads_are_joined():
    samples = np.arange(6, dtype=np.float32)
    data = samples.tobytes()
    mixer = Mixer(block_size=6)
    mixer.set_active(["system"])
    started = threading.Event()
    TapAudio(mixer)._read(FakeProcess([b"ready\n", data[:5], data[5:14], data[14:]]), started)
    assert started.is_set()
    assert np.array_equal(mixer.read(0)[0], np.clip(samples, -1, 1))


def test_a_helper_that_fails_reads_nothing():
    mixer = Mixer(block_size=1)
    mixer.set_active(["system"])
    started = threading.Event()
    TapAudio(mixer)._read(FakeProcess([b""]), started)
    assert started.is_set() and mixer.read(0) == []


class FakeInput:
    def __init__(self):
        self.lines = []

    def write(self, data):
        self.lines.append(data)

    def flush(self):
        pass


def test_choosing_apps_tells_a_running_helper():
    audio = TapAudio(Mixer())
    audio.process = FakeProcess([])
    audio.process.stdin = FakeInput()
    audio.choose_apps(["b", "a"])
    audio.choose_apps(None)
    assert audio.process.stdin.lines == [b'{"apps": ["a", "b"]}\n', b'{"apps": null}\n']
