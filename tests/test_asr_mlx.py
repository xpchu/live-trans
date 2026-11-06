import json

import pytest

pytest.importorskip("mlx_qwen3_asr")

from livetrans.asr_mlx import _read_quantization_config  # noqa: E402


def test_quantization_read_from_config_json(tmp_path):
    settings = {"bits": 5, "group_size": 64}
    (tmp_path / "config.json").write_text(json.dumps({"quantization": settings}))
    assert _read_quantization_config(tmp_path) == settings


def test_quantization_file_takes_priority(tmp_path):
    (tmp_path / "config.json").write_text(json.dumps({"quantization": {"bits": 5}}))
    (tmp_path / "quantization_config.json").write_text(json.dumps({"bits": 8}))
    assert _read_quantization_config(tmp_path) == {"bits": 8}
