from django.contrib.auth import views as auth_views
from django.urls import path

from . import views
from .auth_views import LoginView, locked_out

urlpatterns = [
    path("", views.queue, name="queue"),
    path("setup/", views.setup, name="setup"),
    path("login/", LoginView.as_view(), name="login"),
    path("locked/", locked_out, name="locked_out"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("users/", views.users, name="users"),
    path("users/<int:user_id>/toggle/", views.user_toggle, name="user_toggle"),
    path("files/<int:file_id>/", views.file_detail, name="file_detail"),
    path("files/<int:file_id>/flags/", views.file_flags, name="file_flags"),
    path("files/<int:file_id>/next/", views.next_file, name="next_file"),
    path("files/<int:file_id>/reread/", views.file_reread, name="file_reread"),
    path("pages/<int:page_id>/image/", views.page_image, name="page_image"),
    path("pages/<int:page_id>/mark/", views.page_mark, name="page_mark"),
    path("fields/<int:field_id>/", views.field_action, name="field_action"),
    path("fields/<int:field_id>/lines/<int:n>/", views.field_line_image, name="field_line_image"),
    path("fields/<int:field_id>/train/", views.field_train, name="field_train"),
    path("training/download/", views.training_download, name="training_download"),
    path("import/", views.import_view, name="import"),
    path("runs/<int:run_id>/", views.run_detail, name="run_detail"),
    path("runs/<int:run_id>/approve/", views.run_approve, name="run_approve"),
    path("runs/<int:run_id>/cancel/", views.run_cancel, name="run_cancel"),
    path("export/", views.export_view, name="export"),
    path("ignored/", views.ignored_view, name="ignored"),
    path("templates/", views.templates_view, name="templates"),
    path("templates/<int:template_id>/", views.template_edit, name="template_edit"),
    path("settings/", views.settings_view, name="settings"),
    path("audit/", views.audit_view, name="audit"),
]
