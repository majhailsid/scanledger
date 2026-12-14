import hashlib
import json

import pytest
from django.contrib.auth import get_user_model

from core import secrets_store, updater

API = "https://api.github.com/repos/majhailsid/scanledger/releases/assets"


def fake_github(monkeypatch, version="0.1.60", blob=b"installer", checksum=None):
    checksum = checksum or hashlib.sha256(blob).hexdigest()
    release = {"tag_name": f"v{version}", "body": "Read permits", "assets": [
        {"name": f"scanledger-setup-{version}.exe", "url": f"{API}/1"},
        {"name": f"scanledger-setup-{version}.exe.sha256", "url": f"{API}/2"},
    ]}
    answers = {"latest": json.dumps(release).encode(), f"{API}/1": blob, f"{API}/2": checksum.encode()}
    monkeypatch.setattr(updater, "_get", lambda url, accept: answers["latest" if url.endswith("/latest") else url])


@pytest.fixture
def admin(client, monkeypatch):
    user = get_user_model().objects.create_superuser("owner", password="correct-Horse-battery-77")
    client.force_login(user)
    monkeypatch.setattr(secrets_store, "get_api_key", lambda account=secrets_store.ACCOUNT: "github_pat_" + "x" * 30)
    monkeypatch.setattr(updater, "current_version", lambda: "0.1.57")
    return client


def test_versions_compare_as_numbers():
    assert updater.is_newer("0.1.60", "0.1.57")
    assert updater.is_newer("0.1.10", "0.1.9")
    assert not updater.is_newer("0.1.57", "0.1.57")
    assert updater.is_newer("0.1.1", "dev")


@pytest.mark.django_db
def test_check_offers_newer_release_and_install_verifies_download(admin, monkeypatch, tmp_path):
    fake_github(monkeypatch)
    page = admin.post("/settings/", {"action": "check_update"}).content.decode()
    assert "Install 0.1.60" in page

    started = []
    monkeypatch.setattr(updater, "run_installer_and_quit", lambda path: started.append(path.read_bytes()))
    page = admin.post("/settings/", {"action": "install_update"}).content.decode()
    assert "Installing scanledger 0.1.60" in page
    assert started == [b"installer"]


@pytest.mark.django_db
def test_tampered_download_is_not_installed(admin, monkeypatch):
    fake_github(monkeypatch, checksum="0" * 64)
    started = []
    monkeypatch.setattr(updater, "run_installer_and_quit", lambda path: started.append(path))
    page = admin.post("/settings/", {"action": "install_update"}, follow=True).content.decode()
    assert "did not match its checksum" in page
    assert started == []


@pytest.mark.django_db
def test_up_to_date_and_staff_cannot_update(admin, monkeypatch):
    fake_github(monkeypatch, version="0.1.57")
    assert "up to date" in admin.post("/settings/", {"action": "check_update"}).content.decode()
    staff = get_user_model().objects.create_user("caller", password="correct-Horse-battery-77")
    admin.force_login(staff)
    assert admin.post("/settings/", {"action": "install_update"}).status_code in (302, 403)


@pytest.mark.django_db
def test_public_repository_needs_no_token(admin, monkeypatch):
    monkeypatch.setattr(secrets_store, "get_api_key", lambda account=secrets_store.ACCOUNT: None)
    seen = []

    class Resp:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return b'{"tag_name": "v0.1.57", "assets": []}'

    monkeypatch.setattr(updater.urllib.request, "urlopen", lambda req, timeout, context: seen.append((req, context)) or Resp())
    with pytest.raises(updater.UpdateError, match="missing its installer"):
        updater.latest_release()
    req, context = seen[0]
    assert not req.unredirected_hdrs
    assert isinstance(context, updater.truststore.SSLContext)  # Windows' own certificate check
