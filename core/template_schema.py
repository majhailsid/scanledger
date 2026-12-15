"""Load and validate extraction templates written in YAML.

A template tells scanledger what kinds of records to look for, which fields
each has, how to recognise them, which opportunities to suggest and which
columns go in the call-list export. See docs/templates.md.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

import yaml

FIELD_TYPES = {"text", "name", "phone", "email", "date", "address", "number", "choice"}
RULE_TYPES = {"due_date", "lapsed_service", "recommendation"}
MAX_TEMPLATE_BYTES = 200_000


class TemplateError(ValueError):
    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


@dataclass
class FieldSpec:
    key: str
    label: str
    type: str = "text"
    labels: list[str] = field(default_factory=list)
    pattern: str | None = None
    required: bool = False
    multiple: bool = False
    choices: list[str] = field(default_factory=list)


@dataclass
class RecordTypeSpec:
    key: str
    label: str
    scope: str = "page"  # "file" = at most one per client file
    detect: list[str] = field(default_factory=list)
    mode: str = "fields"  # or "sentences"
    keywords: list[str] = field(default_factory=list)
    anchor: str | None = None
    fields: dict[str, FieldSpec] = field(default_factory=dict)


@dataclass
class OpportunitySpec:
    id: str
    label: str
    type: str
    record_type: str
    date_field: str | None = None
    next_due_field: str | None = None
    interval_months: int = 12
    warn_days: int = 30
    months: int = 12
    match_keywords: list[str] = field(default_factory=list)
    match_fields: list[str] = field(default_factory=list)
    text_field: str | None = None


@dataclass
class FormSpec:
    """A printed form with handwritten boxes, read by the handwriting reader."""

    name: str
    match: list[str]  # words that must appear in the page's OCR text
    size: tuple[float, float]  # page size the positions below were measured on
    anchors: dict[str, tuple[float, float]]  # two printed words and where they sit
    # record, field, (x0, y0, x1, y1), split: a free-writing area read line by line
    boxes: list[tuple[str, str, tuple[float, float, float, float], bool]]
    ignore: bool = False  # pages of this form are left out entirely (listed under Ignored)


@dataclass
class TemplateSpec:
    name: str
    description: str
    record_types: dict[str, RecordTypeSpec]
    opportunities: list[OpportunitySpec]
    customer_record: str | None
    customer_name_field: str | None
    site_field: str | None
    last_work: dict[str, str]
    suggested_name: str
    filename_pattern: re.Pattern | None
    export_columns: list[dict[str, str]]
    raw: dict[str, Any]
    forms: list[FormSpec] = field(default_factory=list)
    skip_pages: list[str] = field(default_factory=list)  # words marking pages not about the customer

    def field_spec(self, record_type: str, key: str) -> FieldSpec | None:
        rt = self.record_types.get(record_type)
        return rt.fields.get(key) if rt else None


def _str_list(value: Any, where: str, errors: list[str]) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, list) and all(isinstance(v, (str, int, float)) for v in value):
        return [str(v) for v in value]
    errors.append(f"{where}: must be a list of words or phrases")
    return []


def parse(yaml_text: str) -> TemplateSpec:
    """Parse and validate. Raises TemplateError with readable messages."""
    errors: list[str] = []
    if len(yaml_text.encode("utf-8")) > MAX_TEMPLATE_BYTES:
        raise TemplateError(["Template is too large (limit 200 KB)."])
    try:
        # safe_load never constructs arbitrary Python objects.
        data = yaml.safe_load(yaml_text)
    except yaml.YAMLError as exc:
        raise TemplateError([f"YAML syntax error: {exc}"]) from exc
    if not isinstance(data, dict):
        raise TemplateError(["Template must be a YAML mapping (key: value pairs)."])

    name = str(data.get("name") or "").strip()
    if not name:
        errors.append("name: required")

    record_types: dict[str, RecordTypeSpec] = {}
    raw_types = data.get("record_types")
    if not isinstance(raw_types, dict) or not raw_types:
        errors.append("record_types: define at least one record type")
        raw_types = {}
    for rkey, rdef in raw_types.items():
        where = f"record_types.{rkey}"
        if not re.fullmatch(r"[a-z][a-z0-9_]*", str(rkey)):
            errors.append(f"{where}: keys must be lowercase letters, digits and _")
            continue
        if not isinstance(rdef, dict):
            errors.append(f"{where}: must be a mapping")
            continue
        scope = rdef.get("scope", "page")
        if scope not in ("file", "page"):
            errors.append(f"{where}.scope: must be 'file' or 'page'")
        mode = rdef.get("mode", "fields")
        if mode not in ("fields", "sentences"):
            errors.append(f"{where}.mode: must be 'fields' or 'sentences'")
        spec = RecordTypeSpec(
            key=rkey,
            label=str(rdef.get("label") or rkey.replace("_", " ").title()),
            scope=scope,
            detect=_str_list(rdef.get("detect"), f"{where}.detect", errors),
            mode=mode,
            keywords=_str_list(rdef.get("keywords"), f"{where}.keywords", errors),
            anchor=rdef.get("anchor"),
        )
        raw_fields = rdef.get("fields") or {}
        if not isinstance(raw_fields, dict):
            errors.append(f"{where}.fields: must be a mapping")
            raw_fields = {}
        if mode == "sentences":
            if not spec.keywords:
                errors.append(f"{where}.keywords: required when mode is 'sentences'")
            raw_fields = raw_fields or {"text": {"label": "Text", "type": "text"}}
        elif not raw_fields:
            errors.append(f"{where}.fields: define at least one field")
        if scope == "page" and mode == "fields" and not spec.detect:
            errors.append(f"{where}.detect: page records need words that identify the page")
        for fkey, fdef in raw_fields.items():
            fwhere = f"{where}.fields.{fkey}"
            if not re.fullmatch(r"[a-z][a-z0-9_]*", str(fkey)):
                errors.append(f"{fwhere}: keys must be lowercase letters, digits and _")
                continue
            fdef = fdef or {}
            if not isinstance(fdef, dict):
                errors.append(f"{fwhere}: must be a mapping")
                continue
            ftype = fdef.get("type", "text")
            if ftype not in FIELD_TYPES:
                errors.append(f"{fwhere}.type: one of {', '.join(sorted(FIELD_TYPES))}")
            pattern = fdef.get("pattern")
            if pattern is not None:
                try:
                    re.compile(str(pattern))
                except re.error as exc:
                    errors.append(f"{fwhere}.pattern: invalid regular expression ({exc})")
            spec.fields[fkey] = FieldSpec(
                key=fkey,
                label=str(fdef.get("label") or fkey.replace("_", " ").capitalize()),
                type=ftype,
                labels=_str_list(fdef.get("labels"), f"{fwhere}.labels", errors),
                pattern=str(pattern) if pattern is not None else None,
                required=bool(fdef.get("required", False)),
                multiple=bool(fdef.get("multiple", False)),
                choices=_str_list(fdef.get("choices"), f"{fwhere}.choices", errors),
            )
        if spec.anchor and spec.anchor not in spec.fields:
            errors.append(f"{where}.anchor: '{spec.anchor}' is not one of its fields")
        record_types[rkey] = spec

    def ref(path: str | None, where: str) -> tuple[str | None, str | None]:
        if not path:
            return None, None
        parts = str(path).split(".")
        if len(parts) != 2 or parts[0] not in record_types:
            errors.append(f"{where}: expected record_type.field, got '{path}'")
            return None, None
        if parts[1] not in record_types[parts[0]].fields:
            errors.append(f"{where}: '{parts[1]}' is not a field of {parts[0]}")
            return None, None
        return parts[0], parts[1]

    cust_rt, cust_field = ref(data.get("customer_name"), "customer_name")
    site_rt, site_field = ref(data.get("site_address"), "site_address")
    if site_rt and cust_rt and site_rt != cust_rt:
        errors.append("site_address: must be a field of the same record as customer_name")

    last_work = data.get("last_work") or {}
    if last_work:
        if not isinstance(last_work, dict):
            errors.append("last_work: must be a mapping")
            last_work = {}
        else:
            ref(f"{last_work.get('record_type')}.{last_work.get('date_field')}", "last_work.date_field")
            if last_work.get("summary_field"):
                ref(f"{last_work.get('record_type')}.{last_work.get('summary_field')}", "last_work.summary_field")

    opportunities: list[OpportunitySpec] = []
    seen_ids: set[str] = set()
    for i, odef in enumerate(data.get("opportunities") or []):
        where = f"opportunities[{i}]"
        if not isinstance(odef, dict):
            errors.append(f"{where}: must be a mapping")
            continue
        oid = str(odef.get("id") or "")
        otype = odef.get("type")
        rt = odef.get("record_type")
        if not re.fullmatch(r"[a-z][a-z0-9_]*", oid):
            errors.append(f"{where}.id: lowercase letters, digits and _")
        elif oid in seen_ids:
            errors.append(f"{where}.id: duplicate id '{oid}'")
        seen_ids.add(oid)
        if otype not in RULE_TYPES:
            errors.append(f"{where}.type: one of {', '.join(sorted(RULE_TYPES))}")
        if rt not in record_types:
            errors.append(f"{where}.record_type: unknown record type '{rt}'")
            continue
        spec = OpportunitySpec(
            id=oid,
            label=str(odef.get("label") or oid),
            type=str(otype),
            record_type=rt,
            date_field=odef.get("date_field"),
            next_due_field=odef.get("next_due_field"),
            interval_months=int(odef.get("interval_months", 12)),
            warn_days=int(odef.get("warn_days", 30)),
            months=int(odef.get("months", 12)),
            match_keywords=_str_list(odef.get("match_keywords"), f"{where}.match_keywords", errors),
            match_fields=_str_list(odef.get("match_fields"), f"{where}.match_fields", errors),
            text_field=odef.get("text_field"),
        )
        fields = record_types[rt].fields
        for attr in ("date_field", "next_due_field", "text_field"):
            val = getattr(spec, attr)
            if val and val not in fields:
                errors.append(f"{where}.{attr}: '{val}' is not a field of {rt}")
        if spec.type in ("due_date", "lapsed_service") and not spec.date_field:
            errors.append(f"{where}.date_field: required for {spec.type}")
        if spec.type == "recommendation" and not spec.text_field:
            spec.text_field = next(iter(fields), None)
        opportunities.append(spec)

    def nums(value: Any, n: int) -> tuple[float, ...]:
        if not isinstance(value, list) or len(value) != n:
            raise ValueError
        return tuple(float(v) for v in value)

    forms: list[FormSpec] = []
    for i, fdef in enumerate(data.get("forms") or []):
        where = f"forms[{i}]"
        try:
            anchors = {str(k): nums(v, 2) for k, v in fdef["anchors"].items()}
            boxes = []
            for b in fdef.get("boxes") or []:
                rt, key = ref(b["field"], f"{where}.boxes")
                x0, y0, x1, y1 = nums(b["box"], 4)
                if rt and x0 < x1 and y0 < y1:
                    boxes.append((rt, key, (x0, y0, x1, y1), b.get("lines") == "auto"))
                elif rt:
                    errors.append(f"{where}.boxes: {b['field']} box must be [left, top, right, bottom]")
            size = nums(fdef["size"], 2)
            ignore = fdef.get("ignore") is True
            if len(anchors) != 2 or min(size) <= 0 or not (boxes or ignore):
                raise ValueError
            forms.append(FormSpec(str(fdef.get("name") or f"form {i + 1}"), _str_list(fdef.get("match"), f"{where}.match", errors), size, anchors, boxes, ignore))
        except (KeyError, TypeError, ValueError, AttributeError):
            errors.append(f"{where}: needs size [width, height], two anchors (word: [x, y]) and boxes ({{field: record.field, box: [left, top, right, bottom]}})")

    export_columns = []
    export = data.get("export") or {}
    for i, col in enumerate((export.get("columns") if isinstance(export, dict) else None) or []):
        if not isinstance(col, dict) or "header" not in col or "value" not in col:
            errors.append(f"export.columns[{i}]: needs 'header' and 'value'")
            continue
        export_columns.append({"header": str(col["header"]), "value": str(col["value"])})

    if errors:
        raise TemplateError(errors)

    filename_pattern = None
    fp = data.get("filename_pattern")
    if fp:
        try:
            filename_pattern = re.compile(str(fp), re.I)
        except re.error as exc:
            errors.append(f"filename_pattern: invalid regular expression ({exc})")
        else:
            cust_fields = record_types[cust_rt].fields if cust_rt in record_types else {}
            for group in filename_pattern.groupindex:
                if group not in cust_fields:
                    errors.append(f"filename_pattern: group '{group}' is not a field of {cust_rt}")
    if errors:
        raise TemplateError(errors)

    return TemplateSpec(
        name=name,
        description=str(data.get("description") or ""),
        record_types=record_types,
        opportunities=opportunities,
        customer_record=cust_rt,
        customer_name_field=cust_field,
        site_field=site_field,
        last_work=last_work,
        suggested_name=str(data.get("suggested_name") or "{site} ({customer})"),
        filename_pattern=filename_pattern,
        export_columns=export_columns,
        raw=data,
        forms=forms,
        skip_pages=_str_list(data.get("skip_pages"), "skip_pages", errors),
    )
