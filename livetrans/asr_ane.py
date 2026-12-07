"""Qwen3-ASR on the Neural Engine, through Core ML, for Apple Silicon Macs on battery.

The models are our own conversion (ios/tools/convert_all.py), run by a small Swift program
(livetrans/ane_helper.swift), since Core ML's stateful models cannot be driven from Python.
It transcribes whole clips, so streaming works as for llama-server: see LlamaUtterance.
It uses about a third of the energy MLX does for the same audio, at about half the speed.
"""
import json
import subprocess
import sys
import threading
from pathlib import Path

import numpy as np

from .asr_llama import ANSWER_MARKER, LANGUAGE_NAMES, LlamaUtterance
from .i18n import tr
from .settings import SETTINGS_DIR

MODELS_DIR = SETTINGS_DIR / "ane-models"
# The decoder holds 512 positions: 13 per 1 s of audio, the prompt, and the text it writes.
MAX_WINDOW_SECONDS = 20
STARTUP_TIMEOUT = 600  # the first load compiles the models for the Neural Engine
# <|im_start|>system\n<|im_end|>\n<|im_start|>user\n<|audio_start|>
PREFIX = [151644, 8948, 198, 151645, 198, 151644, 872, 198, 151669]
# <|audio_end|><|im_end|>\n<|im_start|>assistant\n
SUFFIX = [151670, 151645, 198, 151644, 77091, 198]
ASR_TEXT = 151704  # <asr_text>


def find_helper():
    """The copy packaged with the app, otherwise the one packaging/build_helpers.sh builds."""
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS) / "helpers" / "livetrans-ane"
    return Path(__file__).resolve().parent.parent / "build" / "helpers" / "livetrans-ane"


def log_mel(samples):
    """[128, frames] float32, as the model was trained on. On the CPU, to leave the GPU asleep."""
    import mlx.core as mx
    from mlx_qwen3_asr.audio import log_mel_spectrogram

    with mx.stream(mx.cpu):
        return np.asarray(log_mel_spectrogram(mx.array(np.asarray(samples, dtype=np.float32))), dtype=np.float32)


class AneBackend:
    def __init__(self, model, on_started=None):
        from mlx_qwen3_asr.tokenizer import Tokenizer

        directory = MODELS_DIR / model
        if not (directory / "config.json").exists():
            raise RuntimeError(tr("找不到神经网络引擎用的模型：{path}", path=directory))
        helper = find_helper()
        if not helper.exists():
            raise RuntimeError(tr("找不到 {path}，请先运行 packaging/build_helpers.sh", path=helper))
        self.tokenizer = Tokenizer(str(directory))
        self.lock = threading.Lock()
        self.process = subprocess.Popen(
            [str(helper), str(directory)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=sys.stderr
        )
        if on_started:
            on_started(self.shutdown)
        self._wait_until_ready()

    def _read_reply(self, timeout=None):
        result = {}

        def read():
            line = self.process.stdout.readline()
            result["reply"] = json.loads(line) if line else {"error": tr("识别程序意外退出")}

        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        reader.join(timeout)
        if reader.is_alive():
            self.shutdown()
            raise RuntimeError(tr("神经网络引擎加载模型超时"))
        return result["reply"]

    def _wait_until_ready(self):
        reply = self._read_reply(STARTUP_TIMEOUT)
        if not reply.get("ready"):
            self.shutdown()
            raise RuntimeError(reply.get("error") or tr("识别程序意外退出"))

    def transcribe(self, samples, language):
        mel = log_mel(samples)
        suffix = list(SUFFIX)
        if language:
            suffix += self.tokenizer.encode(f"language {LANGUAGE_NAMES.get(language, language)}")
        suffix.append(ASR_TEXT)
        request = {"frames": int(mel.shape[1]), "prefix": PREFIX, "suffix": suffix}
        with self.lock:
            try:
                self.process.stdin.write(json.dumps(request).encode("utf-8") + b"\n")
                self.process.stdin.write(np.ascontiguousarray(mel).tobytes())
                self.process.stdin.flush()
            except OSError as e:
                raise RuntimeError(tr("识别程序意外退出")) from e
            reply = self._read_reply()
        if "error" in reply:
            raise RuntimeError(reply["error"])
        text = self.tokenizer.decode(reply["tokens"])
        # With no language given, the model first names it: "language English<asr_text>…"
        return text.split(ANSWER_MARKER, 1)[-1].strip()

    def start_session(self, language, chunk_seconds):
        return LlamaUtterance(self.transcribe, language, chunk_seconds, max_window_seconds=MAX_WINDOW_SECONDS)

    def shutdown(self):
        if self.process.poll() is None:
            self.process.stdin.close()  # the helper ends at the end of its input
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
