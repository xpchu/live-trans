"""Qwen3-ASR through a local llama-server, for machines that cannot run MLX.

llama-server only transcribes whole clips, so streaming is done here: the current
utterance is sent again as it grows, and text counts as stable once two results in a
row agree on it.
"""
import base64
import io
import json
import os.path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import wave
from pathlib import Path

import numpy as np

from .audio import SAMPLE_RATE
from .i18n import tr
from .settings import ASR_MODELS

DEFAULT_MODEL = ASR_MODELS["llama"]["1.7b"][0]
ANSWER_MARKER = "<asr_text>"
MAX_WINDOW_SECONDS = 30  # a longer utterance is transcribed in pieces of this length
CUT_LOOKBACK_SECONDS = 2  # how far back from the end of a full window to look for a pause
CUT_FRAME_SECONDS = 0.02
CUT_QUIET_RATIO = 0.5  # a frame is quiet at this fraction of the window's median level
CUT_MIN_PAUSE_SECONDS = 0.12  # shorter dips are usually a consonant inside a word
SERVER_START_TIMEOUT = 1800  # the first start downloads the model
REQUEST_TIMEOUT = 60
LANGUAGE_NAMES = {
    "en": "English",
    "zh": "Chinese",
    "ja": "Japanese",
    "ko": "Korean",
    "fr": "French",
    "de": "German",
    "es": "Spanish",
    "ru": "Russian",
}


def parse_answer(content):
    """The transcript from a reply like 'language English<asr_text>Hello.'"""
    return content.split(ANSWER_MARKER, 1)[-1].strip() if ANSWER_MARKER in content else ""


def agreed_prefix(a, b):
    """The longest common start of two transcripts, not ending partway through a word."""
    prefix = os.path.commonprefix([a, b])
    end = len(prefix)

    def in_word(text, index):
        return index < len(text) and text[index].isascii() and text[index].isalnum()

    if end and prefix[end - 1].isascii() and prefix[end - 1].isalnum() and (in_word(a, end) or in_word(b, end)):
        while end and prefix[end - 1].isascii() and prefix[end - 1].isalnum():
            end -= 1
    return prefix[:end]


def _frame_levels(samples, frame, hop):
    frames = np.lib.stride_tricks.sliding_window_view(samples, frame)[::hop]
    return np.sqrt(np.mean(np.square(frames), axis=1))


def quiet_cut(audio):
    """Where to end a full window: the middle of the quietest pause near its end, or its
    end if there is none. Ties go to the latest pause, which carries over less audio."""
    frame = int(CUT_FRAME_SECONDS * SAMPLE_RATE)
    hop = frame // 2
    search_start = max(0, len(audio) - CUT_LOOKBACK_SECONDS * SAMPLE_RATE)
    if len(audio) - search_start < frame:
        return len(audio)
    median = float(np.median(_frame_levels(audio, frame, hop)))
    if median <= 1e-8:
        return len(audio)
    levels = _frame_levels(audio[search_start:], frame, hop)
    quiet = levels <= median * CUT_QUIET_RATIO
    min_frames = int(np.ceil(CUT_MIN_PAUSE_SECONDS * SAMPLE_RATE / hop))
    best = None  # (mean level, first frame, one past the last frame)
    start = None
    for index in range(len(quiet) + 1):
        if index < len(quiet) and quiet[index]:
            start = index if start is None else start
        elif start is not None:
            if index - start >= min_frames:
                level = float(np.mean(levels[start:index]))
                if best is None or level <= best[0]:
                    best = (level, start, index)
            start = None
    if best is None:
        return len(audio)
    _, first, last = best
    return search_start + (first * hop + (last - 1) * hop + frame) // 2


def wav_base64(samples):
    pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype(np.int16)
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(SAMPLE_RATE)
        out.writeframes(pcm.tobytes())
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def find_server():
    """The copy packaged with the app, otherwise one on the PATH."""
    if getattr(sys, "frozen", False):
        bundled = Path(sys._MEIPASS) / "llama" / "llama-server.exe"
        if bundled.exists():
            return str(bundled)
    return shutil.which("llama-server")


class LlamaBackend:
    def __init__(self, model, server_path=None, on_started=None):
        self.url = None
        self.process = None
        self.on_started = on_started
        self._start_server(model or DEFAULT_MODEL, server_path or find_server())

    def _start_server(self, model, executable):
        if not executable:
            raise RuntimeError(tr("找不到 llama-server。请先安装 llama.cpp（Windows：winget install llama.cpp），或用 --llama-server 指定路径。"))
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        self.log_path = Path(tempfile.gettempdir()) / "live-trans-llama-server.log"
        command = [
            executable, "-hf", model,
            "--host", "127.0.0.1", "--port", str(port),
            "--parallel", "1",  # one request at a time; more slots only use more memory
            "--ctx-size", "4096",  # enough for MAX_WINDOW_SECONDS of audio plus its text
            "--ubatch-size", "4096",  # long clips crash with a smaller audio batch
            "--cache-ram", "0",  # clips rarely repeat, so the default cache only fills 8 GB of memory
            "--no-webui",
        ]
        with open(self.log_path, "w", encoding="utf-8") as log:
            # A console window would otherwise pop up when started from a windowed app.
            flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
            self.process = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT, creationflags=flags)
        if self.on_started:
            self.on_started(self.shutdown)
        self.url = f"http://127.0.0.1:{port}"
        self._wait_until_ready()

    def _wait_until_ready(self):
        deadline = time.monotonic() + SERVER_START_TIMEOUT
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                raise RuntimeError(tr("llama-server 启动失败，请查看日志：{log}", log=self.log_path))
            try:
                with urllib.request.urlopen(f"{self.url}/health", timeout=2) as reply:
                    if reply.status == 200:
                        return
            except OSError:  # includes URLError and a 503 while the model loads
                pass
            time.sleep(0.5)
        self.shutdown()
        raise RuntimeError(tr("llama-server 启动超时，请查看日志：{log}", log=self.log_path))

    def transcribe(self, samples, language):
        messages = [{
            "role": "user",
            "content": [{"type": "input_audio", "input_audio": {"data": wav_base64(samples), "format": "wav"}}],
        }]
        if language:
            name = LANGUAGE_NAMES.get(language, language)
            messages.append({"role": "assistant", "content": f"language {name}{ANSWER_MARKER}"})
        request = urllib.request.Request(
            f"{self.url}/v1/chat/completions",
            json.dumps({"messages": messages, "max_tokens": 1024, "temperature": 0}).encode("utf-8"),
            {"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as reply:
            return parse_answer(json.load(reply)["choices"][0]["message"]["content"])

    def start_session(self, language, chunk_seconds):
        return LlamaUtterance(self.transcribe, language, chunk_seconds)

    def shutdown(self):
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()


class LlamaUtterance:
    def __init__(self, transcribe, language, chunk_seconds, clock=time.monotonic, max_window_seconds=MAX_WINDOW_SECONDS):
        self.transcribe = transcribe
        self.language = language
        self.chunk_samples = int(chunk_seconds * SAMPLE_RATE)
        self.max_window_samples = int(max_window_seconds * SAMPLE_RATE)
        self.clock = clock
        self.window = []  # blocks of the part of the utterance being transcribed
        self.window_samples = 0
        self.next_decode_at = self.chunk_samples
        self.committed = ""  # text of earlier windows of a very long utterance
        self.window_text = ""
        self.stable_window_text = ""

    def _joined(self, later):
        if not self.committed or not later:
            return self.committed + later
        return f"{self.committed} {later}" if later[0].isascii() else self.committed + later

    @property
    def text(self):
        return self._joined(self.window_text)

    @property
    def stable_text(self):
        return self._joined(self.stable_window_text)

    def feed(self, block):
        self.window.append(block)
        self.window_samples += len(block)
        if self.window_samples >= self.max_window_samples:
            self._close_window()
        elif self.window_samples >= self.next_decode_at:
            self._decode()

    def _close_window(self):
        """Commit the window up to a pause, and start the next one with what follows it."""
        audio = np.concatenate(self.window)
        cut = quiet_cut(audio)
        self.window, self.window_samples = [audio[:cut]], cut
        self._decode()
        self.committed = self.text
        carried = audio[cut:]
        self.window = [carried] if len(carried) else []
        self.window_samples = len(carried)
        self.window_text = self.stable_window_text = ""
        self.next_decode_at = self.window_samples + self.chunk_samples

    def _decode(self):
        started = self.clock()
        new_text = self.transcribe(np.concatenate(self.window), self.language)
        agreed = agreed_prefix(self.window_text, new_text)
        if len(agreed) > len(self.stable_window_text):
            self.stable_window_text = agreed
        self.window_text = new_text
        # On a slow machine, decode less often rather than fall further and further behind.
        elapsed = int((self.clock() - started) * SAMPLE_RATE)
        self.next_decode_at = self.window_samples + max(self.chunk_samples, 2 * elapsed)

    def finish(self):
        if self.window_samples:
            self._decode()
        return self.text
