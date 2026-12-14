"""Where scanledger keeps its own data (database, page images, logs).

The user's source folders are never written to. Everything the app creates
lives under one data directory:

* Windows: %LOCALAPPDATA%\\scanledger
* macOS / Linux: ~/.local/share/scanledger
* Override with the SCANLEDGER_DATA_DIR environment variable (used by tests).
"""

from __future__ import annotations

import os
import secrets
import sys
from pathlib import Path


def data_dir() -> Path:
    override = os.environ.get("SCANLEDGER_DATA_DIR")
    if override:
        base = Path(override)
    elif sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "scanledger"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "scanledger"
    base.mkdir(parents=True, exist_ok=True)
    return base


def page_cache_dir() -> Path:
    path = data_dir() / "pages"
    path.mkdir(parents=True, exist_ok=True)
    return path


def training_dir() -> Path:
    path = data_dir() / "training"
    path.mkdir(parents=True, exist_ok=True)
    return path


def export_dir() -> Path:
    path = data_dir() / "exports"
    path.mkdir(parents=True, exist_ok=True)
    return path


def secret_key() -> str:
    """A per-installation Django secret key, created on first run."""
    key_file = data_dir() / "secret_key"
    if key_file.exists():
        return key_file.read_text(encoding="utf-8").strip()
    key = secrets.token_urlsafe(64)
    key_file.write_text(key, encoding="utf-8")
    try:
        os.chmod(key_file, 0o600)
    except OSError:  # pragma: no cover - Windows ignores POSIX modes
        pass
    return key


def bundle_dir() -> Path:
    """Directory holding bundled resources (PyInstaller sets sys._MEIPASS)."""
    return Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
