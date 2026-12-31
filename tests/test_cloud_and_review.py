import json
from decimal import Decimal
from types import SimpleNamespace

import pytest
from django.contrib.auth import get_user_model
from PIL import Image

from core import pipeline
from core.extract import cloud
from core.models import ExtractionRun, Field, Page, SourceFile, SourceFolder
from core.samples import ensure_samples
from tests.helpers import make_client_tiff

pytestmark = pytest.mark.django_db

HANDWRITTEN_COVER = ["~~ ~~~"]  # OCR finds nothing useful: needs the cloud


@pytest.fixture
def hard_file(tmp_path):
    ensure_samples()
    make_client_tiff(tmp_path / "Files M" / "Image.tif", pages=[HANDWRITTEN_COVER, ["INVOICE", "Service date: 2021-02-03", "Work performed: Boiler service"]])
    folder = SourceFolder.objects.create(path=str(tmp_path))
    return folder


class FakeMessages:
    def __init__(self, payload, calls):
        self.payload, self.calls = payload, calls

    def create(self, **kwargs):
        self.calls.append(kwargs)
        import json

        return SimpleNamespace(
            stop_reason="end_turn",
            usage=SimpleNamespace(input_tokens=3000, output_tokens=400),
            content=[SimpleNamespace(type="text", text=json.dumps(self.payload))],
        )


def _fake_anthropic(monkeypatch, payload, calls):
    import anthropic

    monkeypatch.setattr(anthropic, "Anthropic", lambda **kw: SimpleNamespace(messages=FakeMessages(payload, calls)))


def test_hybrid_flow_with_cap_and_merge(hard_file, monkeypatch):
    from core import secrets_store

    monkeypatch.setattr(secrets_store, "get_api_key", lambda: "sk-ant-test-key-000000000000000000")
    payload = {"records": [{"record_type": "customer", "values": {
        "name": "Ravi Sandhu", "phone": "778 555 0101", "email": None, "site_address": "88 Cedar Ave",
        "contact_person": None, "role": None}}]}
    calls = []
    _fake_anthropic(monkeypatch, payload, calls)

    run = ExtractionRun.objects.create(folder=hard_file, mode="hybrid", cost_cap=Decimal("5"), cloud_model="claude-haiku-5-5")
    pipeline.process_run(run)
    run.refresh_from_db()
    assert run.status == "awaiting" and run.cloud_pages_planned >= 1 and run.estimated_cost > 0
    assert calls == []  # nothing sent before approval

    run.status = "cloud"
    run.save()
    pipeline.run_cloud(run)
    run.refresh_from_db()
    assert run.status == "done"
    assert len(calls) == run.cloud_pages_done >= 1
    assert calls[0]["model"] == "claude-haiku-5-5"
    assert calls[0]["output_config"]["format"]["type"] == "json_schema"
    assert run.actual_cost > 0
    sf = SourceFile.objects.get()
    assert sf.customer_name == "Ravi Sandhu"
    phone = Field.objects.get(record__record_type="customer", key="phone")
    assert phone.value == "(778) 555-0101" and phone.extractor == "cloud"


def test_spending_cap_stops_before_sending(hard_file, monkeypatch):
    from core import secrets_store

    monkeypatch.setattr(secrets_store, "get_api_key", lambda: "sk-ant-test-key-000000000000000000")
    calls = []
    _fake_anthropic(monkeypatch, {"records": []}, calls)
    run = ExtractionRun.objects.create(folder=hard_file, mode="hybrid", cost_cap=Decimal("0"), cloud_model="claude-haiku-5-5")
    pipeline.process_run(run)
    run.refresh_from_db()
    run.status = "cloud"
    run.save()
    pipeline.run_cloud(run)
    run.refresh_from_db()
    assert calls == [] and "spending cap" in run.message


def test_schema_is_strict():
    from core.template_schema import parse

    spec = parse(open("core/sample_templates/field_service.yaml").read())
    schema = cloud.build_schema(spec)
    item = schema["properties"]["records"]["items"]
    assert item["additionalProperties"] is False
    assert set(item["properties"]["values"]["required"]) == set(item["properties"]["values"]["properties"])
    # The API rejects (400) a schema with more than 16 union-typed fields.
    assert "anyOf" not in json.dumps(schema) and '"null"' not in json.dumps(schema)


def test_rejected_request_shows_the_reason(monkeypatch):
    import anthropic
    import httpx2 as httpx

    body = {"type": "error", "error": {"type": "invalid_request_error", "message": "Your credit balance is too low"}}

    class Rejecting:
        def create(self, **kw):
            req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
            raise anthropic.BadRequestError("400", response=httpx.Response(400, request=req), body=body)

    monkeypatch.setattr(anthropic, "Anthropic", lambda **kw: SimpleNamespace(messages=Rejecting()))
    from core.template_schema import parse

    spec = parse(open("core/sample_templates/field_service.yaml").read())
    with pytest.raises(cloud.CloudError, match="credit balance is too low"):
        cloud.extract_page(spec, Image.new("L", (100, 100), 255), 0, "sk-ant-x", "claude-haiku-5-5", Decimal(1), Decimal(1))


def test_review_correction_and_validation(client, tmp_path):
    ensure_samples()
    make_client_tiff(tmp_path / "Image.tif")
    folder = SourceFolder.objects.create(path=str(tmp_path))
    pipeline.process_run(ExtractionRun.objects.create(folder=folder, mode="rules"))
    user = get_user_model().objects.create_user("caller", password="correct-Horse-battery-77")
    client.force_login(user)
    sf = SourceFile.objects.get()
    assert client.get(f"/files/{sf.pk}/").status_code == 200
    page = Page.objects.filter(source_file=sf).first()
    assert client.get(f"/pages/{page.pk}/image/").status_code == 200

    phone = Field.objects.get(record__record_type="customer", key="phone")
    r = client.post(f"/fields/{phone.pk}/", {"action": "save", "value": "not a phone"}, HTTP_HX_REQUEST="true")
    assert b"does not look like a phone" in r.content
    phone.refresh_from_db()
    assert phone.value == "(604) 555-0142"

    r = client.post(f"/fields/{phone.pk}/", {"action": "save", "value": "604 555 9999"}, HTTP_HX_REQUEST="true")
    phone.refresh_from_db()
    assert phone.value == "(604) 555-9999" and phone.status == "corrected" and phone.reviewed_by == user

    email = Field.objects.get(record__record_type="customer", key="email")
    client.post(f"/fields/{email.pk}/", {"action": "unreadable"})
    email.refresh_from_db()
    assert email.status == "unreadable" and email.effective_value == ""

    r = client.post(f"/files/{sf.pk}/flags/", {"do_not_call": "on"})
    sf.refresh_from_db()
    assert sf.do_not_call


def test_marks_show_where_values_came_from_and_drawing_fills_a_field(client, tmp_path):
    ensure_samples()
    make_client_tiff(tmp_path / "Image.tif")
    folder = SourceFolder.objects.create(path=str(tmp_path))
    pipeline.process_run(ExtractionRun.objects.create(folder=folder, mode="rules"))
    client.force_login(get_user_model().objects.create_user("caller", password="correct-Horse-battery-77"))
    sf = SourceFile.objects.get()
    page = sf.pages.get(index=0)
    phone = Field.objects.get(record__record_type="customer", key="phone")

    r = client.get(f"/files/{sf.pk}/?page=1&field={phone.pk}")
    assert r.content.count(b'class="sl-mark ') >= 3 and b"sl-mark-selected" in r.content

    def line_box(word):
        return next(ln["box"] for ln in page.lines if word in ln["text"])

    name = Field.objects.get(record__record_type="customer", key="name")
    x, y, w, h = line_box("Jane Smith")
    r = client.post(f"/pages/{page.pk}/mark/", {"x": x, "y": y, "w": w, "h": h, "target": f"r{name.record_id}:name"})
    assert r.status_code == 302
    name.refresh_from_db()
    assert "Jane Smith" in name.value and name.status == "corrected" and name.extractor == "manual" and name.box == [x, y, w, h]

    # Text that is not a phone number goes in, but stays flagged for a check.
    x, y, w, h = line_box("Maple Grove")
    client.post(f"/pages/{page.pk}/mark/", {"x": x, "y": y, "w": w, "h": h, "target": f"r{phone.record_id}:phone"})
    phone.refresh_from_db()
    assert phone.status == "proposed" and phone.confidence < 0.5

    assert client.post(f"/pages/{page.pk}/mark/", {"x": x, "y": y, "w": w, "h": h, "target": "r999:name"}).status_code == 400
    assert client.post(f"/pages/{page.pk}/mark/", {"x": "a", "y": y, "w": w, "h": h, "target": f"r{name.record_id}:name"}).status_code == 400


def _cloud_rec(rtype, page_index, **values):
    from core.extract.base import FieldDraft, RecordDraft

    return RecordDraft(rtype, page_index, {
        k: FieldDraft(value=v, confidence=cloud.CLOUD_CONFIDENCE, page_index=page_index, extractor="cloud")
        for k, v in values.items()})


def test_cloud_merge_keeps_every_record_and_flags_disagreements(tmp_path):
    from core.extract.base import FieldDraft, RecordDraft

    ensure_samples()
    _tpl, spec = pipeline.active_template()
    folder = SourceFolder.objects.create(path=str(tmp_path))
    sf = SourceFile.objects.create(folder=folder, rel_path="a.tif", sha256="x" * 64, size=1, mtime=0)
    pg = Page.objects.create(source_file=sf, index=0, image_name="a.jpg")
    pipeline.save_drafts(sf, [
        RecordDraft("customer", 0, {"phone": FieldDraft("(772) 555-0101", 0.96, 0), "name": FieldDraft("Ravi Sandhu", 0.9, 0)}),
        RecordDraft("backflow_test", 0, {"serial": FieldDraft("RP4410", 0.9, 0), "size": FieldDraft("3/4", 0.9, 0)}),
    ], {0: pg})
    pipeline.merge_drafts(sf, pg, [
        _cloud_rec("customer", 0, phone="778 555 0101", name="Ravi Sandhu"),
        _cloud_rec("backflow_test", 0, serial="RP4410", result="PASS"),
        _cloud_rec("backflow_test", 0, serial="DC9087", result="FAIL"),
        _cloud_rec("service_event", 0, invoice_number="W/O 5521"),
    ], spec)

    phone = Field.objects.get(record__record_type="customer", key="phone")
    assert phone.value == "(778) 555-0101" and phone.confidence < 0.75 and "(772) 555-0101" in phone.evidence
    name = Field.objects.get(record__record_type="customer", key="name")
    assert name.confidence > 0.95  # rules and cloud agree
    tests = sorted(
        ({f.key: f.value for f in r.fields.all()} for r in sf.records.filter(record_type="backflow_test")),
        key=lambda t: t["serial"])
    assert tests == [{"serial": "DC9087", "result": "fail"},
                     {"serial": "RP4410", "result": "pass", "size": "3/4"}]  # both kept; the rules' size carried over
    assert Field.objects.get(key="invoice_number").value == "5521"


def test_prompt_says_how_to_write_values_and_names_the_business():
    from core.template_schema import parse

    spec = parse(open("core/sample_templates/field_service.yaml").read())
    text = cloud.build_instructions(spec, 2, "PHD Plumbing\n604-555-9999")
    assert "page 2" in text and "PHD Plumbing; 604-555-9999" in text
    assert "exactly one of: pass, fail" in text
    assert 'without words such as "Invoice #"' in text
    assert "not a supplier" in text and "crossed out" in text


def test_cloud_phone_that_is_a_permit_or_supplier_footer_is_dropped(tmp_path):
    ensure_samples()
    _tpl, spec = pipeline.active_template()
    folder = SourceFolder.objects.create(path=str(tmp_path))
    for n, (phone, lines) in enumerate([
        ("(391) 456-2019", ["Installation Permit Number: GA-391456-2019"]),
        ("(604) 555-0142", ["Ph: (604)555-0142 GST/HST: R123456789"]),
    ]):
        sf = SourceFile.objects.create(folder=folder, rel_path=f"{n}.tif", sha256=str(n) * 64, size=1, mtime=0)
        pg = Page.objects.create(source_file=sf, index=0, image_name=f"{n}.jpg",
                                 lines=[{"text": t, "box": [0, 0, 1, 1], "conf": 90} for t in lines])
        pipeline.merge_drafts(sf, pg, [_cloud_rec("customer", 0, name="Dana Whitlock", phone=phone)], spec)
        keys = set(Field.objects.filter(record__source_file=sf).values_list("key", flat=True))
        assert "name" in keys and "phone" not in keys
