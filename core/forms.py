from __future__ import annotations

from pathlib import Path

from django import forms
from django.contrib.auth.forms import UserCreationForm

from . import conf
from .models import ExtractionRun, SourceFolder


class SetupForm(UserCreationForm):
    """First-run: create the administrator account."""

    class Meta(UserCreationForm.Meta):
        fields = ("username",)


class FolderForm(forms.Form):
    path = forms.CharField(
        label="Folder on this computer",
        max_length=1000,
        help_text=r"For example C:\Users\you\PHD Admin Automated - Documents\Office Operations\SCANNED FILES",
    )
    label = forms.CharField(label="Name (optional)", max_length=200, required=False)

    def clean_path(self):
        raw = self.cleaned_data["path"].strip().strip('"')
        path = Path(raw).expanduser()
        if not path.is_absolute():
            raise forms.ValidationError("Enter the full path of the folder.")
        if not path.is_dir():
            raise forms.ValidationError("That folder does not exist or is not reachable.")
        return str(path.resolve())


class RunForm(forms.Form):
    folder = forms.ModelChoiceField(queryset=SourceFolder.objects.all(), empty_label=None)
    subpath = forms.CharField(
        label="Only this subfolder (optional)",
        required=False,
        max_length=500,
        help_text="For example: Files M",
    )
    mode = forms.ChoiceField(choices=ExtractionRun.Mode.choices, initial="rules")

    def clean(self):
        data = super().clean()
        folder = data.get("folder")
        sub = (data.get("subpath") or "").strip().strip("/\\")
        data["subpath"] = sub
        if folder and sub:
            root = Path(folder.path).resolve()
            target = (root / sub).resolve()
            if target != root and root not in target.parents:
                raise forms.ValidationError("The subfolder must be inside the chosen folder.")
            if not target.exists():
                raise forms.ValidationError(f"'{sub}' was not found inside {folder.path}.")
        return data


class UploadForm(forms.Form):
    files = forms.FileField(
        label="Scanned files",
        widget=forms.ClearableFileInput(attrs={"allow_multiple_selected": True, "accept": ".tif,.tiff,.jpg,.jpeg,.png,.pdf"}),
    )


class ExportForm(forms.Form):
    folder = forms.ModelChoiceField(queryset=SourceFolder.objects.all(), required=False, empty_label="All folders")
    subpath = forms.CharField(label="Only this subfolder (optional)", required=False, max_length=500)
    only_with_opportunities = forms.BooleanField(required=False, label="Only customers with an opportunity")
    include_do_not_call = forms.BooleanField(
        required=False, label="Include customers marked Do not call (not recommended)"
    )


class SettingsForm(forms.Form):
    extraction_mode = forms.ChoiceField(choices=ExtractionRun.Mode.choices, label="Default extraction mode")
    cloud_model = forms.ChoiceField(choices=conf.CLOUD_MODELS, label="Cloud model (Hybrid mode)")
    cost_cap_per_run = forms.DecimalField(
        min_value=0, max_value=10000, decimal_places=2, label="Spending cap per run (USD)"
    )
    confidence_threshold = forms.FloatField(
        min_value=0.1, max_value=0.99, label="Flag values below this confidence (0-1)"
    )
    price_input = forms.DecimalField(min_value=0, decimal_places=4, label="Cloud price: input, USD per million tokens")
    price_output = forms.DecimalField(min_value=0, decimal_places=4, label="Cloud price: output, USD per million tokens")
    tesseract_cmd = forms.CharField(required=False, max_length=500, label="Tesseract location (leave blank for automatic)")
    own_details = forms.CharField(
        required=False,
        max_length=5000,
        widget=forms.Textarea(attrs={"rows": 5}),
        label="Details to ignore (your business, suppliers, agencies)",
        help_text=(
            "One per line: your business name, phone numbers, emails and addresses, and those of "
            "suppliers or permit agencies whose paperwork sits in client files. They are never taken "
            "as a customer's details. Web domains (e.g. supplier.com) work too."
        ),
    )


class ApiKeyForm(forms.Form):
    api_key = forms.CharField(
        label="Anthropic API key",
        widget=forms.PasswordInput(render_value=False, attrs={"autocomplete": "off"}),
        max_length=300,
    )

    def clean_api_key(self):
        key = self.cleaned_data["api_key"].strip()
        if not key.startswith("sk-ant-") or len(key) < 30 or any(c.isspace() for c in key):
            raise forms.ValidationError("That does not look like an Anthropic API key (it starts with sk-ant-).")
        return key


class UpdateTokenForm(forms.Form):
    token = forms.CharField(
        label="GitHub token (read-only)",
        widget=forms.PasswordInput(render_value=False, attrs={"autocomplete": "off"}),
        max_length=300,
    )

    def clean_token(self):
        token = self.cleaned_data["token"].strip()
        if not token.startswith(("github_pat_", "ghp_")) or len(token) < 30 or any(c.isspace() for c in token):
            raise forms.ValidationError("That does not look like a GitHub token (it starts with github_pat_).")
        return token


class TemplateForm(forms.Form):
    yaml_text = forms.CharField(widget=forms.Textarea(attrs={"rows": 30, "spellcheck": "false", "class": "font-monospace"}))


class StaffUserForm(UserCreationForm):
    is_admin = forms.BooleanField(required=False, label="Administrator")

    class Meta(UserCreationForm.Meta):
        fields = ("username",)
