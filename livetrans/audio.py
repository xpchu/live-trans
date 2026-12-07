"""Audio inputs: the microphone, the computer's own sound, and mixing them into one stream."""
import sys
import threading
import time

import numpy as np
import sounddevice as sd

from .i18n import tr

SAMPLE_RATE = 16000
BLOCK_SIZE = 512  # the only chunk size Silero VAD accepts at 16 kHz
MAX_LAG_SAMPLES = 4000  # 0.25 s: how long to wait for a source that has gone quiet


class AudioError(Exception):
    """A source could not be started."""


class Mixer:
    """Combines whichever sources are active into fixed-size blocks.

    Sources deliver audio on their own threads and schedules. A source that stops
    delivering must not hold up the other, so after MAX_LAG_SAMPLES it counts as silent.
    """

    def __init__(self, block_size=BLOCK_SIZE, max_lag=MAX_LAG_SAMPLES):
        self.block_size = block_size
        self.max_lag = max_lag
        self.buffers = {}
        self.ended = False
        self.changed = threading.Condition()

    def set_active(self, names):
        with self.changed:
            self.buffers = {
                name: self.buffers.get(name, np.empty(0, dtype=np.float32)) for name in names
            }

    def put(self, name, samples):
        with self.changed:
            if name in self.buffers:
                self.buffers[name] = np.concatenate([self.buffers[name], samples])
                self.changed.notify()

    def end(self):
        """No more audio will arrive (the input was a file)."""
        with self.changed:
            self.ended = True
            self.changed.notify()

    def finished(self):
        with self.changed:
            return self.ended and not self._ready()

    def read(self, timeout):
        """Return the blocks available now, waiting up to `timeout` for the first."""
        with self.changed:
            if not self._ready() and not self.ended:
                self.changed.wait(timeout)
            blocks = []
            while self._ready():
                blocks.append(self._take_block())
            return blocks

    def _ready(self):
        lengths = [len(buffer) for buffer in self.buffers.values()]
        if not lengths:
            return False
        return min(lengths) >= self.block_size or max(lengths) >= self.block_size + self.max_lag

    def _take_block(self):
        block = np.zeros(self.block_size, dtype=np.float32)
        for name, buffer in self.buffers.items():
            part = buffer[: self.block_size]
            block[: len(part)] += part
            self.buffers[name] = buffer[self.block_size :]
        return np.clip(block, -1.0, 1.0)


def resolve_device(name):
    """Device index, exact name, or unique part of a name."""
    if name is None:
        return None
    if name.isdigit():
        return int(name)
    for index, device in enumerate(sd.query_devices()):
        # An exact match matters: "Background Music" is also a prefix of
        # "Background Music (UI Sounds)", which sounddevice would call ambiguous.
        if device["name"] == name and device["max_input_channels"] > 0:
            return index
    return name


def input_devices():
    """Names of every audio input. Windows lists each device once per audio API, so keep
    only those of the default API."""
    api = sd.query_hostapis(sd.default.hostapi)["devices"]
    return [
        d["name"]
        for d in sd.query_devices()
        if d["max_input_channels"] > 0 and d["index"] in api
    ]


class Microphone:
    def __init__(self, mixer, device=None):
        self.mixer = mixer
        self.device = device
        self.stream = None
        self.started_at = None
        self.heard_signal = False

    @property
    def running(self):
        return self.stream is not None

    def start(self):
        try:
            self.stream = sd.InputStream(
                samplerate=SAMPLE_RATE,
                channels=1,
                dtype="float32",
                blocksize=BLOCK_SIZE,
                device=resolve_device(self.device),
                callback=self._callback,
            )
            self.stream.start()
        except (sd.PortAudioError, ValueError) as e:
            self.stream = None
            raise AudioError(tr("无法打开麦克风 {device}：{error}", device=self.device or tr("系统默认"), error=e)) from e
        self.started_at = time.monotonic()
        self.heard_signal = False

    def stop(self):
        if self.stream:
            self.stream.stop()
            self.stream.close()
            self.stream = None

    def silent_for(self):
        """Seconds of nothing but zeros since starting, which usually means no permission."""
        if not self.stream or self.heard_signal:
            return 0
        return time.monotonic() - self.started_at

    def _callback(self, indata, _frames, _time, _status):
        samples = indata[:, 0].copy()
        self.heard_signal = self.heard_signal or bool(np.any(samples))
        self.mixer.put("mic", samples)


def can_choose_apps():
    """Whether the computer's sound can be limited to some apps, which needs a process tap."""
    if sys.platform != "darwin":
        return False
    from .system_audio_mac import taps_available

    return taps_available()


def audio_apps():
    from .system_audio_mac import audio_apps

    return audio_apps()


def make_system_audio(mixer):
    if sys.platform == "darwin":
        from .system_audio_mac import SystemAudio
    else:
        from .system_audio_windows import SystemAudio
    return SystemAudio(mixer)
