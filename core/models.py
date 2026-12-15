"""Data model.

A *source file* is one scanned client file (a multi-page TIFF, a PDF, an image).
Its pages are OCR'd; extractors propose *records* (a customer, a service visit,
a backflow test...) made of *fields*. Staff review the fields. Opportunities
are computed from the reviewed (or proposed) values.
"""

from __future__ import annotations

from pathlib import Path

from django.conf import settings
from django.db import models
from django.utils import timezone


class Template(models.Model):
    """A user-defined extraction template, stored as YAML."""

    name = models.CharField(max_length=200)
    slug = models.SlugField(max_length=100, unique=True)
    yaml_text = models.TextField()
    is_active = models.BooleanField(default=False)
    edited = models.BooleanField(default=False)  # changed by a person; built-in templates are refreshed only when False
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name

    @classmethod
    def active(cls) -> Template | None:
        return cls.objects.filter(is_active=True).first() or cls.objects.first()


class SourceFolder(models.Model):
    """A folder on this computer that scanledger reads from (never writes to)."""

    path = models.CharField(max_length=1000, unique=True)
    label = models.CharField(max_length=200, blank=True)
    added_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return self.label or self.path

    @property
    def exists(self) -> bool:
        return Path(self.path).is_dir()


class SourceFile(models.Model):
    class Status(models.TextChoices):
        NEW = "new", "New"
        PROCESSING = "processing", "Processing"
        EXTRACTED = "extracted", "Extracted"
        ERROR = "error", "Error"
        MISSING = "missing", "Missing from folder"
        CHANGED = "changed", "Changed since import"

    folder = models.ForeignKey(SourceFolder, on_delete=models.CASCADE, related_name="files")
    rel_path = models.CharField(max_length=1000)
    sha256 = models.CharField(max_length=64, db_index=True)
    size = models.BigIntegerField(default=0)
    mtime = models.FloatField(default=0)
    page_count = models.IntegerField(default=0)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.NEW)
    error = models.TextField(blank=True)
    imported_at = models.DateTimeField(default=timezone.now)
    extracted_at = models.DateTimeField(null=True, blank=True)
    last_worked_at = models.DateTimeField(null=True, blank=True)
    duplicate_of = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.SET_NULL, related_name="duplicates"
    )

    # Denormalised for the queue table and search.
    customer_name = models.CharField(max_length=300, blank=True)
    site_summary = models.CharField(max_length=500, blank=True)
    suggested_name = models.CharField(max_length=300, blank=True)
    needs_check_count = models.IntegerField(default=0)

    do_not_call = models.BooleanField(default=False)
    opted_out_at = models.DateField(null=True, blank=True)

    class Meta:
        unique_together = [("folder", "rel_path")]
        ordering = ["rel_path"]

    def __str__(self) -> str:
        return self.rel_path

    @property
    def abs_path(self) -> Path:
        return Path(self.folder.path) / self.rel_path

    @property
    def filename(self) -> str:
        return Path(self.rel_path).name

    @property
    def looks_unnamed(self) -> bool:
        from .naming import is_generic_name

        return is_generic_name(self.filename)


class Page(models.Model):
    source_file = models.ForeignKey(SourceFile, on_delete=models.CASCADE, related_name="pages")
    index = models.IntegerField()  # 0-based
    image_name = models.CharField(max_length=200)  # file name inside the page cache
    width = models.IntegerField(default=0)
    height = models.IntegerField(default=0)
    ocr_text = models.TextField(blank=True)
    lines = models.JSONField(default=list)  # [{"text", "box": [x, y, w, h], "conf"}]
    ocr_conf = models.FloatField(default=0)
    doc_types = models.JSONField(default=list)
    needs_cloud = models.BooleanField(default=False)
    skip_reason = models.CharField(max_length=200, blank=True)  # why the page was left out, e.g. an ignored form
    cloud_done = models.BooleanField(default=False)
    error = models.TextField(blank=True)

    class Meta:
        unique_together = [("source_file", "index")]
        ordering = ["source_file", "index"]

    @property
    def number(self) -> int:
        return self.index + 1


class Record(models.Model):
    source_file = models.ForeignKey(SourceFile, on_delete=models.CASCADE, related_name="records")
    record_type = models.CharField(max_length=100)
    page = models.ForeignKey(Page, null=True, blank=True, on_delete=models.SET_NULL)
    position = models.IntegerField(default=0)

    class Meta:
        ordering = ["record_type", "position", "id"]

    def value(self, key: str) -> str:
        for field in self.fields.all():
            if field.key == key:
                return field.effective_value
        return ""

    def as_dict(self) -> dict[str, str]:
        return {f.key: f.effective_value for f in self.fields.all()}


class Field(models.Model):
    class Status(models.TextChoices):
        PROPOSED = "proposed", "Needs check"
        APPROVED = "approved", "Approved"
        CORRECTED = "corrected", "Corrected"
        UNREADABLE = "unreadable", "Unreadable"
        DEFERRED = "deferred", "Deferred"

    record = models.ForeignKey(Record, on_delete=models.CASCADE, related_name="fields")
    key = models.CharField(max_length=100)
    value = models.TextField(blank=True)
    original_value = models.TextField(blank=True)
    confidence = models.FloatField(default=0)
    page = models.ForeignKey(Page, null=True, blank=True, on_delete=models.SET_NULL)
    box = models.JSONField(null=True, blank=True)  # [x, y, w, h] in page pixels
    evidence = models.TextField(blank=True)
    extractor = models.CharField(max_length=20, default="rules")
    # Handwriting: [{"image": file in the page cache, "text": what was read, "trained": bool}]
    lines = models.JSONField(default=list, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PROPOSED)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["record", "id"]

    @property
    def effective_value(self) -> str:
        if self.status == self.Status.UNREADABLE:
            return ""
        return self.value

    @property
    def untrained_lines(self) -> int:
        return sum(1 for line in self.lines if not line.get("trained"))

    @property
    def is_reviewed(self) -> bool:
        return self.status in (self.Status.APPROVED, self.Status.CORRECTED, self.Status.UNREADABLE)


class Opportunity(models.Model):
    source_file = models.ForeignKey(
        SourceFile, on_delete=models.CASCADE, related_name="opportunities"
    )
    rule_id = models.CharField(max_length=100)
    label = models.CharField(max_length=200)
    site = models.CharField(max_length=500, blank=True)
    reason = models.TextField()
    due_date = models.DateField(null=True, blank=True)
    page = models.ForeignKey(Page, null=True, blank=True, on_delete=models.SET_NULL)
    evidence = models.TextField(blank=True)

    class Meta:
        ordering = ["source_file", "due_date", "id"]


class ExtractionRun(models.Model):
    class Mode(models.TextChoices):
        RULES = "rules", "Rules only (free, on this computer)"
        HYBRID = "hybrid", "Hybrid (rules + cloud for hard pages)"

    class Status(models.TextChoices):
        QUEUED = "queued", "Queued"
        RUNNING = "running", "Reading pages"
        AWAITING_APPROVAL = "awaiting", "Waiting for cost approval"
        CLOUD = "cloud", "Cloud extraction"
        DONE = "done", "Done"
        ERROR = "error", "Error"
        CANCELLED = "cancelled", "Cancelled"

    folder = models.ForeignKey(SourceFolder, on_delete=models.CASCADE, related_name="runs")
    subpath = models.CharField(max_length=1000, blank=True)
    mode = models.CharField(max_length=10, choices=Mode.choices, default=Mode.RULES)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.QUEUED)
    started_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    files_total = models.IntegerField(default=0)
    files_done = models.IntegerField(default=0)
    files_skipped = models.IntegerField(default=0)
    files_failed = models.IntegerField(default=0)
    pages_done = models.IntegerField(default=0)
    cloud_pages_planned = models.IntegerField(default=0)
    cloud_pages_done = models.IntegerField(default=0)
    estimated_cost = models.DecimalField(max_digits=10, decimal_places=4, default=0)
    actual_cost = models.DecimalField(max_digits=10, decimal_places=4, default=0)
    cost_cap = models.DecimalField(max_digits=10, decimal_places=2, default=10)
    cloud_model = models.CharField(max_length=100, blank=True)
    message = models.TextField(blank=True)
    cancel_requested = models.BooleanField(default=False)

    class Meta:
        ordering = ["-created_at"]

    @property
    def is_active(self) -> bool:
        return self.status in (
            self.Status.QUEUED,
            self.Status.RUNNING,
            self.Status.AWAITING_APPROVAL,
            self.Status.CLOUD,
        )


class AppSetting(models.Model):
    key = models.CharField(max_length=100, unique=True)
    value = models.JSONField()


class AuditLog(models.Model):
    at = models.DateTimeField(auto_now_add=True, db_index=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL
    )
    username = models.CharField(max_length=150, blank=True)
    action = models.CharField(max_length=100)
    detail = models.TextField(blank=True)

    class Meta:
        ordering = ["-at"]


class TrainingExample(models.Model):
    """A handwritten box and the text a person says is written in it, for fine-tuning."""

    image_name = models.CharField(max_length=200)  # file in the training folder
    text = models.CharField(max_length=300)
    field = models.ForeignKey(Field, null=True, blank=True, on_delete=models.SET_NULL)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["id"]
