import pytest

from keyring.errors import PasswordDeleteError

from livetrans import key_store


class MemoryBackend:
    """Keeps tests away from the real Keychain."""

    def __init__(self):
        self.passwords = {}

    def get_password(self, service, name):
        return self.passwords.get((service, name))

    def set_password(self, service, name, key):
        self.passwords[(service, name)] = key

    def delete_password(self, service, name):
        if (service, name) not in self.passwords:
            raise PasswordDeleteError("not found")
        del self.passwords[(service, name)]


@pytest.fixture(autouse=True)
def backend(monkeypatch, tmp_path):
    memory = MemoryBackend()
    monkeypatch.setattr(key_store, "_backend", lambda: memory)
    monkeypatch.setattr(key_store, "CREDENTIALS_PATH", tmp_path / "old-credentials.json")
    monkeypatch.setattr(key_store, "_keys", None)
    return memory
