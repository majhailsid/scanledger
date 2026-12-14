from django.contrib import admin
from django.urls import include, path

admin.site.site_header = "scanledger administration"
admin.site.site_title = "scanledger"

urlpatterns = [
    path("admin/", admin.site.urls),
    path("", include("core.urls")),
]
