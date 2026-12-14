from io import BytesIO

import pytest
from openpyxl import load_workbook

from core import exporter, pipeline
from core.models import ExtractionRun, Field, SourceFile, SourceFolder, Template
from core.samples import ensure_samples
from core.template_schema import parse
from tests.helpers import make_client_tiff

pytestmark = pytest.mark.django_db


@pytest.fixture
def extracted(tmp_path):
    ensure_samples()
    make_client_tiff(tmp_path / "Files M" / "Image.tif")
    folder = SourceFolder.objects.create(path=str(tmp_path))
    run = ExtractionRun.objects.create(folder=folder, mode="rules")
    pipeline.process_run(run)
    return SourceFile.objects.get()


def _book(**kw):
    spec = parse(Template.active().yaml_text)
    content, n = exporter.build_workbook(spec, exporter.ExportOptions(**kw))
    return load_workbook(BytesIO(content)), n


def test_call_list_columns_and_values(extracted):
    wb, n = _book()
    ws = wb["Call list"]
    assert "Do Not Call" in ws["A1"].value
    headers = [c.value for c in ws[2]]
    for h in ["Customer", "Phone", "Email", "Site address", "Last work date", "Backflow devices",
              "Needs check", "Do not call", "Call outcome", "Notes"]:
        assert h in headers
    row = {h: c.value for h, c in zip(headers, ws[3])}
    assert row["Customer"] == "Maple Grove Strata"
    assert row["Phone"] == "(604) 555-0142"
    assert ws.cell(row=3, column=headers.index("Phone") + 1).hyperlink.target == "tel:6045550142"
    assert row["Last work date"] == "2022-11-02"
    assert "RP12345" in row["Backflow devices"] and "DC77881" in row["Backflow devices"]
    assert row["Backflow test due?"].startswith("Yes")
    assert ws.freeze_panes == "B3"
    assert wb["Opportunities"].max_row >= 4


def test_do_not_call_excluded_by_default(extracted):
    extracted.do_not_call = True
    extracted.save()
    _, n = _book()
    assert n == 0
    _, n = _book(include_do_not_call=True)
    assert n == 1


def test_formula_text_is_stored_as_text(extracted):
    f = Field.objects.get(record__record_type="customer", key="contact_person")
    f.value = '=HYPERLINK("http://evil","x")'
    f.save()
    wb, _ = _book()
    ws = wb["Call list"]
    headers = [c.value for c in ws[2]]
    cell = ws.cell(row=3, column=headers.index("Contact person") + 1)
    assert cell.data_type == "s"


def test_export_view_downloads_xlsx(client, extracted):
    from django.contrib.auth import get_user_model

    client.force_login(get_user_model().objects.create_user("caller", password="correct-Horse-battery-77"))
    r = client.post("/export/", {})
    assert r.status_code == 200
    assert r["Content-Type"].startswith("application/vnd.openxmlformats")
    from core.models import AuditLog

    assert AuditLog.objects.filter(action="export").exists()


def test_do_not_call_follows_the_customer_to_other_files(extracted):
    # The same customer also has an unnamed scan elsewhere, marked Do not call there.
    SourceFile.objects.create(
        folder=extracted.folder, rel_path="ONE TIMELINE/Image.tif", sha256="x", status="extracted",
        customer_name="MAPLE GROVE STRATA.", do_not_call=True,
    )
    _, n = _book()
    assert n == 0
    wb, n = _book(include_do_not_call=True)
    headers = [c.value for c in wb["Call list"][2]]
    assert n == 2 and wb["Call list"].cell(row=3, column=headers.index("Do not call") + 1).value == "Yes"
