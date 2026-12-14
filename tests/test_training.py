import io
import zipfile

import pytest
from django.contrib.auth import get_user_model
from PIL import Image

from core.models import AuditLog, Field, Record, SourceFile, SourceFolder, TrainingExample
from scanledger.paths import page_cache_dir, training_dir

pytestmark = pytest.mark.django_db


@pytest.fixture
def hw_field(tmp_path):
    Image.new("L", (120, 30), 255).save(page_cache_dir() / "1_abc_2_hw1.png")
    Image.new("L", (120, 30), 255).save(page_cache_dir() / "1_abc_2_hw2.png")
    sf = SourceFile.objects.create(folder=SourceFolder.objects.create(path=str(tmp_path)), rel_path="Files M/Image.tif")
    rec = Record.objects.create(source_file=sf, record_type="customer")
    return Field.objects.create(
        record=rec, key="phone", value="(604) 555-0123", confidence=0.6, extractor="handwriting",
        lines=[{"image": "1_abc_2_hw1.png", "text": "1-604.555-0123"}, {"image": "1_abc_2_hw2.png", "text": "604-555-0124"}],
    )


@pytest.fixture
def staff(client):
    user = get_user_model().objects.create_user("caller", password="correct-Horse-battery-77")
    client.force_login(user)
    return client


def test_operator_adds_boxes_to_training_examples(staff, hw_field):
    page = staff.get(f"/files/{hw_field.record.source_file_id}/")
    assert b"Add to training examples" in page.content
    assert staff.get(f"/fields/{hw_field.pk}/lines/0/").status_code == 200

    form = staff.get(f"/fields/{hw_field.pk}/train/")
    assert b'value="1-604.555-0123"' in form.content  # starts from what was read
    r = staff.post(f"/fields/{hw_field.pk}/train/", {"text-0": "1-604-555-0123", "text-1": ""})

    assert b"Added 1 training example" in r.content
    ex = TrainingExample.objects.get()
    assert ex.text == "1-604-555-0123" and (training_dir() / ex.image_name).is_file()
    hw_field.refresh_from_db()
    assert hw_field.lines[0]["trained"] and not hw_field.lines[1].get("trained")  # the skipped box stays offered
    assert AuditLog.objects.filter(action="training_examples_added").exists()
    staff.post(f"/fields/{hw_field.pk}/train/", {"text-0": "again"})
    assert TrainingExample.objects.count() == 1  # a box is never added twice


def test_box_image_cannot_reach_outside_page_cache(staff, hw_field):
    hw_field.lines = [{"image": "../db.sqlite3", "text": "x"}]
    hw_field.save()
    assert staff.get(f"/fields/{hw_field.pk}/lines/0/").status_code == 404
    assert staff.get(f"/fields/{hw_field.pk}/lines/5/").status_code == 404
    staff.post(f"/fields/{hw_field.pk}/train/", {"text-0": "x"})
    assert not TrainingExample.objects.exists()


def test_only_admin_downloads_training_set(staff, hw_field):
    staff.post(f"/fields/{hw_field.pk}/train/", {"text-0": "1-604-555-0123", "text-1": "604-555-0124"})
    assert staff.get("/training/download/").status_code == 302
    admin = get_user_model().objects.create_superuser("owner", password="correct-Horse-battery-77")
    staff.force_login(admin)
    r = staff.get("/training/download/")
    zf = zipfile.ZipFile(io.BytesIO(r.content))
    labels = zf.read("labels.csv").decode()
    assert "1-604-555-0123" in labels and "604-555-0124" in labels
    assert len([n for n in zf.namelist() if n.startswith("images/")]) == 2
