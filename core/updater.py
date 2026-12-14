"""Self-update from the GitHub releases the "Windows build" workflow publishes.

Check: ask GitHub for the latest release and compare its version with ours.
Install: download that release's installer and its .sha256, check they match,
run the installer silently (it reopens scanledger when done) and quit so it
can replace our files.

A public repository needs nothing else. For a private one, a read-only GitHub
token is kept in the system credential store next to the cloud API key.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import ssl
import subprocess  # nosec B404
import sys
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

import truststore

from scanledger.paths import bundle_dir, data_dir

from . import conf, secrets_store

logger = logging.getLogger(__name__)

API = "https://api.github.com"
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
TIMEOUT = 30


class UpdateError(Exception):
    pass


@dataclass
class Release:
    version: str
    installer_url: str  # API asset URLs, downloaded with the token
    checksum_url: str
    notes: str


def current_version() -> str:
    """Written into the bundle by the Windows build; "dev" when run from source."""
    f = bundle_dir() / "scanledger" / "VERSION"
    return f.read_text(encoding="utf-8").strip() if f.exists() else "dev"


def _tuple(version: str) -> tuple[int, ...]:
    return tuple(int(p) for p in version.split(".")) if VERSION_RE.match(version) else (0,)


def is_newer(candidate: str, current: str) -> bool:
    return _tuple(candidate) > _tuple(current)


def _get(url: str, accept: str) -> bytes:
    if not url.startswith(f"{API}/"):  # only GitHub's API, never file: or other hosts
        raise UpdateError("Unexpected update address.")
    req = urllib.request.Request(url, headers={"Accept": accept, "User-Agent": "scanledger-updater"})  # noqa: S310
    token = secrets_store.get_api_key(secrets_store.UPDATE_ACCOUNT)  # only needed for a private repository
    if token:
        # Unredirected: asset downloads redirect to a signed storage URL that must not get the token.
        req.add_unredirected_header("Authorization", f"Bearer {token}")
    try:
        # The operating system's own certificate check: Python's built-in one reads the Windows
        # store directly and fails where Windows has not yet fetched GitHub's root certificate.
        ctx = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        with urllib.request.urlopen(req, timeout=TIMEOUT, context=ctx) as resp:  # noqa: S310  # nosec B310
            return resp.read()
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403, 404):
            raise UpdateError("GitHub refused the request. If the update source is a private repository, save a token that can read it.") from exc
        raise UpdateError(f"GitHub answered {exc.code}.") from exc
    except OSError as exc:
        raise UpdateError(f"Could not reach GitHub: {exc}") from exc


def latest_release() -> Release:
    repo = conf.get("update_repo")
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo or ""):
        raise UpdateError("No update source is set.")
    data = json.loads(_get(f"{API}/repos/{repo}/releases/latest", "application/vnd.github+json"))
    version = str(data.get("tag_name", "")).lstrip("v")
    if not VERSION_RE.match(version):
        raise UpdateError("The latest release has no usable version number.")
    assets = {a.get("name"): a.get("url", "") for a in data.get("assets", [])}
    name = f"scanledger-setup-{version}.exe"
    exe, sha = assets.get(name), assets.get(name + ".sha256")
    if not (exe and sha and exe.startswith(f"{API}/") and sha.startswith(f"{API}/")):
        raise UpdateError("The latest release is missing its installer or checksum.")
    return Release(version, exe, sha, str(data.get("body") or "")[:2000])


def download(release: Release) -> Path:
    """Download the installer and check it against the release's SHA-256.

    shortcut: the checksum comes from the same release, so it catches a broken
    download, not a forged release; Authenticode signing would cover that.
    """
    blob = _get(release.installer_url, "application/octet-stream")
    expected = _get(release.checksum_url, "application/octet-stream").decode("ascii", "replace").split()[0].lower()
    if hashlib.sha256(blob).hexdigest() != expected:
        raise UpdateError("The download did not match its checksum, so it was not installed.")
    folder = data_dir() / "updates"
    folder.mkdir(exist_ok=True)
    for old in folder.glob("*.exe"):
        old.unlink(missing_ok=True)
    path = folder / f"scanledger-setup-{release.version}.exe"
    path.write_bytes(blob)
    return path


def run_installer_and_quit(path: Path) -> None:
    """Start the installer on its own and close scanledger so it can replace our files."""
    if sys.platform != "win32":
        raise UpdateError("Updating is only available in the Windows app.")
    flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined]
    # Our own checksum-verified installer with fixed arguments.
    subprocess.Popen(  # nosec B603
        [str(path), "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART"], creationflags=flags, close_fds=True)
    # Give the page time to say "updating", then exit; the installer reopens scanledger.
    threading.Timer(2.0, os._exit, args=(0,)).start()
