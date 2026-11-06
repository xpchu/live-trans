"""API keys, kept encrypted by the system: in the Keychain on a Mac, Credential Manager on
Windows. If neither can be used, a key is not saved rather than saved in plain text."""
import json
import sys
import threading

from keyring.errors import KeyringError, PasswordDeleteError

from .i18n import tr
from .settings import CREDENTIALS_PATH

SERVICE = "LiveTrans"
NAMES = ("claude", "openai")

_lock = threading.Lock()
_keys = None  # asked for once, because the system may ask the user each time


class KeyStoreError(Exception):
    """The key could not be stored safely. The message says why."""


def _backend():
    # Named directly because keyring's own search for backends finds none in a packaged app.
    if sys.platform == "darwin":
        from keyring.backends.macOS import Keyring
    elif sys.platform == "win32":
        from keyring.backends.Windows import WinVaultKeyring as Keyring
    else:
        import keyring

        return keyring.get_keyring()
    return Keyring()


def _move_plain_text_keys(keys):
    """Earlier versions kept keys in a plain text file."""
    try:
        saved = json.loads(CREDENTIALS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(saved, dict):
        return
    moved = True
    for name in NAMES:
        key = saved.get(name)
        if not isinstance(key, str) or not key:
            continue
        keys[name] = key  # usable for now, even if it cannot be moved
        try:
            _backend().set_password(SERVICE, name, key)
        except KeyringError as e:
            moved = False
            print(f"cannot move the {name} key out of {CREDENTIALS_PATH}: {e}", file=sys.stderr, flush=True)
    if moved:
        CREDENTIALS_PATH.unlink()


def _read():
    keys = {}
    for name in NAMES:
        try:
            key = _backend().get_password(SERVICE, name)
        except KeyringError as e:
            print(f"cannot read the {name} key: {e}", file=sys.stderr, flush=True)
            continue
        if key:
            keys[name] = key
    _move_plain_text_keys(keys)
    return keys


def load_api_keys():
    """API keys entered in the settings window: {"claude": ..., "openai": ...}."""
    global _keys
    with _lock:
        if _keys is None:
            _keys = _read()
        return dict(_keys)


def save_api_key(name, key):
    """Store a key, or forget it if `key` is empty. Raises KeyStoreError if that fails."""
    global _keys
    with _lock:
        try:
            if key:
                _backend().set_password(SERVICE, name, key)
            else:
                try:
                    _backend().delete_password(SERVICE, name)
                except PasswordDeleteError:
                    pass  # there was nothing to forget
        except KeyringError as e:
            raise KeyStoreError(tr("无法加密保存 API Key，这次没有保存：{error}", error=e)) from e
        if _keys is None:
            _keys = {}
        if key:
            _keys[name] = key
        else:
            _keys.pop(name, None)
