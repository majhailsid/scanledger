"""Settings for the automated tests: a throwaway data directory."""

import os
import tempfile

os.environ.setdefault("SCANLEDGER_DATA_DIR", tempfile.mkdtemp(prefix="scanledger-test-"))

from .settings import *  # noqa: E402,F403

LOGGING = {"version": 1, "disable_existing_loggers": False}
