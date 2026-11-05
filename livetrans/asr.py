"""Streaming speech recognition: Silero VAD finds utterances, Qwen3-ASR transcribes them."""
import collections
import json
import os.path

import numpy as np
from mlx_qwen3_asr import Session, load_models
from silero_vad import VADIterator, load_silero_vad

from .audio import SAMPLE_RATE

PREROLL_BLOCKS = 10  # about 0.3 s, since the VAD reports speech slightly late

_read_quantization_file = load_models._read_quantization_config


def _read_quantization_config(model_path):
    """Also accept the settings in config.json, where mlx-community models keep them.

    mlx-qwen3-asr only reads quantization_config.json. Without it, it can only infer
    2, 4 or 8 bits, so 5-bit models fail to load with a weight shape error.
    """
    settings = _read_quantization_file(model_path)
    if settings is not None:
        return settings
    with open(model_path / "config.json") as f:
        return json.load(f).get("quantization")


load_models._read_quantization_config = _read_quantization_config


def new_text_after(emitted, text):
    """The part of `text` not yet covered by `emitted`.

    The recognizer may still rewrite earlier words, so `emitted` is not always a
    prefix of `text`. In that case cut at the same length, moved forward to a word
    boundary so that a Latin word is not split in two.
    """
    if text.startswith(emitted):
        return text[len(emitted):]
    if os.path.commonprefix([emitted, text]) == "":
        return ""
    cut = len(emitted)
    while cut < len(text) and text[cut].isascii() and text[cut].isalnum():
        cut += 1
    return text[cut:]


class StreamingASR:
    def __init__(self, language, model, chunk_seconds=1.0):
        self.session = Session(model=model)
        self.set_language(language)
        self.chunk_seconds = chunk_seconds
        self.vad = VADIterator(
            load_silero_vad(onnx=True),
            sampling_rate=SAMPLE_RATE,
            min_silence_duration_ms=500,
            speech_pad_ms=100,
        )
        self.preroll = collections.deque(maxlen=PREROLL_BLOCKS)
        self.state = None  # streaming state of the current utterance; None during silence
        self.emitted = ""

    def set_language(self, language):
        """Takes effect from the next utterance."""
        self.language = None if language == "auto" else language

    def push(self, block):
        """Feed one block. Returns (newly stable text, whether an utterance just ended)."""
        event = self.vad(block)

        if self.state is None:
            self.preroll.append(block)
            if not (event and "start" in event):
                return "", False
            self.state = self.session.init_streaming(
                language=self.language,
                chunk_size_sec=self.chunk_seconds,
            )
            self.emitted = ""
            block = np.concatenate(self.preroll)
            self.preroll.clear()

        self.state = self.session.feed_audio(block, self.state)

        if event and "end" in event:
            return self._finish(), True
        new = new_text_after(self.emitted, self.state.stable_text)
        self.emitted += new
        return new, False

    def interim(self):
        """Unconfirmed tail of the current utterance; it may still change."""
        return new_text_after(self.emitted, self.state.text) if self.state else ""

    def close(self):
        """Stop listening for now: return the rest of an utterance still in progress."""
        text = self._finish() if self.state else ""
        self.vad.reset_states()
        self.preroll.clear()
        return text

    def _finish(self):
        state = self.session.finish_streaming(self.state)
        self.state = None
        return new_text_after(self.emitted, state.text)
