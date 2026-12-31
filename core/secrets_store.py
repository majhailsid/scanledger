"""Cloud API key storage in the operating system's credential store.

On Windows this is Credential Manager (encrypted by Windows, tied to the
user's login). The key is never written to the database, logs or exports.
"""

from __future__ import annotations

import logging
import os

logger = logging.getLogger(__name__)

SERVICE = "scanledger"
ACCOUNT = "anthropic_api_key"
UPDATE_ACCOUNT = "github_update"  # read-only token for downloading updates from a private repo


def _keyring():
    try:
        import keyring
        from keyring.backends.fail import Keyring as FailKeyring

        if isinstance(keyring.get_keyring(), FailKeyring):
            return None
        return keyring
    except Exception:  # pragma: no cover - platform specific
        return None


def get_api_key(account: str = ACCOUNT) -> str | None:
    kr = _keyring()
    if kr is not None:
        try:
            value = kr.get_password(SERVICE, account)
            if value:
                return value
        except Exception:  # pragma: no cover
            logger.warning("Could not read the credential store")
    if account != ACCOUNT:
        return None
    # Developer / CI fallback only.
    return os.environ.get("SCANLEDGER_ANTHROPIC_API_KEY") or os.environ.get("SCANLEDGER_ANTHROPIC_KEY") or None


def set_api_key(value: str, account: str = ACCOUNT) -> bool:
    kr = _keyring()
    if kr is None:
        return False
    kr.set_password(SERVICE, account, value.strip())
    return True


def delete_api_key(account: str = ACCOUNT) -> None:
    kr = _keyring()
    if kr is None:
        return
    try:
        kr.delete_password(SERVICE, account)
    except Exception:  # pragma: no cover - nothing stored, nothing to delete
        return


def masked(account: str = ACCOUNT) -> str:
    key = get_api_key(account)
    if not key:
        return ""
    return "•" * 8 + key[-4:]


def store_available() -> bool:
    return _keyring() is not None
