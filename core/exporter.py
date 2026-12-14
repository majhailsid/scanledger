"""Excel call-list export."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from . import opportunities as opp
from .extract.normalize import _compact, to_date
from .models import Field, Opportunity, SourceFile
from .pipeline import file_sites, in_subpath, simple_records
from .template_schema import TemplateSpec

CALL_OUTCOMES = [
    "No answer",
    "Left voicemail",
    "Call back later",
    "Interested - book visit",
    "Quote requested",
    "Not interested",
    "Wrong number",
    "Do not call",
]

DNC_WARNING = (
    "Before calling, check each number against your national Do Not Call list "
    "(e.g. Canada's National DNCL, the US Do Not Call Registry, the UK TPS). "
    "scanledger does not check these lists."
)

ILLEGAL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def put(ws, row: int, column: int, value):
    """Write a cell. Text from scans is always stored as text, never a formula."""
    if isinstance(value, str):
        value = ILLEGAL_CHARS.sub("", value)
    cell = ws.cell(row=row, column=column, value=value)
    if isinstance(value, str) and cell.data_type == "f":
        cell.data_type = "s"  # e.g. OCR text "=SUM(..." stays inert text
    return cell


@dataclass
class ExportOptions:
    include_do_not_call: bool = False
    only_with_opportunities: bool = False
    folder_id: int | None = None
    subpath: str = ""


def _customer_values(sf: SourceFile, spec: TemplateSpec) -> dict[str, list[str]]:
    values: dict[str, list[str]] = {}
    if not spec.customer_record:
        return values
    for f in Field.objects.filter(record__source_file=sf, record__record_type=spec.customer_record).order_by("id"):
        v = f.effective_value
        if v and v not in values.setdefault(f.key, []):
            values[f.key].append(v)
    return values


def resolve(expr: str, ctx: dict) -> str:
    spec: TemplateSpec = ctx["spec"]
    site: str = ctx["site"]
    records: list[opp.SimpleRecord] = ctx["records"]
    opps: list[Opportunity] = ctx["opps"]

    def site_recs(rt: str):
        recs = [r for r in records if r.record_type == rt]
        if site and any(r.values.get("site") for r in recs):
            return [r for r in recs if not r.values.get("site") or r.values.get("site") == site]
        return recs

    if expr == "site":
        return site
    if expr.startswith("last_work."):
        rec = opp.last_work(spec, records, site or None) or opp.last_work(spec, records)
        if not rec:
            return ""
        part = expr.split(".", 1)[1]
        key = spec.last_work.get(f"{part}_field", part)
        return rec.values.get(key, "")
    if expr.startswith("list:"):
        rt, _, key = expr[5:].partition(".")
        vals = {}
        for r in site_recs(rt):
            v = r.values.get(key, "")
            vals.setdefault(re.sub(r"[\W_]", "", v).casefold(), v)  # "GA-123456-2020" = "GA123456-2020"
        return ", ".join(v for k, v in vals.items() if k)
    if expr.startswith("count:"):
        return str(len(site_recs(expr[6:]))) if site_recs(expr[6:]) else ""
    if expr.startswith("latest:"):
        rt, _, key = expr[7:].partition(".")
        dates = [to_date(r.values.get(key, "")) for r in site_recs(rt)]
        dates = [d for d in dates if d]
        return max(dates).isoformat() if dates else ""
    if expr.startswith("opportunity:"):
        rule = expr.split(":", 1)[1]
        hits = [o for o in opps if o.rule_id == rule and (not site or not o.site or o.site == site)]
        return "Yes - " + " | ".join(o.reason for o in hits) if hits else ""
    if expr.startswith("opportunities:"):
        excluded = {x.strip()[1:] for x in expr.split(":", 1)[1].split(",") if x.strip().startswith("-")}
        hits = [
            o for o in opps if o.rule_id not in excluded and (not site or not o.site or o.site == site)
        ]
        return " | ".join(o.reason for o in hits)
    rt, _, key = expr.partition(".")
    if rt == spec.customer_record:
        return "; ".join(ctx["customer"].get(key, []))
    vals = [r.values.get(key, "") for r in site_recs(rt) if r.values.get(key)]
    return ", ".join(dict.fromkeys(vals))


def build_rows(spec: TemplateSpec, options: ExportOptions):
    # Changed files keep their reviewed values until someone re-reads them.
    files = SourceFile.objects.filter(
        status__in=[SourceFile.Status.EXTRACTED, SourceFile.Status.CHANGED], duplicate_of=None
    )
    if options.folder_id:
        files = files.filter(folder_id=options.folder_id)
    # Do not call belongs to the customer, who may have several files (named and unnamed scans).
    dnc_names = {_compact(n) for n in SourceFile.objects.filter(do_not_call=True).values_list("customer_name", flat=True)} - {""}

    rows, opp_rows = [], []
    for sf in files.select_related("folder").order_by("customer_name", "rel_path"):
        if options.subpath and not in_subpath(sf.rel_path, options.subpath):
            continue
        do_not_call = sf.do_not_call or _compact(sf.customer_name) in dnc_names
        if do_not_call and not options.include_do_not_call:
            continue
        records = simple_records(sf)
        opps = list(sf.opportunities.select_related("page"))
        if options.only_with_opportunities and not opps:
            continue
        customer = _customer_values(sf, spec)
        sites = file_sites(sf, spec) or [""]
        evidence_pages = sorted({f.page.number for f in Field.objects.filter(record__source_file=sf).select_related("page") if f.page})
        for site in sites:
            ctx = {"spec": spec, "site": site, "records": records, "opps": opps, "customer": customer}
            values = [resolve(col["value"], ctx) for col in spec.export_columns]
            rows.append(
                {
                    "values": values,
                    "evidence": f"{sf.rel_path} (pages {', '.join(map(str, evidence_pages[:12]))})"
                    if evidence_pages
                    else sf.rel_path,
                    "needs_check": f"Yes ({sf.needs_check_count})" if sf.needs_check_count else "",
                    "do_not_call": "Yes" if do_not_call else "",
                    "suggested_name": sf.suggested_name,
                    "phone": customer.get("phone", [""])[0] if customer.get("phone") else "",
                    "email": customer.get("email", [""])[0] if customer.get("email") else "",
                }
            )
        name = sf.customer_name
        phone = "; ".join(customer.get("phone", []))
        for o in opps:
            opp_rows.append(
                [name, phone, o.site, o.label, o.reason, o.due_date, sf.rel_path, o.page.number if o.page else ""]
            )
    return rows, opp_rows


def _style_header(ws, row: int, ncols: int) -> None:
    fill = PatternFill("solid", fgColor="1F4E8C")
    for c in range(1, ncols + 1):
        cell = ws.cell(row=row, column=c)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = fill
        cell.alignment = Alignment(vertical="center", wrap_text=True)


def build_workbook(spec: TemplateSpec, options: ExportOptions) -> tuple[bytes, int]:
    rows, opp_rows = build_rows(spec, options)
    wb = Workbook()
    ws = wb.active
    ws.title = "Call list"

    template_headers = [c["header"] for c in spec.export_columns]
    fixed = ["Evidence (file, pages)", "Needs check", "Do not call", "Suggested file name"]
    caller = ["Call date", "Call outcome", "Follow-up date", "Notes"]
    headers = template_headers + fixed + caller

    ws.cell(row=1, column=1, value=DNC_WARNING).font = Font(bold=True, color="9C5700")
    ws.cell(row=1, column=1).fill = PatternFill("solid", fgColor="FFEB9C")
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=len(headers))
    ws.row_dimensions[1].height = 30
    ws.cell(row=1, column=1).alignment = Alignment(wrap_text=True, vertical="center")

    for i, h in enumerate(headers, start=1):
        ws.cell(row=2, column=i, value=h)
    _style_header(ws, 2, len(headers))

    phone_col = next((i for i, c in enumerate(spec.export_columns, 1) if c["value"].endswith(".phone")), None)
    email_col = next((i for i, c in enumerate(spec.export_columns, 1) if c["value"].endswith(".email")), None)
    needs_col = len(template_headers) + 2
    amber = PatternFill("solid", fgColor="FFF2CC")

    for r, row in enumerate(rows, start=3):
        values = row["values"] + [row["evidence"], row["needs_check"], row["do_not_call"], row["suggested_name"]]
        for c, v in enumerate(values, start=1):
            put(ws, r, c, v)
        if phone_col and row["phone"]:
            digits = re.sub(r"[^\d+]", "", row["phone"])
            if 7 <= len(digits) <= 16:
                ws.cell(row=r, column=phone_col).hyperlink = f"tel:{digits}"
                ws.cell(row=r, column=phone_col).style = "Hyperlink"
        if email_col and row["email"] and re.fullmatch(r"[^@\s]+@[^@\s]+\.[A-Za-z]{2,}", row["email"]):
            ws.cell(row=r, column=email_col).hyperlink = f"mailto:{row['email']}"
            ws.cell(row=r, column=email_col).style = "Hyperlink"
        if row["needs_check"]:
            ws.cell(row=r, column=needs_col).fill = amber

    last_row = max(3, len(rows) + 2)
    outcome_col = len(headers) - 2
    dv = DataValidation(type="list", formula1='"' + ",".join(CALL_OUTCOMES) + '"', allow_blank=True)
    dv.error = "Choose an outcome from the list"
    ws.add_data_validation(dv)
    dv.add(f"{get_column_letter(outcome_col)}3:{get_column_letter(outcome_col)}{last_row + 500}")
    date_dv = DataValidation(type="date", allow_blank=True)
    ws.add_data_validation(date_dv)
    for col in (len(headers) - 3, len(headers) - 1):
        letter = get_column_letter(col)
        date_dv.add(f"{letter}3:{letter}{last_row + 500}")

    ws.freeze_panes = "B3"
    ws.auto_filter.ref = f"A2:{get_column_letter(len(headers))}{last_row}"
    widths = {h: 18 for h in headers}
    for h in headers:
        if any(k in h.lower() for k in ("summary", "opportunit", "due?", "evidence", "notes")):
            widths[h] = 45
    for i, h in enumerate(headers, start=1):
        ws.column_dimensions[get_column_letter(i)].width = widths[h]

    ws2 = wb.create_sheet("Opportunities")
    oh = ["Customer", "Phone", "Site", "Opportunity", "Reason", "Due / lapsed since", "Source file", "Page"]
    for i, h in enumerate(oh, start=1):
        ws2.cell(row=1, column=i, value=h)
    _style_header(ws2, 1, len(oh))
    for r, row in enumerate(opp_rows, start=2):
        for c, v in enumerate(row, start=1):
            cell = put(ws2, r, c, v)
            if isinstance(v, date):
                cell.number_format = "yyyy-mm-dd"
    ws2.freeze_panes = "A2"
    ws2.auto_filter.ref = f"A1:H{max(2, len(opp_rows) + 1)}"
    for i, w in enumerate([28, 16, 30, 28, 70, 16, 40, 8], start=1):
        ws2.column_dimensions[get_column_letter(i)].width = w

    ws3 = wb.create_sheet("Read me")
    notes = [
        "scanledger call list",
        f"Created {date.today().isoformat()} with template: {spec.name}",
        "",
        DNC_WARNING,
        "",
        "Needs check = some values were read with low confidence or not yet reviewed. Check the scan before relying on them.",
        "Evidence = the scanned file and pages the values came from.",
        "Customers marked Do not call in scanledger are left out unless the export option said otherwise.",
    ]
    for i, line in enumerate(notes, start=1):
        ws3.cell(row=i, column=1, value=line)
    ws3.column_dimensions["A"].width = 120

    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue(), len(rows)
