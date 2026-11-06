"""Silero VAD on ONNX Runtime: says when speech starts and ends in a stream of audio.

Calls the model directly, as the silero-vad package's own wrapper would, because that
package needs PyTorch even when the model runs on ONNX Runtime.
"""
from pathlib import Path

import numpy as np
import onnxruntime

from .audio import BLOCK_SIZE, SAMPLE_RATE

MODEL_PATH = Path(__file__).parent / "data" / "silero_vad.onnx"
CONTEXT_SAMPLES = 64  # the model expects the end of the previous block before each block
THRESHOLD = 0.5
END_THRESHOLD = THRESHOLD - 0.15  # lower, so that speech doesn't flicker on and off


class VoiceDetector:
    def __init__(self, min_silence_ms=500):
        options = onnxruntime.SessionOptions()
        options.inter_op_num_threads = 1
        options.intra_op_num_threads = 1
        self.session = onnxruntime.InferenceSession(
            str(MODEL_PATH), providers=["CPUExecutionProvider"], sess_options=options
        )
        self.min_silence_samples = SAMPLE_RATE * min_silence_ms / 1000
        self.reset()

    def reset(self):
        self.state = np.zeros((2, 1, 128), dtype=np.float32)
        self.context = np.zeros((1, CONTEXT_SAMPLES), dtype=np.float32)
        self.speaking = False
        self.samples = 0
        self.silence_started = None

    def probability(self, block):
        audio = np.concatenate([self.context, block.reshape(1, -1)], axis=1, dtype=np.float32)
        inputs = {"input": audio, "state": self.state, "sr": np.array(SAMPLE_RATE, dtype=np.int64)}
        output, self.state = self.session.run(None, inputs)
        self.context = audio[:, -CONTEXT_SAMPLES:]
        return float(output.item())

    def __call__(self, block):
        """Feed one block of BLOCK_SIZE samples. Returns "start", "end" or None."""
        self.samples += len(block)
        probability = self.probability(block)
        if probability >= THRESHOLD:
            self.silence_started = None
            if not self.speaking:
                self.speaking = True
                return "start"
        elif probability < END_THRESHOLD and self.speaking:
            if self.silence_started is None:
                self.silence_started = self.samples
            if self.samples - self.silence_started >= self.min_silence_samples:
                self.speaking = False
                self.silence_started = None
                return "end"
        return None
