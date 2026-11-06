import numpy as np
import pytest

pytest.importorskip("soxr")

from livetrans.system_audio_windows import Converter  # noqa: E402


def test_stereo_48k_becomes_mono_16k_with_the_same_tone():
    rate, seconds = 48000, 1.0
    t = np.arange(int(rate * seconds)) / rate
    tone = 0.5 * np.sin(2 * np.pi * 440 * t).astype(np.float32)
    stereo = np.column_stack([tone, tone]).astype(np.float32).tobytes()

    converter = Converter(rate, 2)
    out = np.concatenate(
        [converter.convert(stereo[i : i + 19200]) for i in range(0, len(stereo), 19200)]
    )

    assert out.dtype == np.float32
    # The resampler holds back a little audio for its filter, about 20 ms here.
    assert 15500 < len(out) <= 16000
    spectrum = np.abs(np.fft.rfft(out[1000:-1000]))
    frequency = np.argmax(spectrum) * 16000 / len(out[1000:-1000])
    assert abs(frequency - 440) < 5
