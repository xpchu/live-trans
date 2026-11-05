import json

from livetrans.asr import _read_quantization_config, new_text_after


def test_appended_text():
    assert new_text_after("Hello", "Hello world") == " world"


def test_rewrite_keeps_word_boundary():
    assert new_text_after("the cat sat", "the car sits down") == " down"


def test_chinese_rewrite_cuts_at_same_length():
    assert new_text_after("今天天汽", "今天天气很好") == "很好"


def test_quantization_read_from_config_json(tmp_path):
    settings = {"bits": 5, "group_size": 64}
    (tmp_path / "config.json").write_text(json.dumps({"quantization": settings}))
    assert _read_quantization_config(tmp_path) == settings


def test_quantization_file_takes_priority(tmp_path):
    (tmp_path / "config.json").write_text(json.dumps({"quantization": {"bits": 5}}))
    (tmp_path / "quantization_config.json").write_text(json.dumps({"bits": 8}))
    assert _read_quantization_config(tmp_path) == {"bits": 8}
