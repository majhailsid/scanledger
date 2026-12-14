import time

import pytest
from django.contrib.auth import get_user_model
from django.test import Client, override_settings

pytestmark = pytest.mark.django_db

GOOD_PASSWORD = "correct-Horse-battery-77"


@pytest.fixture
def admin_user():
    return get_user_model().objects.create_superuser("admin", password=GOOD_PASSWORD)


def test_first_run_redirects_to_setup_and_setup_closes_afterwards(client):
    assert client.get("/").url == "/setup/"
    r = client.post("/setup/", {"username": "owner", "password1": GOOD_PASSWORD, "password2": GOOD_PASSWORD})
    assert r.status_code == 302
    user = get_user_model().objects.get(username="owner")
    assert user.is_superuser
    assert user.password.startswith("argon2")
    client.logout()
    assert Client().get("/setup/").url == "/login/"


@pytest.mark.parametrize("password", ["short", "password1234", "123456789012"])
def test_weak_passwords_rejected(client, password):
    r = client.post("/setup/", {"username": "owner", "password1": password, "password2": password})
    assert r.status_code == 200
    assert not get_user_model().objects.exists()


def test_pages_require_login(client, admin_user):
    for url in ["/", "/import/", "/export/", "/settings/", "/files/1/", "/pages/1/image/"]:
        r = client.get(url)
        assert r.status_code == 302 and r.url.startswith("/login/"), url


def test_staff_cannot_open_admin_pages(client, admin_user):
    get_user_model().objects.create_user("caller", password=GOOD_PASSWORD)
    client.force_login(get_user_model().objects.get(username="caller"))
    for url in ["/settings/", "/templates/", "/users/", "/audit/"]:
        assert client.get(url).status_code == 302, url
    assert client.get("/").status_code == 200


def test_lockout_after_five_failures(client, admin_user):
    for _ in range(5):
        client.post("/login/", {"username": "admin", "password": "wrong-password-x"})
    r = client.post("/login/", {"username": "admin", "password": GOOD_PASSWORD})
    assert r.status_code in (403, 429)
    assert b"locked" in r.content.lower()


def test_failed_login_is_audited_without_password(client, admin_user):
    from core.models import AuditLog

    client.post("/login/", {"username": "admin", "password": "wrong-password-x"})
    entry = AuditLog.objects.get(action="login_failed")
    assert "wrong-password-x" not in entry.detail


def test_security_headers(client, admin_user):
    client.force_login(get_user_model().objects.get(username="admin"))
    r = client.get("/")
    csp = r["Content-Security-Policy"]
    assert "default-src 'self'" in csp and "object-src 'none'" in csp and "frame-ancestors 'none'" in csp
    assert "unsafe-inline" not in csp and "unsafe-eval" not in csp
    assert r["X-Frame-Options"] == "DENY"
    assert r["X-Content-Type-Options"] == "nosniff"


def test_csrf_enforced():
    get_user_model().objects.create_superuser("admin", password=GOOD_PASSWORD)
    c = Client(enforce_csrf_checks=True)
    r = c.post("/login/", {"username": "admin", "password": GOOD_PASSWORD})
    assert r.status_code == 403


def test_unknown_host_rejected(client):
    r = client.get("/login/", HTTP_HOST="evil.example.com")
    assert r.status_code == 400


@override_settings(SCANLEDGER_LAUNCH_TOKEN="launch-secret-123")
def test_launch_token_required(admin_user):
    c = Client()
    assert c.get("/login/").status_code == 403
    assert c.get("/_launch/wrong").status_code == 403
    r = c.get("/_launch/launch-secret-123")
    assert r.status_code == 302
    assert c.get("/login/").status_code == 200


@override_settings(IDLE_LOCK_SECONDS=1)
def test_idle_lock(client, admin_user):
    client.force_login(get_user_model().objects.get(username="admin"))
    assert client.get("/").status_code == 200
    session = client.session
    session["_last_activity"] = time.time() - 5
    session.save()
    r = client.get("/")
    assert r.status_code == 302 and "locked=1" in r.url


def test_logout_requires_post(client, admin_user):
    client.force_login(get_user_model().objects.get(username="admin"))
    assert client.get("/logout/").status_code == 405


def test_api_key_never_rendered(client, admin_user, monkeypatch):
    from core import secrets_store

    monkeypatch.setattr(secrets_store, "get_api_key", lambda account=secrets_store.ACCOUNT: "sk-ant-api03-SECRETSECRETSECRET-abcd" if account == secrets_store.ACCOUNT else "github_pat_SECRETSECRETSECRET_wxyz")
    client.force_login(get_user_model().objects.get(username="admin"))
    body = client.get("/settings/").content.decode()
    assert "SECRETSECRET" not in body
    assert "abcd" in body  # last four characters only


def test_page_image_path_traversal_blocked(client, admin_user):
    from core.models import Page, SourceFile, SourceFolder

    folder = SourceFolder.objects.create(path="/tmp")
    sf = SourceFile.objects.create(folder=folder, rel_path="x.tif", sha256="0" * 64)
    page = Page.objects.create(source_file=sf, index=0, image_name="../secret_key")
    client.force_login(get_user_model().objects.get(username="admin"))
    assert client.get(f"/pages/{page.pk}/image/").status_code == 404


def test_template_yaml_cannot_execute_code(client, admin_user):
    from core.template_schema import TemplateError, parse

    with pytest.raises(TemplateError):
        parse("!!python/object/apply:os.system ['echo hacked']")


def test_only_admin_approves_cloud_spend_and_never_above_the_cap(client, admin_user, tmp_path, monkeypatch):
    from decimal import Decimal

    monkeypatch.setattr("core.worker.kick", lambda: None)

    from core.models import ExtractionRun, SourceFolder

    folder = SourceFolder.objects.create(path=str(tmp_path))
    run = ExtractionRun.objects.create(folder=folder, mode="hybrid", status="awaiting", cost_cap=Decimal("10"))
    client.force_login(get_user_model().objects.create_user("caller", password=GOOD_PASSWORD))
    client.post(f"/runs/{run.pk}/approve/", {"cost_cap": "9999"})
    run.refresh_from_db()
    assert run.status == "awaiting"
    client.force_login(admin_user)
    client.post(f"/runs/{run.pk}/approve/", {"cost_cap": "NaN"})
    client.post(f"/runs/{run.pk}/approve/", {"cost_cap": "9999"})  # already approved: 404, nothing changes
    run.refresh_from_db()
    assert run.status == "cloud" and run.cost_cap == Decimal("10")
