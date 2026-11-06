from livetrans.settings import ASR_MODELS, DEFAULTS, OPTIONS


def test_every_backend_has_every_size_on_offer():
    sizes = {value for _, value in OPTIONS["asr_size"]}
    for models in ASR_MODELS.values():
        assert set(models) == sizes
    assert DEFAULTS["asr_size"] in sizes
