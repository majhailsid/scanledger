"""scanledger desktop launcher.

Starts the app's local server on 127.0.0.1 (a random free port, never reachable
from other computers), creates a one-time launch token, and opens the app in a
native window. Closing the window stops the app.

    python desktop.py            # native window (pywebview)
    python desktop.py --browser  # open in the default browser instead
"""

from __future__ import annotations

import argparse
import logging
import os
import secrets
import socket
import sys
import threading
import time
import webbrowser


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def main() -> None:
    parser = argparse.ArgumentParser(description="scanledger")
    parser.add_argument("--browser", action="store_true", help="open in the default web browser")
    args = parser.parse_args()

    token = secrets.token_urlsafe(32)
    os.environ["SCANLEDGER_LAUNCH_TOKEN"] = token
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "scanledger.settings")

    import django

    django.setup()
    from django.core.management import call_command

    call_command("migrate", interactive=False, verbosity=0)

    from core import worker
    from core.samples import ensure_samples

    ensure_samples()
    worker.ensure_started()

    from waitress import create_server

    from scanledger.wsgi import application

    port = _free_port()
    server = create_server(application, host="127.0.0.1", port=port, threads=6, ident="scanledger")
    threading.Thread(target=server.run, name="scanledger-http", daemon=True).start()
    url = f"http://127.0.0.1:{port}/_launch/{token}"
    logging.getLogger("scanledger").info("scanledger running on 127.0.0.1:%s", port)

    if not args.browser:
        try:
            import webview

            webview.create_window("scanledger", url, width=1440, height=920, min_size=(1000, 700))
            webview.start(private_mode=True)
            server.close()
            return
        except Exception as exc:  # no GUI toolkit available: fall back to the browser
            print(f"Native window unavailable ({exc}); opening in your browser.", file=sys.stderr)

    webbrowser.open(url)
    print("scanledger is running. Press Ctrl+C to stop.")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        server.close()


if __name__ == "__main__":
    main()
