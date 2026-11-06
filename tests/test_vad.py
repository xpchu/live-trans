import numpy as np

from livetrans.audio import BLOCK_SIZE
from livetrans.vad import VoiceDetector


def run(detector, probabilities):
    detector.probability = lambda _block: next(probabilities)
    block = np.zeros(BLOCK_SIZE, dtype=np.float32)
    return detector(block)


def events(detector, values):
    probabilities = iter(values)
    return [run(detector, probabilities) for _ in values]


def test_silence_is_not_speech():
    detector = VoiceDetector()
    block = np.zeros(BLOCK_SIZE, dtype=np.float32)
    assert [detector(block) for _ in range(30)] == [None] * 30


def test_speech_ends_only_after_enough_silence():
    detector = VoiceDetector(min_silence_ms=100)  # 1600 samples, about 3 blocks
    result = events(detector, [0.9, 0.1, 0.1, 0.1, 0.1, 0.1])
    assert result[0] == "start"
    assert result.count("end") == 1
    assert detector.speaking is False


def test_speech_resuming_restarts_the_silence():
    detector = VoiceDetector(min_silence_ms=100)
    result = events(detector, [0.9, 0.1, 0.1, 0.9, 0.1, 0.1])
    assert "end" not in result


def test_uncertain_audio_neither_starts_nor_ends_speech():
    detector = VoiceDetector()
    assert events(detector, [0.4, 0.4]) == [None, None]
    assert detector.speaking is False
