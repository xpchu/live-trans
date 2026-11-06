import json

import pytest
from keyring.errors import KeyringError

from livetrans import key_store
from livetrans.key_store import KeyStoreError, load_api_keys, save_api_key


class BrokenBackend:
    def get_password(self, *_):
        raise KeyringError("locked")

    def set_password(self, *_):
        raise KeyringError("locked")

    def delete_password(self, *_):
        raise KeyringError("locked")


def fresh_read(monkeypatch):
    monkeypatch.setattr(key_store, "_keys", None)
    return load_api_keys()


def test_key_is_kept_by_the_backend_and_survives_a_restart(backend, monkeypatch):
    save_api_key("claude", "sk-secret")
    assert backend.passwords == {("LiveTrans", "claude"): "sk-secret"}
    assert fresh_read(monkeypatch) == {"claude": "sk-secret"}


def test_empty_key_is_forgotten(backend, monkeypatch):
    save_api_key("claude", "sk-secret")
    save_api_key("claude", "")
    save_api_key("openai", "")  # nothing there to forget
    assert backend.passwords == {}
    assert fresh_read(monkeypatch) == {}


def test_nothing_is_written_to_disk(tmp_path):
    save_api_key("claude", "sk-secret")
    assert not any("sk-secret" in p.read_text() for p in tmp_path.rglob("*") if p.is_file())


def test_plain_text_file_is_moved_and_deleted(backend, monkeypatch):
    key_store.CREDENTIALS_PATH.write_text(json.dumps({"claude": "sk-old", "other": "ignored"}))
    assert load_api_keys() == {"claude": "sk-old"}
    assert backend.passwords == {("LiveTrans", "claude"): "sk-old"}
    assert not key_store.CREDENTIALS_PATH.exists()


def test_file_stays_if_moving_fails_and_its_key_still_works(monkeypatch):
    monkeypatch.setattr(key_store, "_backend", BrokenBackend)
    key_store.CREDENTIALS_PATH.write_text(json.dumps({"claude": "sk-old"}))
    assert load_api_keys() == {"claude": "sk-old"}
    assert key_store.CREDENTIALS_PATH.exists()


def test_failure_to_save_is_reported_and_not_written_as_plain_text(monkeypatch):
    monkeypatch.setattr(key_store, "_backend", BrokenBackend)
    with pytest.raises(KeyStoreError, match="locked"):
        save_api_key("claude", "sk-secret")
    assert not key_store.CREDENTIALS_PATH.exists()
    assert load_api_keys() == {}


def test_unreadable_store_means_no_keys_rather_than_a_crash(monkeypatch):
    monkeypatch.setattr(key_store, "_backend", BrokenBackend)
    assert load_api_keys() == {}
