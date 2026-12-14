from __future__ import annotations

from .security import is_admin


def app_context(request):
    user = getattr(request, "user", None)
    return {"is_admin": is_admin(user)}
