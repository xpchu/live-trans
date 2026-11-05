from livetrans.segmenter import Segmenter


def test_splits_on_sentence_end_across_fragments():
    s = Segmenter()
    assert s.add(" Hello there") == []
    assert s.add(" world. How are") == ["Hello there world."]
    assert s.pending == "How are"


def test_keeps_decimals_and_domains_together():
    s = Segmenter()
    assert s.add("Version 3.5 of example.com") == []


def test_cjk_sentence_end_without_space():
    assert Segmenter().add("你好。今天怎么样？还") == ["你好。", "今天怎么样？"]


def test_long_text_without_punctuation_is_cut():
    assert Segmenter(max_bytes=10).add("一二三四五") == ["一二三四五"]


def test_flush_if_idle():
    now = [0.0]
    s = Segmenter(idle_seconds=2.0, clock=lambda: now[0])
    s.add("partial")
    now[0] = 1.0
    assert s.flush_if_idle() == []
    now[0] = 2.5
    assert s.flush_if_idle() == ["partial"]
    assert s.flush() == []
