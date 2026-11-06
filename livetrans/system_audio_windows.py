"""The computer's own sound on Windows, through WASAPI loopback."""
import numpy as np

from .audio import SAMPLE_RATE, AudioError
from .i18n import tr


class Converter:
    """Turns interleaved float32 audio from the output device into 16 kHz mono."""

    def __init__(self, rate, channels):
        import soxr

        self.channels = channels
        self.resampler = soxr.ResampleStream(rate, SAMPLE_RATE, 1, dtype="float32")

    def convert(self, data):
        samples = np.frombuffer(data, dtype=np.float32)
        mono = samples.reshape(-1, self.channels).mean(axis=1)
        return self.resampler.resample_chunk(mono)


class SystemAudio:
    def __init__(self, mixer):
        self.mixer = mixer
        self.pyaudio = None
        self.stream = None

    @property
    def running(self):
        return self.stream is not None

    def start(self):
        import pyaudiowpatch as pyaudio

        self.pyaudio = pyaudio.PyAudio()
        try:
            device = self.pyaudio.get_default_wasapi_loopback()
            rate = int(device["defaultSampleRate"])
            channels = device["maxInputChannels"]
            converter = Converter(rate, channels)

            def callback(data, _frames, _time, _status):
                self.mixer.put("system", converter.convert(data))
                return (None, pyaudio.paContinue)

            self.stream = self.pyaudio.open(
                format=pyaudio.paFloat32,
                channels=channels,
                rate=rate,
                input=True,
                input_device_index=device["index"],
                frames_per_buffer=int(rate * 0.05),
                stream_callback=callback,
            )
        except (OSError, LookupError) as e:
            self.pyaudio.terminate()
            self.pyaudio = None
            raise AudioError(tr("无法采集电脑声音：{error}", error=e)) from e

    def stop(self):
        if self.stream:
            self.stream.stop_stream()
            self.stream.close()
            self.stream = None
        if self.pyaudio:
            self.pyaudio.terminate()
            self.pyaudio = None
