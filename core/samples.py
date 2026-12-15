from __future__ import annotations

from pathlib import Path

from .models import Template
from .template_schema import parse

SAMPLES_DIR = Path(__file__).resolve().parent / "sample_templates"
SAMPLES = {"field-service": "field_service.yaml", "generic": "generic.yaml"}


def sample_text(slug: str) -> str:
    return (SAMPLES_DIR / SAMPLES[slug]).read_text(encoding="utf-8")


def ensure_samples() -> None:
    """Install the bundled templates; the first becomes active. After an update, a bundled
    template nobody has edited is refreshed to the new version (its unreviewed files are re-read)."""
    for slug in SAMPLES:
        text = sample_text(slug)
        spec = parse(text)
        tpl = Template.objects.filter(slug=slug).first()
        if tpl:
            if not tpl.edited and tpl.yaml_text != text:
                tpl.yaml_text, tpl.name = text, spec.name
                tpl.save()
            continue
        Template.objects.create(
            name=spec.name, slug=slug, yaml_text=text, is_active=not Template.objects.filter(is_active=True).exists()
        )
