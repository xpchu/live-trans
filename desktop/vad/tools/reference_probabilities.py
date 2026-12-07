"""Writes model/reference_probabilities.txt: what onnxruntime says the original Silero model gives
for the test signal in src/lib.rs. Run with onnx and onnxruntime installed:

    python tools/reference_probabilities.py silero_vad.onnx > model/reference_probabilities.txt

The original model is Silero VAD's `silero_vad.onnx` (github.com/snakers4/silero-vad), the copy
the Python app kept at livetrans/data/silero_vad.onnx (tag python-final).
"""
import sys

import numpy as np
import onnxruntime


def signal():
    state = 12345
    out = np.zeros(16000 * 3, dtype=np.float32)
    harmonics = np.arange(1, 12, dtype=np.float32)
    for n in range(len(out)):
        state = (state * 1103515245 + 12345) & 0xFFFFFFFF
        noise = np.float32(((state >> 16) & 0x7FFF) / 32768.0 - 0.5)
        t = np.float32(n) / np.float32(16000.0)
        on = np.float32(1.0 if (t % np.float32(1.5)) < np.float32(0.9) else 0.0)
        pitch = np.float32(140.0) + np.float32(30.0) * np.sin(np.float32(2 * np.pi) * np.float32(3.0) * t)
        voice = np.sum(np.sin(np.float32(2 * np.pi) * pitch * harmonics * t) / harmonics, dtype=np.float32)
        out[n] = on * np.float32(0.3) * voice + np.float32(0.01) * noise
    return out


session = onnxruntime.InferenceSession(sys.argv[1], providers=["CPUExecutionProvider"])
state = np.zeros((2, 1, 128), dtype=np.float32)
context = np.zeros((1, 64), dtype=np.float32)
audio = signal()
values = []
for start in range(0, len(audio) - 511, 512):
    x = np.concatenate([context, audio[start:start + 512].reshape(1, -1)], axis=1)
    p, state = session.run(None, {"input": x, "state": state, "sr": np.array(16000, dtype=np.int64)})
    context = x[:, -64:]
    values.append(f"{float(p.item()):.6f}")
print(" ".join(values))
