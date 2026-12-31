import os

import pytest

from core import pipeline
from core.models import ExtractionRun, Field, SourceFile, SourceFolder
from core.samples import ensure_samples
from tests.helpers import make_client_tiff

pytestmark = pytest.mark.django_db


@pytest.fixture
def scans(tmp_path):
    root = tmp_path / "SCANNED FILES"
    make_client_tiff(root / "Files M" / "Image (3).tif")
    return root


def _run(folder, sub="Files M", mode="rules"):
    run = ExtractionRun.objects.create(folder=folder, subpath=sub, mode=mode)
    pipeline.process_run(run)
    run.refresh_from_db()
    return run


def test_end_to_end_rules_run_reads_file_without_touching_it(scans):
    ensure_samples()
    src = scans / "Files M" / "Image (3).tif"
    before = (src.read_bytes(), os.stat(src).st_mtime, sorted(p.name for p in scans.rglob("*")))
    folder = SourceFolder.objects.create(path=str(scans))

    run = _run(folder)

    assert run.status == "done", run.message
    assert run.files_done == 1
    sf = SourceFile.objects.get()
    assert sf.page_count == 3
    assert sf.customer_name == "Maple Grove Strata"
    values = {}
    for f in Field.objects.filter(record__record_type="customer").order_by("id"):
        values.setdefault(f.key, f.value)
    assert values["phone"] == "(604) 555-0142"
    assert values["email"] == "jane.smith@example.com"
    assert "1234 Oak Street" in values["site_address"]
    serials = sorted(Field.objects.filter(key="serial").values_list("value", flat=True))
    assert serials == ["DC77881", "RP12345"]
    labels = set(sf.opportunities.values_list("rule_id", flat=True))
    assert {"backflow_due", "heating_service", "tech_recommendation"} <= labels
    # Generic "Image (3).tif" gets a suggested name, but nothing is renamed.
    assert sf.suggested_name.startswith("1234-Oak Street")
    after = (src.read_bytes(), os.stat(src).st_mtime, sorted(p.name for p in scans.rglob("*")))
    assert before == after


def test_second_run_skips_unchanged_files(scans):
    ensure_samples()
    folder = SourceFolder.objects.create(path=str(scans))
    _run(folder)
    run2 = _run(folder)
    assert run2.files_done == 0 and run2.files_skipped == 1


def test_identical_copy_is_marked_duplicate(scans):
    ensure_samples()
    (scans / "Files M" / "copy.tif").write_bytes((scans / "Files M" / "Image (3).tif").read_bytes())
    folder = SourceFolder.objects.create(path=str(scans))
    run = _run(folder)
    assert run.files_done == 1 and run.files_skipped == 1
    assert SourceFile.objects.filter(duplicate_of__isnull=False).count() == 1


def test_subfolder_outside_root_is_refused(scans):
    ensure_samples()
    folder = SourceFolder.objects.create(path=str(scans / "Files M"))
    run = ExtractionRun.objects.create(folder=folder, subpath="../..", mode="rules")
    with pytest.raises(pipeline.RunError):
        pipeline.process_run(run)


def test_hybrid_waits_for_cost_approval(scans, monkeypatch):
    ensure_samples()
    folder = SourceFolder.objects.create(path=str(scans))
    run = _run(folder, mode="hybrid")
    # The printed test scan reads well, so few or no pages need the cloud.
    if run.cloud_pages_planned:
        assert run.status == "awaiting"
        assert run.estimated_cost > 0
    else:
        assert run.status == "done"


def test_upside_down_scan_is_turned_and_read(tmp_path):
    from tests.helpers import make_client_tiff

    ensure_samples()
    root = tmp_path / "SCANNED FILES"
    src = make_client_tiff(root / "Files M" / "Image.tif", upside_down=True)
    before = src.read_bytes()
    folder = SourceFolder.objects.create(path=str(root))

    run = _run(folder)

    assert run.status == "done", run.message
    sf = SourceFile.objects.get()
    assert sf.customer_name == "Maple Grove Strata"
    assert sf.pages.get(index=0).ocr_conf > 60
    assert src.read_bytes() == before  # the scan itself is never turned or rewritten


def test_reviewed_file_is_kept_when_scan_changes_until_reread(scans):
    from tests.helpers import BACKFLOW, COVER, INVOICE

    ensure_samples()
    folder = SourceFolder.objects.create(path=str(scans))
    _run(folder)
    phone = Field.objects.get(record__record_type="customer", key="phone")
    phone.value, phone.status = "(604) 555-9999", Field.Status.CORRECTED
    phone.save()
    # The office scans a new visit onto the end of the customer's TIFF.
    make_client_tiff(scans / "Files M" / "Image (3).tif", pages=[COVER, BACKFLOW, INVOICE, INVOICE])

    run = _run(folder)

    sf = SourceFile.objects.get()
    assert run.files_skipped == 1 and sf.status == "changed"
    assert Field.objects.get(pk=phone.pk).value == "(604) 555-9999"
    sf.status = SourceFile.Status.NEW  # what the Re-read button does
    sf.save()
    _run(folder)
    sf.refresh_from_db()
    assert sf.status == "extracted" and sf.page_count == 4


def test_template_edit_rereads_unreviewed_files(scans):
    from core.models import Template

    ensure_samples()
    folder = SourceFolder.objects.create(path=str(scans))
    _run(folder)
    Template.active().save()  # an edit moves updated_at past extracted_at
    assert _run(folder).files_done == 1


def test_in_subpath():
    assert pipeline.in_subpath("Files M\\x.tif", "files m/")
    assert pipeline.in_subpath("Files M/2019/x.tif", "Files M\\2019")
    assert not pipeline.in_subpath("Files MISC/x.tif", "Files M")
    assert pipeline.in_subpath("anything.tif", "")


def test_scan_listing_skips_the_apps_own_data_folder(tmp_path, monkeypatch):
    from core import documents
    from scanledger import paths

    (tmp_path / "scan.tif").write_bytes(b"")
    data = tmp_path / "data"
    (data / "pages").mkdir(parents=True)
    (data / "pages" / "1_abc_0.jpg").write_bytes(b"")
    monkeypatch.setattr(paths, "data_dir", lambda: data)
    assert [p.name for p in documents.discover(tmp_path)] == ["scan.tif"]
