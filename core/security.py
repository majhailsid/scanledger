"""Security middleware and checks for the desktop app.

* LaunchTokenMiddleware: the desktop launcher starts the local server with a
  random token and opens the app window on ``/_launch/<token>``. That sets an
  HttpOnly cookie; any request without it is refused. Other programs on the
  computer (and other browser tabs) cannot use the app even though it listens
  on 127.0.0.1.
* LoginRequiredMiddleware: every page needs a signed-in user, except the
  login, first-run setup and static files.
* IdleLockMiddleware: signs the user out after a period of inactivity.
"""

from __future__ import annotations

import hmac

# subprocess only runs the fixed PowerShell BitLocker query in bitlocker_status().
import subprocess  # nosec B404
import sys
import time

from django.conf import settings
from django.contrib.auth import logout
from django.http import HttpResponseForbidden, HttpResponseRedirect
from django.shortcuts import redirect
from django.urls import reverse

LAUNCH_COOKIE = "scanledger_launch"

PUBLIC_PREFIXES = ("/login/", "/setup/", "/static/", "/_launch/", "/locked/")


class LaunchTokenMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        token = settings.SCANLEDGER_LAUNCH_TOKEN
        if not token:
            return self.get_response(request)

        if request.path.startswith("/_launch/"):
            supplied = request.path[len("/_launch/"):].strip("/")
            if not hmac.compare_digest(supplied.encode(), token.encode()):
                return HttpResponseForbidden("Invalid launch link.")
            response = HttpResponseRedirect("/")
            response.set_cookie(
                LAUNCH_COOKIE, token, httponly=True, samesite="Strict", secure=False
            )
            return response

        cookie = request.COOKIES.get(LAUNCH_COOKIE, "")
        if not hmac.compare_digest(cookie.encode(), token.encode()):
            return HttpResponseForbidden(
                "scanledger only accepts connections from its own app window."
            )
        return self.get_response(request)


class LoginRequiredMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        path = request.path
        if path.startswith(PUBLIC_PREFIXES) or path.startswith("/admin/login/"):
            return self.get_response(request)
        if not request.user.is_authenticated:
            from django.contrib.auth import get_user_model

            if not get_user_model().objects.exists():
                return redirect("setup")
            if path.startswith("/admin/"):
                return redirect(f"{reverse('login')}?next={path}")
            return redirect(f"{reverse('login')}?next={path}")
        return self.get_response(request)


class IdleLockMiddleware:
    SESSION_KEY = "_last_activity"

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.user.is_authenticated:
            now = time.time()
            last = request.session.get(self.SESSION_KEY)
            # HTMX status polling must not keep an idle session alive.
            is_poll = request.headers.get("X-Scanledger-Poll") == "1"
            if last and now - last > settings.IDLE_LOCK_SECONDS:
                from . import audit

                audit.log(request, "auto_lock", "Signed out after inactivity")
                logout(request)
                if request.headers.get("HX-Request"):
                    response = HttpResponseRedirect(reverse("login"))
                    response["HX-Redirect"] = reverse("login") + "?locked=1"
                    return response
                return redirect(reverse("login") + "?locked=1")
            if not is_poll:
                request.session[self.SESSION_KEY] = now
        return self.get_response(request)


def is_admin(user) -> bool:
    return bool(user and user.is_authenticated and user.is_superuser)


def _powershell() -> str:
    """Full path to Windows PowerShell, so a program named powershell.exe
    elsewhere on PATH can never be run instead."""
    import os

    root = os.environ.get("SYSTEMROOT", r"C:\Windows")
    return os.path.join(root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe")


def bitlocker_status(drive: str = "C:") -> str:
    """Return "on", "off" or "unknown" for BitLocker on Windows.

    Uses the shell's BitLockerProtection property, which does not need
    administrator rights. 1 = on, 3 = on (encrypting); 2 = off.
    """
    if sys.platform != "win32":
        return "unknown"
    script = (
        "(New-Object -ComObject Shell.Application).NameSpace('%s').Self."
        "ExtendedProperty('System.Volume.BitLockerProtection')" % drive
    )
    try:
        # Fixed command line; `drive` is never user input.
        out = subprocess.run(  # nosec B603
            [_powershell(), "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    if out in ("1", "3", "5"):
        return "on"
    if out in ("2", "0"):
        return "off"
    return "unknown"
