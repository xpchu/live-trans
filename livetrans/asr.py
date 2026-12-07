"""Streaming speech recognition: Silero VAD finds utterances, a backend transcribes them."""
import collections
import os.path

import numpy as np

from .vad import VoiceDetector

PREROLL_BLOCKS = 10  # about 0.3 s, since the VAD reports speech slightly late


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


def make_backend(kind, model, llama_server=None, on_started=None):
    """`on_started` receives a function to stop anything left running, as soon as there
    is something to stop, since loading a model can take long enough to quit during it."""
    if kind == "mlx":
        from .asr_mlx import MlxBackend

        return MlxBackend(model)
    if kind == "ane":
        from .asr_ane import AneBackend

        return AneBackend(model, on_started)
    from .asr_llama import LlamaBackend

    return LlamaBackend(model, llama_server, on_started)


class StreamingASR:
    """A backend provides sessions, one per utterance, with these members:

    feed(block), finish() -> final text, and the attributes `text` (best guess so far)
    and `stable_text` (the part that will not change).
    """

    def __init__(self, language, backend, chunk_seconds=1.0):
        self.backend = backend
        self.set_language(language)
        self.chunk_seconds = chunk_seconds
        self.vad = VoiceDetector(min_silence_ms=500)
        self.preroll = collections.deque(maxlen=PREROLL_BLOCKS)
        self.session = None  # the current utterance; None during silence
        self.emitted = ""

    def set_language(self, language):
        """Takes effect from the next utterance."""
        self.language = None if language == "auto" else language

    def push(self, block):
        """Feed one block. Returns (newly stable text, whether an utterance just ended)."""
        event = self.vad(block)

        if self.session is None:
            self.preroll.append(block)
            if event != "start":
                return "", False
            self.session = self.backend.start_session(self.language, self.chunk_seconds)
            self.emitted = ""
            block = np.concatenate(self.preroll)
            self.preroll.clear()

        self.session.feed(block)

        if event == "end":
            return self._finish(), True
        new = new_text_after(self.emitted, self.session.stable_text)
        self.emitted += new
        return new, False

    def interim(self):
        """Unconfirmed tail of the current utterance; it may still change."""
        return new_text_after(self.emitted, self.session.text) if self.session else ""

    def close(self):
        """Stop listening for now: return the rest of an utterance still in progress."""
        text = self._finish() if self.session else ""
        self.vad.reset()
        self.preroll.clear()
        return text

    def shutdown(self):
        self.backend.shutdown()

    def _finish(self):
        session, self.session = self.session, None
        return new_text_after(self.emitted, session.finish())
