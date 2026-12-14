from __future__ import annotations

from django.contrib.auth import views as auth_views
from django.shortcuts import render


class LoginView(auth_views.LoginView):
    template_name = "registration/login.html"
    redirect_authenticated_user = True

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["locked"] = self.request.GET.get("locked") == "1"
        return ctx


def locked_out(request, *args, **kwargs):
    return render(request, "registration/locked_out.html", status=403)
