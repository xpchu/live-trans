"""Audio inputs: the microphone, the computer's own sound, and mixing them into one stream."""
import threading
import time

import numpy as np
import sounddevice as sd

SAMPLE_RATE = 16000
BLOCK_SIZE = 512  # the only chunk size Silero VAD accepts at 16 kHz
MAX_LAG_SAMPLES = 4000  # 0.25 s: how long to wait for a source that has gone quiet
SYSTEM_AUDIO_START_TIMEOUT = 15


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
    """Names of every audio input."""
    return [d["name"] for d in sd.query_devices() if d["max_input_channels"] > 0]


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
            raise AudioError(f"无法打开麦克风 {self.device or '系统默认'}：{e}") from e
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


class SystemAudio:
    """The computer's own sound, through ScreenCaptureKit. Needs no virtual audio device."""

    def __init__(self, mixer):
        self.mixer = mixer
        self.stream = None
        self.output = None

    @property
    def running(self):
        return self.stream is not None

    def start(self):
        import CoreMedia
        import ScreenCaptureKit as sck

        content = self._wait_for(
            sck.SCShareableContent.getShareableContentWithCompletionHandler_, 2
        )
        displays = content.displays()
        if not displays:
            raise AudioError("找不到可以采集声音的显示器")

        config = sck.SCStreamConfiguration.alloc().init()
        config.setCapturesAudio_(True)
        config.setSampleRate_(SAMPLE_RATE)
        config.setChannelCount_(1)
        config.setExcludesCurrentProcessAudio_(True)
        # A stream has to capture video too, so keep that as cheap as possible.
        config.setWidth_(2)
        config.setHeight_(2)
        config.setMinimumFrameInterval_(CoreMedia.CMTimeMake(1, 1))
        config.setShowsCursor_(False)

        content_filter = sck.SCContentFilter.alloc().initWithDisplay_excludingWindows_(displays[0], [])
        self.output = _make_stream_output(self.mixer)
        self.stream = sck.SCStream.alloc().initWithFilter_configuration_delegate_(
            content_filter, config, None
        )
        added, error = self.stream.addStreamOutput_type_sampleHandlerQueue_error_(
            self.output, sck.SCStreamOutputTypeAudio, None, None
        )
        if not added:
            self.stream = None
            raise AudioError(f"无法采集电脑声音：{error.localizedDescription()}")
        self._wait_for(self.stream.startCaptureWithCompletionHandler_, 1)

    def stop(self):
        if self.stream:
            stream, self.stream = self.stream, None
            self._wait_for(stream.stopCaptureWithCompletionHandler_, 1, check=False)

    @staticmethod
    def _wait_for(call, result_count, check=True):
        """Run an API that reports through a completion handler; return its result."""
        done = threading.Event()
        results = []

        def handler(*values):
            results.extend(values)
            done.set()

        call(handler)
        if not done.wait(SYSTEM_AUDIO_START_TIMEOUT):
            raise AudioError("启动电脑声音采集超时")
        error = results[-1]
        if error is not None and check:
            raise AudioError(
                "无法采集电脑声音，请在“系统设置 > 隐私与安全性 > 录屏与系统录音”中允许当前终端"
                f"（{error.localizedDescription()}）"
            )
        return results[0] if result_count == 2 else None


def _make_stream_output(mixer):
    """Defined on first use so that ScreenCaptureKit only loads when it is needed."""
    global _StreamOutput
    if _StreamOutput is None:
        import CoreMedia
        import objc
        from Foundation import NSObject

        protocol = objc.protocolNamed("SCStreamOutput")

        class StreamOutput(NSObject, protocols=[protocol]):
            def stream_didOutputSampleBuffer_ofType_(self, _stream, sample_buffer, _kind):
                block_buffer = CoreMedia.CMSampleBufferGetDataBuffer(sample_buffer)
                if block_buffer is None:
                    return
                length = CoreMedia.CMBlockBufferGetDataLength(block_buffer)
                status, data = CoreMedia.CMBlockBufferCopyDataBytes(block_buffer, 0, length, None)
                if status == 0:
                    self.mixer.put("system", np.frombuffer(bytes(data), dtype=np.float32).copy())

        _StreamOutput = StreamOutput
    output = _StreamOutput.alloc().init()
    output.mixer = mixer
    return output


_StreamOutput = None
