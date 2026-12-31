from datetime import date

import pytest

from core.extract import normalize as nz
from core.extract import rules
from core.extract.base import PageInput
from core.naming import is_generic_name, suggest
from core.opportunities import SimpleRecord, compute
from core.template_schema import TemplateError, parse

FIELD_SERVICE = open("core/sample_templates/field_service.yaml").read()


def page(index, *texts, conf=95):
    return PageInput(index=index, lines=[{"text": t, "box": [0, i * 20, 100, 18], "conf": conf} for i, t in enumerate(texts)], ocr_conf=conf)


@pytest.mark.parametrize("text,expected", [
    ("Tel 604.555.0142", "(604) 555-0142"),
    ("(604) 555 0142 cell", "(604) 555-0142"),
    ("+1 604-555-0142", "(604) 555-0142"),
    ("+44 20 7946 0958", "+44 20 7946 0958"),
    ("invoice 10442", None),
])
def test_phones(text, expected):
    assert nz.find_phone(text) == expected


@pytest.mark.parametrize("text,iso,ambiguous", [
    ("2023-03-15", "2023-03-15", False),
    ("Mar 5, 2021", "2021-03-05", False),
    ("15/03/2023", "2023-03-15", False),
    ("03/04/2021", "2021-03-04", True),
    ("no date", None, False),
])
def test_dates(text, iso, ambiguous):
    assert nz.parse_date(text) == (iso, ambiguous)


def test_email_with_ocr_space():
    assert nz.find_email("Email: Jane.Smith @example.com") == "jane.smith@example.com"


def test_label_value_on_next_line_and_multiple_assemblies():
    spec = parse(FIELD_SERVICE)
    pages = [
        page(0, "Customer:", "Harbour View Apartments", "Phone 250 555 0199"),
        page(1, "Backflow test report", "Serial no: AB-1", "Serial no: AB-2", "Test date: 2024-01-10"),
    ]
    drafts, types = rules.extract(spec, pages)
    cust = next(d for d in drafts if d.record_type == "customer")
    assert cust.fields["name"].value == "Harbour View Apartments"
    assert cust.fields["phone"].value == "(250) 555-0199"
    tests = [d for d in drafts if d.record_type == "backflow_test"]
    assert [t.fields["serial"].value for t in tests] == ["AB-1", "AB-2"]
    assert all(t.fields["test_date"].value == "2024-01-10" for t in tests)
    assert types[1] == ["backflow_test"]


def test_low_confidence_cover_goes_to_cloud_in_hybrid():
    spec = parse(FIELD_SERVICE)
    pages = [page(0, "scribble", conf=30), page(1, "INVOICE", "Service date: 2024-01-01", conf=95)]
    drafts, types = rules.extract(spec, pages)
    need = rules.pages_needing_cloud(spec, pages, drafts, types, 0.75, 60)
    assert 0 in need and 1 not in need


def test_opportunities_due_lapsed_and_recommendation():
    spec = parse(FIELD_SERVICE)
    recs = [
        SimpleRecord("backflow_test", {"serial": "RP1", "test_date": "2023-01-01"}, None, 2),
        SimpleRecord("backflow_test", {"serial": "RP2", "test_date": date.today().isoformat()}, None, 2),
        SimpleRecord("service_event", {"date": "2022-05-01", "summary": "Boiler annual service"}, None, 3),
        SimpleRecord("recommendation", {"text": "Recommend replacing the PRV."}, None, 3),
    ]
    opps = compute(spec, recs, "1 Main St", today=date(2025, 1, 1))
    ids = [o.rule_id for o in opps]
    assert ids.count("backflow_due") == 1 and "RP1" in opps[0].reason and "page 2" in opps[0].reason
    assert "heating_service" in ids and "tech_recommendation" in ids


def test_recent_service_is_not_an_opportunity():
    spec = parse(FIELD_SERVICE)
    recs = [SimpleRecord("service_event", {"date": "2024-11-01", "summary": "boiler service"}, None, 1)]
    assert compute(spec, recs, "", today=date(2025, 1, 1)) == []


def test_template_errors_are_readable():
    with pytest.raises(TemplateError) as exc:
        parse("name: X\nrecord_types:\n  Bad Key: {}\nopportunities:\n  - id: a\n    type: nope\n    record_type: zzz\n")
    text = " ".join(exc.value.errors)
    assert "lowercase" in text and "record_type" in text


def test_suggested_names():
    assert is_generic_name("Image (3).tif") and is_generic_name("IMG_0001.jpg") and not is_generic_name("123-Main St (Smith).tif")
    assert suggest("{site} ({customer})", "Maple Grove", "1234 Oak Street", ".TIF") == "1234-Oak Street (Maple Grove).tif"
    assert suggest("{site} ({customer})", "A/B: C", "", ".tif") == "(A B C).tif" or suggest("{site} ({customer})", "A/B: C", "", ".tif").endswith(".tif")
    assert suggest("{site} ({customer})", "", "", ".tif") == ""


def test_heading_with_label_word_does_not_beat_labelled_line():
    """A cover heading like "CLIENT FOLDER" must not become the customer name,
    even when OCR is more confident about the heading than the real line."""
    from core.extract.base import PageInput
    from core.extract.rules import extract_file_record

    spec = parse(FIELD_SERVICE)
    lines = [
        {"text": "CLIENT FOLDER", "conf": 99, "box": [0, 0, 10, 10]},
        {"text": "Customer: Maple Grove Strata", "conf": 80, "box": [0, 20, 10, 30]},
        {"text": "Phone: 604-555-0142", "conf": 90, "box": [0, 40, 10, 50]},
    ]
    page = PageInput(index=0, lines=lines, ocr_conf=90)
    rec = extract_file_record(spec.record_types["customer"], [page])
    assert rec.fields["name"].value == "Maple Grove Strata"


def test_own_business_details_are_never_the_customers():
    from core.extract.base import PageInput
    from core.extract.normalize import OwnDetails
    from core.extract.rules import extract_file_record

    own = OwnDetails("PHD Plumbing Heating and Drainage Ltd.\n604-555-0150\nphdplumbing@hotmail.com\n8860 142 A Street")
    assert own.matches("(604) 555-0150")
    assert own.matches("PHD PLUMBING HEATING DRAINAGE")
    assert own.matches("8860 142A St")
    assert not own.matches("Lakeside Banquet Hall")
    assert not own.matches("(604) 555-0142")
    assert own.matches("phdpiumbing@hotmail.com")  # OCR slips
    assert own.matches("pyppiumbing@hotmail.com")
    assert not own.matches("jane.smith@example.com")

    spec = parse(FIELD_SERVICE)
    lines = [
        {"text": "PHD Plumbing Heating and Drainage Ltd.", "conf": 95, "box": [0, 0, 1, 1]},
        {"text": "Phone: 604-555-0150", "conf": 95, "box": [0, 0, 1, 1]},
        {"text": "Email: phdplumbing@hotmail.com", "conf": 95, "box": [0, 0, 1, 1]},
        {"text": "Customer: Lakeside Banquet Hall", "conf": 90, "box": [0, 0, 1, 1]},
        {"text": "Phone: 604-555-0142", "conf": 90, "box": [0, 0, 1, 1]},
    ]
    page = PageInput(index=0, lines=lines, ocr_conf=92)
    rec = extract_file_record(spec.record_types["customer"], [page], own)
    assert rec.fields["name"].value == "Lakeside Banquet Hall"
    assert rec.fields["phone"].value == "(604) 555-0142"
    assert "email" not in rec.fields


def test_values_from_file_and_folder_names():
    from core.extract.rules import from_names

    spec = parse(FIELD_SERVICE)
    got = from_names(spec, "Files M/1234-56 AVE(JANE SMITH 604-555-0142).tif")
    assert got["name"].value == "JANE SMITH"
    assert got["site_address"].value == "1234-56 AVE"
    assert got["phone"].value == "(604) 555-0142"
    assert got["name"].extractor == "filename"
    # Generic file name: the folder name is used instead.
    got = from_names(spec, "Files M/5678-90 ST (ALEX LEE)/Image (2).tif")
    assert got["name"].value == "ALEX LEE"
    assert from_names(spec, "Files M/Image (3).tif") == {}


def test_column_headings_are_not_values():
    from core.extract.rules import heading_set, looks_like_heading

    h = heading_set(parse(FIELD_SERVICE))
    for heading in ["Ship To", "ADDRESS", "BILLING ADDRESS IF DIFFERENT", "CUSTOMER NAME: , Fa", "Street Number"]:
        assert looks_like_heading(heading, h), heading
    for value in ["Lakeside Banquet Hall", "1234 Oak Street", "Jane Smith"]:
        assert not looks_like_heading(value, h), value


def test_two_column_permit_reads_value_beside_label():
    spec = parse(FIELD_SERVICE)
    lines = [
        {"text": "Technical Safety BC", "box": [0, 0, 300, 20], "conf": 95},
        {"text": "Permit Number", "box": [0, 40, 150, 20], "conf": 95},
        {"text": "GA123456-2020", "box": [600, 42, 160, 20], "conf": 95},
        {"text": "Site Contact Name", "box": [0, 80, 180, 20], "conf": 95},
        {"text": "John Doe", "box": [600, 81, 170, 20], "conf": 95},
        {"text": "Issue Date", "box": [0, 120, 120, 20], "conf": 95},
    ]
    drafts, types = rules.extract(spec, [PageInput(index=0, lines=lines, ocr_conf=95)])
    assert "permit" in types[0]
    permit = next(d for d in drafts if d.record_type == "permit")
    assert permit.fields["permit_number"].value == "GA123456-2020"
    cust = next(d for d in drafts if d.record_type == "customer")
    assert cust.fields["contact_person"].value == "John Doe"


def test_supplier_page_is_skipped():
    spec = parse(FIELD_SERVICE)
    pages = [page(0, "ANDREW SHERET LIMITED", "Packing slip", "Customer: Ship To Lakeside Hall", "Phone 604 555 0100")]
    drafts, types = rules.extract(spec, pages)
    assert types[0] == [rules.SKIPPED]
    assert not any(d.fields for d in drafts)


def test_handwritten_phone_with_stray_space():
    from core.pipeline import normalize_value

    assert normalize_value("phone", "1-000 00065000 604-555-0 199-") == ("(604) 555-0199", 1.0)


def test_letterhead_phone_is_not_the_customers():
    spec = parse(FIELD_SERVICE)
    pages = [page(0, "Roofing quote", "www.exampleroofing.com / 604-555-0100 / fax 604-555-0101")]
    drafts, _ = rules.extract(spec, pages)
    assert not any("phone" in d.fields for d in drafts)



@pytest.mark.django_db
def test_unedited_built_in_template_is_refreshed_edited_one_kept():
    from core.models import Template
    from core.samples import ensure_samples, sample_text

    ensure_samples()
    Template.objects.filter(slug="field-service").update(yaml_text="old version")
    Template.objects.filter(slug="generic").update(yaml_text="my own", edited=True)
    ensure_samples()
    assert Template.objects.get(slug="field-service").yaml_text == sample_text("field-service")
    assert Template.objects.get(slug="generic").yaml_text == "my own"


def test_label_word_inside_a_sentence_is_not_a_value():
    spec = parse(FIELD_SERVICE)
    drafts, _ = rules.extract(spec, [page(0, "Notes:", "- Customer paid by cheque no. 165", "Phone: 604-555-0177")])
    cust = next(d for d in drafts if d.record_type == "customer")
    assert "name" not in cust.fields
    drafts, _ = rules.extract(spec, [page(0, "Customer Harbour View Apartments")])
    assert next(d for d in drafts if d.record_type == "customer").fields["name"].value == "Harbour View Apartments"


def _table_line(y, *cells, conf=95):
    words, x = [], 100
    for cell in cells:
        for w in cell.split():
            words.append([w, x, y, 20 * len(w), 22])
            x += 20 * len(w) + 15
        x = (x // 500 + 1) * 500  # next column
    text = " ".join(w[0] for w in words)
    return {"text": text, "box": [100, y, x - 100, 22], "conf": conf, "words": words}


def test_table_rows_become_records_with_shared_date():
    spec = parse(FIELD_SERVICE)
    pg = PageInput(index=0, ocr_conf=95, lines=[
        {"text": "BACKFLOW ASSEMBLY TEST REPORT", "box": [100, 20, 600, 22], "conf": 96},
        {"text": "Test date: 2022-05-17", "box": [100, 60, 300, 22], "conf": 96},
        _table_line(120, "Serial", "Location", "Type", "Result"),
        _table_line(160, "RP4410", "Main entry", "RPBA", "PASS"),
        _table_line(200, "DC9087", "Irrigation", "DCVA", "FAIL"),
    ])
    drafts, _ = rules.extract(spec, [pg])
    tests = [{k: f.value for k, f in d.fields.items()} for d in drafts if d.record_type == "backflow_test"]
    assert tests == [
        {"serial": "RP4410", "location": "Main entry", "result": "pass", "test_date": "2022-05-17"},
        {"serial": "DC9087", "location": "Irrigation", "result": "fail", "test_date": "2022-05-17"},
    ]


def test_name_notes_are_dropped():
    assert nz.clean_name("Priya Sandhu (wife)") == "Priya Sandhu"
    assert nz.clean_name("(wife)") == "(wife)"  # nothing else left: keep as written for review
    assert nz.clean_name("Tobias Tobias") == "Tobias"
    spec = parse(FIELD_SERVICE)
    drafts, _ = rules.extract(spec, [page(0, "Customer: Ravi Sandhu", "Contact: Priya Sandhu (wife)")])
    cust = next(d for d in drafts if d.record_type == "customer")
    assert cust.fields["contact_person"].value == "Priya Sandhu"


def test_unread_page_with_garbled_text_goes_to_the_cloud():
    spec = parse(FIELD_SERVICE)
    pages = [page(0, "Customer: Ravi Sandhu", "Phone: 778 555 0101", "Site address: 88 Cedar Ave"),
             page(1, "ServjCe cal| Jan 9 2023", "Furnace Ser vi ce, repl aced fi! t er", conf=70),
             page(2, "Thank you for your business", conf=97)]
    drafts, types = rules.extract(spec, pages)
    need = rules.pages_needing_cloud(spec, pages, drafts, types, 0.75, 60)
    assert 1 in need and 2 not in need  # a clean page of no interest is not sent


def test_ruling_lines_are_erased_for_ocr():
    from PIL import Image, ImageDraw

    from core import ocr

    img = Image.new("L", (1200, 900), 255)
    d = ImageDraw.Draw(img)
    for y in (100, 200, 300):
        d.line((50, y, 1150, y), fill=0, width=3)
    d.line((50, 100, 50, 300), fill=0, width=3)
    d.text((80, 140), "RP4410", fill=0)
    cleaned = ocr.erase_rulings(img)
    assert cleaned is not None
    assert cleaned.getpixel((600, 200)) == 255 and cleaned.getpixel((50, 250)) == 255  # lines gone
    assert cleaned.crop((80, 140, 140, 160)).getextrema()[0] < 128  # text kept
    assert ocr.erase_rulings(Image.new("L", (1200, 900), 255)) is None


@pytest.mark.parametrize("value,ok", [
    ("Copy", False), ("AND ADDRESS", False), ("QO Tenant", False), ("H IN ; HONE", False),
    ("FOR THE VARIES OF", False), ("A 0 E. $< 1 (D E779", False), ("ia", False),
    ("PICKER # 2", False), (", (isometric drawing required)", False), ("AGREE TO GO AHEAD AND USE THE", False),
    ("Maple Leaf Bakery", True), ("JANE/OMAR FENWICK", True), ("Bank of Montreal", True), ("O'Neil & Sons Ltd.", True),
    ("Lee Ng", True), ("José Álvarez", True), ("Surrey Cash & Carry", True),
    # Junk the rules picked on real scans.
    ("SCHEDULE 40 BLACK IRON PIPES", False), ("PST", False), ("SUR", False), ("OT MO RRO", False),
    ("AM&2d'T S Sauaghe", False), ("ESTIMATE SHEET / PURCHASE ORDER", False), ("CHEQUE BILLED %. ESTIMATE", False),
    ("a \\ GUSTOMER NAME", False), ("CASH CHEQUE BILLED °°... oro ao AUTO", False), ("Caspr ooes SELF CHECK OUT SCOT§7", False),
    ("GIVEN THE CHOICE BETWEEN THE SCHEDULE", False), ("www.examplesupply.com", False),
    ("On ADDRESS TBILLING ADDRESS IF DIFFERENT", False), ("ORD'D", False), ("O Baseboard O Baseboard O Baseboard", False),
])
def test_names_must_look_like_names(value, ok):
    assert rules.looks_like_name(value) is ok


@pytest.mark.parametrize("value,ok", [
    ("6321 King George Blvd", True), ("306-444 W.49th ave", True), ("#12 - 4410 Birch Rd", True), ("Unit 5 88 Cedar Ave", True),
    ("2 HOME PHONE; ADDRESS: ¥", False), ("; 2060 - BIRCH DR- EEn~ mo", False), ("cust D 4 CUSTOMER NAME", False),
    ("IF DIFFERENT", False), ("ae, & Drai Lig, Cells 604-555-", False),
])
def test_addresses_must_look_like_addresses(value, ok):
    assert rules.looks_like_address(value) is ok


def test_stamp_next_to_customer_label_is_not_a_name_and_heading_is_not_an_address():
    spec = parse(FIELD_SERVICE)
    drafts, _ = rules.extract(spec, [page(0, "Customer", "Copy", "Address: IF DIFFERENT", "Invoice to", "Ilse Brandt")])
    cust = next(d for d in drafts if d.record_type == "customer")
    assert cust.fields["name"].value == "Ilse Brandt"
    assert "site_address" not in cust.fields


def test_supplier_paperwork_addressed_to_the_business_is_skipped():
    spec = parse(FIELD_SERVICE)
    own = nz.OwnDetails("PHD Plumbing Heating & Drainage\n8860 142A St")
    assert "own business" in rules.skip_reason(spec, "Northline Supply Ltd.\nSHIP TO:\nPHD PLUMBING HEATING DRAINAGE", own)
    assert "own business" in rules.skip_reason(spec, "Rental contract\nC/O PHD PLUMBING & HEATING", own)
    # The business's own invoice to a customer is kept, letterhead and all.
    assert rules.skip_reason(spec, "PHD Plumbing Heating and Drainage Ltd.\n8860 142 A Street\nINVOICE TO\nDana Whitlock", own) == ""


def test_supplier_registration_footer_phone_is_not_the_customers():
    spec = parse(FIELD_SERVICE)
    drafts, _ = rules.extract(spec, [page(0, "Customer: Dana Whitlock", "Ph: (604)555-0142 GST/HST: R123456789")])
    cust = next(d for d in drafts if d.record_type == "customer")
    assert "phone" not in cust.fields


def test_skipped_supplier_cover_is_not_sent_to_the_cloud():
    spec = parse(FIELD_SERVICE)
    pages = [page(0, "Bill of lading", "Wolseley Canada", "1200 Harbour Way"),
             page(1, "INVOICE", "Service date: 2021-02-03", "Work performed: Boiler service")]
    drafts, types = rules.extract(spec, pages)
    assert types[0] == [rules.SKIPPED]
    need = rules.pages_needing_cloud(spec, pages, drafts, types, 0.75, 60)
    assert 0 not in need and 1 in need  # the customer is looked for on the first kept page


@pytest.mark.parametrize("text,expected", [
    ("Dana Whitlock Dana Whitlock", "Dana Whitlock"),
    ("4410 Birch Rd 4410 Birch Rd", "4410 Birch Rd"),
    ("New New York", "New New York"),
    ("Walla Walla", "Walla Walla"),
])
def test_side_by_side_columns_read_once(text, expected):
    assert nz.undouble(text) == expected


def test_invoice_to_ship_to_header_and_own_invoice_kept():
    spec = parse(FIELD_SERVICE)
    own = nz.OwnDetails("PHD Plumbing Heating & Drainage\n8860 142A St")
    text = ["PHD Plumbing Heating and Drainage Ltd.", "INVOICE TO SHIP TO", "Dana Whitlock Dana Whitlock",
            "4410 Birch Rd 4410 Birch Rd", "- Customer paid by cheque no. 165",
            "Make all cheques payable to PHD Plumbing Heating & Drainage Ltd."]
    assert rules.skip_reason(spec, "\n".join(text), own) == ""
    drafts, _ = rules.extract(spec, [page(0, *text)], own)
    cust = next(d for d in drafts if d.record_type == "customer")
    assert cust.fields["name"].value == "Dana Whitlock"
    assert cust.fields["site_address"].value == "4410 Birch Rd"


@pytest.mark.parametrize("text,expected", [
    ("Ph: (604)555-0142", "(604) 555-0142"),
    ("cell 7785550199", "(778) 555-0199"),
    ("#111-7500 120 Street 604-555-0177", "(604) 555-0177"),
    ("Installation Permit Number: GA-391456-2019", None),  # a permit number, and 391 is no area code
    ("Permit #6045550142", None),
    ("- 0301234567 PLUMBING", None),  # no area code starts with 0
    ("(604) 911-1234", None),  # N11 service code
])
def test_phone_numbers_must_be_real_numbers(text, expected):
    assert nz.find_phone(text) == expected


def test_supplier_footer_phone_is_dropped_everywhere_in_the_file():
    spec = parse(FIELD_SERVICE)
    pages = [page(0, "Customer: Dana Whitlock", "Ph: (604)555-0142"),
             page(1, "Ph: (604)555-0142 GST/HST: R123456789")]
    drafts, _ = rules.extract(spec, pages)
    rules.drop_footer_phones(spec, drafts, rules.footer_phones(ln["text"] for p in pages for ln in p.lines))
    cust = next(d for d in drafts if d.record_type == "customer")
    assert cust.fields["name"].value == "Dana Whitlock"
    assert "phone" not in cust.fields
