"""A single background thread that processes extraction runs.

Runs are stored in the database, so work resumes after the app restarts
(files already processed are recognised by their fingerprint and skipped).
"""

from __future__ import annotations

import logging
import os
import threading

from django.db import close_old_connections
from django.utils import timezone

logger = logging.getLogger(__name__)

_thread: threading.Thread | None = None
_lock = threading.Lock()
_wake = threading.Event()


def _step() -> bool:
    """Process at most one unit of work. Returns True if something ran."""
    from . import pipeline
    from .models import ExtractionRun

    run = (
        ExtractionRun.objects.filter(status__in=[ExtractionRun.Status.QUEUED, ExtractionRun.Status.CLOUD])
        .order_by("created_at")
        .first()
    )
    if run is None:
        return False
    try:
        if run.status == ExtractionRun.Status.QUEUED:
            pipeline.process_run(run)
        else:
            pipeline.run_cloud(run)
    except Exception as exc:  # report, never crash the thread
        logger.exception("Run %s failed", run.pk)
        run.refresh_from_db()
        run.status = ExtractionRun.Status.ERROR
        run.message = str(exc)[:1000]
        run.finished_at = timezone.now()
        run.save()
    return True


def _loop() -> None:
    while True:
        close_old_connections()
        try:
            ran = _step()
        except Exception:  # database locked etc.
            logger.exception("Worker loop error")
            ran = False
        close_old_connections()
        if not ran:
            _wake.wait(timeout=3)
            _wake.clear()


def recover_interrupted() -> None:
    """Runs interrupted by closing the app go back to the queue."""
    from .models import ExtractionRun

    ExtractionRun.objects.filter(status=ExtractionRun.Status.RUNNING).update(
        status=ExtractionRun.Status.QUEUED
    )


def ensure_started() -> None:
    global _thread
    if os.environ.get("SCANLEDGER_SYNC_WORKER") == "1":
        while _step():
            pass
        return
    with _lock:
        if _thread is None or not _thread.is_alive():
            recover_interrupted()
            _thread = threading.Thread(target=_loop, name="scanledger-worker", daemon=True)
            _thread.start()
    _wake.set()


def kick() -> None:
    ensure_started()
