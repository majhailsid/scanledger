from __future__ import annotations

from pathlib import Path

from .models import Template
from .template_schema import parse

SAMPLES_DIR = Path(__file__).resolve().parent / "sample_templates"
SAMPLES = {"field-service": "field_service.yaml", "generic": "generic.yaml"}


def sample_text(slug: str) -> str:
    return (SAMPLES_DIR / SAMPLES[slug]).read_text(encoding="utf-8")


def ensure_samples() -> None:
    """Install the bundled templates once; the first becomes active."""
    for slug in SAMPLES:
        if Template.objects.filter(slug=slug).exists():
            continue
        text = sample_text(slug)
        spec = parse(text)
        Template.objects.create(
            name=spec.name, slug=slug, yaml_text=text, is_active=not Template.objects.filter(is_active=True).exists()
        )
