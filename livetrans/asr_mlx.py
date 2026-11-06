"""Qwen3-ASR through MLX, for Apple Silicon, using the library's own streaming decoder."""
import json

from mlx_qwen3_asr import Session, load_models

from .settings import ASR_MODELS

DEFAULT_MODEL = ASR_MODELS["mlx"]["1.7b"][0]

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


class MlxBackend:
    def __init__(self, model):
        self.session = Session(model=model or DEFAULT_MODEL)

    def start_session(self, language, chunk_seconds):
        return _MlxUtterance(self.session, language, chunk_seconds)

    def shutdown(self):
        pass


class _MlxUtterance:
    def __init__(self, session, language, chunk_seconds):
        self.session = session
        self.state = session.init_streaming(language=language, chunk_size_sec=chunk_seconds)

    @property
    def text(self):
        return self.state.text

    @property
    def stable_text(self):
        return self.state.stable_text

    def feed(self, block):
        self.state = self.session.feed_audio(block, self.state)

    def finish(self):
        self.state = self.session.finish_streaming(self.state)
        return self.state.text
