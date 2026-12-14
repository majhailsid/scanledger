"""Suggest follow-up opportunities from a client file's records.

Every opportunity carries the reason and the page it came from. Nothing is
suggested without evidence in the file.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

from dateutil.relativedelta import relativedelta

from .extract.normalize import to_date
from .template_schema import TemplateSpec


@dataclass
class SimpleRecord:
    record_type: str
    values: dict[str, str]
    page_id: int | None
    page_number: int | None


@dataclass
class OpportunityDraft:
    rule_id: str
    label: str
    site: str
    reason: str
    due_date: date | None
    page_id: int | None
    evidence: str


def _site_of(rec: SimpleRecord, default_site: str) -> str:
    return rec.values.get("site") or default_site


def _page(rec: SimpleRecord) -> str:
    return f" (page {rec.page_number})" if rec.page_number else ""


def compute(
    template: TemplateSpec,
    records: list[SimpleRecord],
    default_site: str,
    today: date | None = None,
) -> list[OpportunityDraft]:
    today = today or date.today()
    found: list[OpportunityDraft] = []

    for rule in template.opportunities:
        recs = [r for r in records if r.record_type == rule.record_type]

        if rule.type == "due_date":
            for rec in recs:
                last = to_date(rec.values.get(rule.date_field or "", ""))
                stated = to_date(rec.values.get(rule.next_due_field or "", "")) if rule.next_due_field else None
                if not last and not stated:
                    continue
                due = stated or (last + relativedelta(months=rule.interval_months))
                if due > today + relativedelta(days=rule.warn_days):
                    continue
                ident = rec.values.get(rec_anchor(template, rule.record_type), "")
                status = "overdue since" if due < today else "due"
                basis = (
                    f"next due date stated on the report: {due.isoformat()}"
                    if stated
                    else f"last test {last.isoformat()} + {rule.interval_months} months"
                )
                found.append(
                    OpportunityDraft(
                        rule_id=rule.id,
                        label=rule.label,
                        site=_site_of(rec, default_site),
                        reason=f"{rule.label}{' for ' + ident if ident else ''}: {status} "
                        f"{due.isoformat()} ({basis}){_page(rec)}.",
                        due_date=due,
                        page_id=rec.page_id,
                        evidence=", ".join(f"{k}: {v}" for k, v in rec.values.items() if v)[:500],
                    )
                )

        elif rule.type == "lapsed_service":
            if rule.match_keywords:
                pats = [re.compile(rf"\b{re.escape(k.lower())}\b") for k in rule.match_keywords]
                fields = rule.match_fields or list(template.record_types[rule.record_type].fields)

                def matches(rec: SimpleRecord, fields=fields, pats=pats) -> bool:
                    text = " ".join(rec.values.get(f, "") for f in fields).lower()
                    return any(p.search(text) for p in pats)

                recs = [r for r in recs if matches(r)]
            dated = [(to_date(r.values.get(rule.date_field or "", "")), r) for r in recs]
            dated = [(d, r) for d, r in dated if d]
            if not dated:
                continue
            by_site: dict[str, tuple[date, SimpleRecord]] = {}
            for d, r in dated:
                site = _site_of(r, default_site)
                if site not in by_site or d > by_site[site][0]:
                    by_site[site] = (d, r)
            for site, (d, r) in by_site.items():
                if d + relativedelta(months=rule.months) > today:
                    continue
                summary = r.values.get(template.last_work.get("summary_field", ""), "")
                found.append(
                    OpportunityDraft(
                        rule_id=rule.id,
                        label=rule.label,
                        site=site,
                        reason=f"{rule.label}: last matching service {d.isoformat()}"
                        f"{' - ' + summary[:120] if summary else ''}{_page(r)}; "
                        f"more than {rule.months} months ago.",
                        due_date=d + relativedelta(months=rule.months),
                        page_id=r.page_id,
                        evidence=summary[:500],
                    )
                )

        elif rule.type == "recommendation":
            for rec in recs:
                text = rec.values.get(rule.text_field or "text", "")
                if not text:
                    continue
                found.append(
                    OpportunityDraft(
                        rule_id=rule.id,
                        label=rule.label,
                        site=_site_of(rec, default_site),
                        reason=f'{rule.label}: "{text[:300]}"{_page(rec)}.',
                        due_date=None,
                        page_id=rec.page_id,
                        evidence=text[:500],
                    )
                )
    return found


def rec_anchor(template: TemplateSpec, record_type: str) -> str:
    rt = template.record_types.get(record_type)
    return (rt.anchor or "") if rt else ""


def last_work(template: TemplateSpec, records: list[SimpleRecord], site: str | None = None) -> SimpleRecord | None:
    spec = template.last_work
    if not spec:
        return None
    best: tuple[date, SimpleRecord] | None = None
    for rec in records:
        if rec.record_type != spec.get("record_type"):
            continue
        if site is not None and rec.values.get("site") and rec.values.get("site") != site:
            continue
        d = to_date(rec.values.get(spec.get("date_field", ""), ""))
        if d and (best is None or d > best[0]):
            best = (d, rec)
    return best[1] if best else None
