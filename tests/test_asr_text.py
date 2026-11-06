from livetrans.asr import new_text_after


def test_appended_text():
    assert new_text_after("Hello", "Hello world") == " world"


def test_rewrite_keeps_word_boundary():
    assert new_text_after("the cat sat", "the car sits down") == " down"


def test_chinese_rewrite_cuts_at_same_length():
    assert new_text_after("今天天汽", "今天天气很好") == "很好"
