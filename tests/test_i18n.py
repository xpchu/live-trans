import ast
import re
import string
from pathlib import Path

import pytest

import livetrans.i18n as i18n
from livetrans.i18n import ENGLISH, set_language, tr
from livetrans.settings import OPTIONS

CODE = sorted((Path(i18n.__file__).parent).glob("*.py"))
CJK = re.compile(r"[一-鿿぀-ヿ가-힯]")
# Names of languages are written in the language itself, whatever the interface language.
OWN_NAMES = {"中文", "日本語", "한국어", "简体中文", "繁體中文"}
TERMINAL_ONLY = {"print", "add_argument", "ArgumentParser", "error"}


def literals():
    """Text in the code that reaches the interface, leaving out what only a terminal shows."""
    found = set()
    for path in CODE:
        if path.name == "i18n.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        skipped = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                name = getattr(node.func, "attr", getattr(node.func, "id", ""))
                if name in TERMINAL_ONLY:
                    skipped |= {id(n) for n in ast.walk(node)}
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in skipped:
                if CJK.search(node.value):
                    found.add(node.value)
    return found


@pytest.fixture(autouse=True)
def back_to_chinese():
    yield
    set_language("zh")


def test_all_interface_text_has_an_english_version():
    assert literals() - set(ENGLISH) - OWN_NAMES == set()


def test_no_translation_is_left_over():
    labels = {label for options in OPTIONS.values() for label, _ in options}
    assert set(ENGLISH) - literals() - labels == set()


@pytest.mark.parametrize("chinese, english", ENGLISH.items())
def test_translations_fill_in_the_same_values_and_are_english(chinese, english):
    names = lambda text: {name for _, name, _, _ in string.Formatter().parse(text) if name}
    assert names(chinese) == names(english)
    assert not CJK.search(english)


def test_tr_follows_the_language():
    assert tr("退出") == "退出"
    set_language("en")
    assert tr("退出") == "Quit"
    assert tr("无法加载模型 {size}：{error}", size="0.6B", error="x") == "Could not load model 0.6B: x"
    assert tr("a device name") == "a device name"


def test_auto_follows_the_system(monkeypatch):
    monkeypatch.setattr(i18n, "system_language", lambda: "en")
    set_language("auto")
    assert tr("退出") == "Quit"
