from __future__ import annotations

import logging

logger = logging.getLogger("scanledger.audit")


def log(request_or_user, action: str, detail: str = "") -> None:
    """Record a security-relevant event. Never pass secrets in ``detail``."""
    from .models import AuditLog

    user = getattr(request_or_user, "user", request_or_user)
    if user is not None and not getattr(user, "is_authenticated", False):
        user = None
    username = getattr(user, "username", "") if user else ""
    AuditLog.objects.create(user=user, username=username, action=action, detail=detail[:2000])
    logger.info("%s %s %s", username or "-", action, detail[:200])
