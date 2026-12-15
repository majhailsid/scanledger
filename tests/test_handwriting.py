import pytesseract
import pytest
from PIL import Image, ImageDraw, ImageFont

from core.extract import handwriting
from core.samples import sample_text
from core.template_schema import parse
from tests.helpers import FONT


def _reading_spec():
    """The sample template with the service order read instead of ignored."""
    return parse(sample_text("field-service").replace("ignore: true", "ignore: false"))


def _form_page() -> Image.Image:
    """The sample PHD form at twice the measured size, scanned sideways, with two boxes filled in."""
    page = Image.new("L", (3200, 2570), 255)
    draw = ImageDraw.Draw(page)
    font = ImageFont.truetype(FONT, 40)
    draw.text((350, 116), "Plumbing", font=font, fill=0)
    draw.text((2314, 2468), "LICENSED", font=font, fill=0)
    draw.text((1400, 2256), "Plumbing", font=font, fill=0)  # printed twice, like the cheque line
    draw.text((250, 376), "MAPLE GROVE STRATA", font=font, fill=0)  # customer name box
    draw.text((1022, 538), "604-555-0142", font=font, fill=0)  # job phone box
    return page.rotate(-90, expand=True)


def test_form_boxes_are_found_and_read(monkeypatch):
    # Stand-in for TrOCR: reads the printed test text, so the test needs no 2 GB model.
    monkeypatch.setattr(handwriting, "_read", lambda img: pytesseract.image_to_string(img).strip())
    spec = _reading_spec()

    records = handwriting.read_page(_form_page(), "PHDPlumbing@hotmail.com", spec, 2)

    assert [r.record_type for r in records] == ["customer"]  # empty boxes are skipped, not invented
    fields = records[0].fields
    assert fields["name"].value == "MAPLE GROVE STRATA"
    assert "604-555-0142" in fields["phone"].value
    assert fields["name"].confidence < 0.75 and fields["name"].extractor == "handwriting"
    assert handwriting.read_page(_form_page(), "some other company", spec, 2) == []


@pytest.mark.django_db
def test_form_value_beats_page_guess_but_not_file_name(tmp_path):
    from core import pipeline
    from core.extract.base import FieldDraft, RecordDraft
    from core.models import Field, Record, SourceFile, SourceFolder
    from core.samples import ensure_samples

    ensure_samples()
    _, spec = pipeline.active_template()
    folder = SourceFolder.objects.create(path=str(tmp_path))
    sf = SourceFile.objects.create(folder=folder, rel_path="Files M/Image.tif")
    page = sf.pages.create(index=0, image_name="x.jpg")
    rec = Record.objects.create(source_file=sf, record_type="customer", page=page)
    for key, value, extractor in [("name", "SERVICE AUTHORIZATION", "rules"), ("site_address", "1234-56 AVE", "filename")]:
        Field.objects.create(record=rec, key=key, value=value, confidence=0.9, extractor=extractor)

    def hw(value):
        return FieldDraft(value=value, confidence=0.6, page_index=0, extractor="handwriting")

    draft = RecordDraft(record_type="customer", page_index=0)
    draft.fields = {"name": hw("Harbour Cafe Inc"), "site_address": hw("101-500 Main St"), "phone": hw("ellphones")}
    pipeline.merge_drafts(sf, page, [draft], spec)

    values = {f.key: f.value for f in rec.fields.all()}
    assert values["name"] == "Harbour Cafe Inc"  # a box on the form beats a label guess
    assert values["site_address"] == "1234-56 AVE"  # the typed file name wins
    assert "phone" not in values  # an unreadable handwritten number is dropped


def test_each_read_box_is_kept_for_review(monkeypatch):
    monkeypatch.setattr(handwriting, "_read", lambda img: pytesseract.image_to_string(img).strip())
    records = handwriting.read_page(_form_page(), "PHDPlumbing@hotmail.com", _reading_spec(), 2)
    line = records[0].fields["name"].lines[0]
    assert line["text"] == "MAPLE GROVE STRATA" and line["image"].size[0] > 100


def test_free_writing_area_is_cut_into_lines():
    img = Image.new("L", (900, 300), 255)
    d = ImageDraw.Draw(img)
    font = ImageFont.truetype(FONT, 40)
    d.line([(0, 150), (900, 150)], fill=0, width=2)  # printed ruled line, ignored
    d.text((20, 40), "LOCHINVAR BOILER", fill=0, font=font)
    d.text((20, 200), "604 555 0188", fill=0, font=font)
    assert len(handwriting._split_lines(img, 1.0)) == 2


@pytest.mark.django_db
def test_ignored_form_is_skipped_without_the_reader_and_listed(client, tmp_path, monkeypatch):
    from django.contrib.auth import get_user_model

    from core import pipeline
    from core.models import ExtractionRun, Field, Page, SourceFolder
    from core.samples import ensure_samples

    ensure_samples()
    monkeypatch.setattr(handwriting, "available", lambda: False)  # the office install has no handwriting model
    page = _form_page().rotate(90, expand=True)  # upright, then add the printed email the form is matched by
    ImageDraw.Draw(page).text((350, 60), "PHDPlumbing@hotmail.com", font=ImageFont.truetype(FONT, 40), fill=0)
    page.rotate(-90, expand=True).save(tmp_path / "Image.tif")
    folder = SourceFolder.objects.create(path=str(tmp_path))
    pipeline.process_run(ExtractionRun.objects.create(folder=folder, mode="rules"))

    p = Page.objects.get()
    assert p.skip_reason == "Ignored form: PHD service order" and p.doc_types == ["skipped"]
    assert not Field.objects.filter(value__icontains="MAPLE GROVE").exists()
    client.force_login(get_user_model().objects.create_user("caller", password="correct-Horse-battery-77"))
    body = client.get("/ignored/").content.decode()
    assert "Image.tif" in body and "Ignored form: PHD service order" in body
