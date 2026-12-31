"""Import -> OCR -> rules -> (optional cloud) -> opportunities.

Source files are only ever opened for reading.
"""

from __future__ import annotations

import logging
import re
from decimal import Decimal
from pathlib import Path

from django.db import transaction
from django.utils import timezone
from PIL import Image

from scanledger.paths import page_cache_dir

from . import conf, documents, naming, ocr
from . import opportunities as opp
from .extract import cloud, handwriting, rules
from .extract import normalize as nz
from .extract.base import FieldDraft, PageInput, RecordDraft
from .models import (
    ExtractionRun,
    Field,
    Opportunity,
    Page,
    Record,
    SourceFile,
    SourceFolder,
    Template,
)
from .template_schema import FieldSpec, TemplateSpec, parse

logger = logging.getLogger(__name__)


class RunError(RuntimeError):
    pass


def active_template() -> tuple[Template, TemplateSpec]:
    tpl = Template.active()
    if tpl is None:
        raise RunError("No template is set up. Choose one in Templates.")
    return tpl, parse(tpl.yaml_text)


def resolve_scope(folder: SourceFolder, subpath: str) -> Path:
    root = Path(folder.path).resolve()
    target = (root / subpath).resolve() if subpath else root
    if target != root and root not in target.parents:
        raise RunError("The chosen subfolder is outside the source folder.")
    if not target.exists():
        raise RunError(f"Folder not found: {target}")
    return target


def in_subpath(rel_path: str, subpath: str) -> bool:
    """True if rel_path is the subfolder (or file) itself or inside it, whatever the slashes or case."""
    rel, sub = (x.replace("\\", "/").strip("/").casefold() for x in (rel_path, subpath))
    return not sub or rel == sub or rel.startswith(sub + "/")


# --- Saving drafts -----------------------------------------------------------

def normalize_value(spec_type: str, value: str, spec: FieldSpec | None = None) -> tuple[str, float]:
    """Normalise cloud or manual values. Returns (value, confidence factor).

    With the field's ``spec`` (cloud and handwriting values), its pattern and
    choices apply too, so "W/O 5521" is stored as "5521" like the rules store it.
    """
    value = value.strip()
    if spec is not None and value:
        if spec.pattern:
            m = re.search(spec.pattern, value)
            if m:
                return nz.clean_text(m.group(1) if m.groups() else m.group(0)), 1.0
        if spec_type == "choice" and spec.choices:
            choice = nz.match_choice(value, spec.choices)
            return (choice, 1.0) if choice else (value, 0.7)
    if spec_type == "name":
        return nz.clean_name(value), 1.0
    if spec_type == "phone":
        # handwriting reads "604-555-0 199": close up spaces inside the last group
        found = nz.find_phone(value) or nz.find_phone(
            re.sub(r"\d{3}[-.]\d{3}[-.][\d ]{4,6}", lambda m: m[0].replace(" ", ""), value))
        return (found, 1.0) if found else (value, 0.7)
    if spec_type == "email":
        found = nz.find_email(value) or nz.find_email(re.sub(r"\s+", "", value))  # handwriting reads "a. b@ gmail. com"
        return (found, 1.0) if found else (value, 0.7)
    if spec_type == "date":
        iso, ambiguous = nz.parse_date(value)
        if iso:
            return iso, (0.8 if ambiguous else 1.0)
        return value, 0.6
    return value, 1.0


def _save_line_images(drafts: list[RecordDraft], cache: Path, stem: str) -> None:
    """Store each handwritten box next to its page image, so review can show it and offer it for training."""
    n = 0
    for draft in drafts:
        for fd in draft.fields.values():
            for line in fd.lines:
                n += 1
                line["image"].save(cache / f"{stem}_hw{n}.png")
                line["image"] = f"{stem}_hw{n}.png"


def _save_field(record: Record, key: str, draft: FieldDraft, pages: dict[int, Page]) -> Field:
    return Field.objects.create(
        record=record,
        key=key,
        value=draft.value,
        original_value=draft.value,
        confidence=draft.confidence,
        page=pages.get(draft.page_index) if draft.page_index is not None else None,
        box=draft.box,
        evidence=draft.evidence,
        extractor=draft.extractor,
        lines=draft.lines,
    )


def save_drafts(sf: SourceFile, drafts: list[RecordDraft], pages: dict[int, Page]) -> None:
    for pos, draft in enumerate(drafts):
        record = Record.objects.create(
            source_file=sf,
            record_type=draft.record_type,
            page=pages.get(draft.page_index) if draft.page_index is not None else None,
            position=pos,
        )
        for key, fd in draft.fields.items():
            _save_field(record, key, fd, pages)
        for key, extras in draft.extra.items():
            for fd in extras:
                _save_field(record, key, fd, pages)


# --- Per-file processing -------------------------------------------------------

def _is_blank(image: Image.Image) -> bool:
    """A page is blank when almost no pixels are dark (ink).

    Works on a moderately reduced copy: small enough to be fast, large enough
    that a few handwritten words still count as ink.
    """
    work = image.convert("L")
    work.thumbnail((1000, 1000))
    histogram = work.histogram()
    dark = sum(histogram[:160])
    return dark / max(1, work.width * work.height) < 0.0005


def process_file(sf: SourceFile, spec: TemplateSpec) -> list[int]:
    """OCR every page and run the rules. Returns page indexes needing cloud."""
    ocr.configure(conf.get("tesseract_cmd") or "")
    lang = conf.get("ocr_language") or "eng"
    max_px = int(conf.get("page_image_max_px") or 1800)
    low_conf = float(conf.get("low_ocr_conf") or 60)
    read_forms = bool(spec.forms) and handwriting.available()
    # Ignored forms are recognised with OCR alone, so they are skipped even without the handwriting reader.
    look_for = spec.forms if read_forms else [f for f in spec.forms if f.ignore]
    handwritten: dict[int, list[RecordDraft]] = {}
    own = nz.OwnDetails(conf.get("own_details"))

    with transaction.atomic():
        sf.pages.all().delete()
        sf.records.all().delete()
        sf.opportunities.all().delete()

    cache = page_cache_dir()
    page_inputs: list[PageInput] = []
    page_rows: dict[int, Page] = {}
    for index, image in enumerate(documents.iter_pages(sf.abs_path)):
        name = f"{sf.id}_{sf.sha256[:12]}_{index}.jpg"
        blank = _is_blank(image)
        lines: list = []
        mean_conf = 0.0
        error = ""
        upright = image
        if not blank:
            try:
                # Scans fed in upside down or sideways are turned before reading;
                # the preview is saved turned the same way so highlights line up.
                lines, mean_conf, upright, angle = ocr.ocr_page_upright(image, lang, low_conf)
                if angle:
                    logger.info("%s page %s read turned %s degrees", sf.rel_path, index + 1, angle)
            except ocr.OCRUnavailable:
                raise
            except Exception as exc:  # one bad page must not stop the file
                logger.exception("OCR failed on %s page %s", sf.rel_path, index + 1)
                error = f"OCR failed: {exc}"
        scale, width, height = documents.save_preview(upright, cache / name, max_px)
        lines_json: list[dict] = []
        for ln in lines:
            item = ln.as_json()
            item["box"] = [round(v * scale) for v in item["box"]]
            if "words" in item:
                item["words"] = [[wd[0]] + [round(v * scale) for v in wd[1:]] for wd in item["words"]]
            lines_json.append(item)
        text = "\n".join(ln["text"] for ln in lines_json)
        skip = rules.skip_reason(spec, text, own) if lines_json else ""
        if look_for and lines_json and not skip:
            try:
                found = handwriting.find_form(upright, text, look_for, index)
                if found and found[0].ignore:
                    skip = f"Ignored form: {found[0].name}"
                elif found:
                    form, turned, to_page = found
                    handwritten[index] = handwriting.read_form(turned, form, to_page, index)
                    _save_line_images(handwritten[index], cache, name.rsplit(".", 1)[0])
            except Exception:  # the rules results still stand
                logger.exception("Handwriting reader failed on %s page %s", sf.rel_path, index + 1)
        if upright is not image:
            upright.close()
        page_rows[index] = Page.objects.create(
            source_file=sf,
            index=index,
            image_name=name,
            width=width,
            height=height,
            ocr_text="\n".join(ln["text"] for ln in lines_json),
            lines=lines_json,
            ocr_conf=round(mean_conf, 1),
            error=error,
            skip_reason=skip,
        )
        page_inputs.append(
            PageInput(index=index, lines=lines_json, ocr_conf=mean_conf, width=width, height=height, blank=blank,
                      skip_reason=skip)
        )
        image.close()

    drafts, page_types = rules.extract(spec, page_inputs, nz.OwnDetails(conf.get("own_details")), sf.rel_path)
    footer = rules.footer_phones(ln["text"] for p in page_inputs for ln in p.lines)
    rules.drop_footer_phones(spec, drafts, footer)
    for hw in handwritten.values():
        rules.drop_footer_phones(spec, hw, footer)
    save_drafts(sf, drafts, page_rows)
    for index, hw in handwritten.items():
        if hw:
            merge_drafts(sf, page_rows[index], hw, spec)
    for index, types in page_types.items():
        Page.objects.filter(pk=page_rows[index].pk).update(doc_types=types)

    need = rules.pages_needing_cloud(
        spec,
        page_inputs,
        drafts,
        page_types,
        float(conf.get("confidence_threshold")),
        float(conf.get("low_ocr_conf")),
    )
    Page.objects.filter(source_file=sf, index__in=need).update(needs_cloud=True)
    sf.page_count = len(page_inputs)
    sf.save(update_fields=["page_count"])
    return sorted(need)


# --- Derived values --------------------------------------------------------------

def simple_records(sf: SourceFile) -> list[opp.SimpleRecord]:
    out = []
    for rec in sf.records.prefetch_related("fields", "page").all():
        values: dict[str, str] = {}
        for f in rec.fields.all():
            if f.key not in values and f.effective_value:
                values[f.key] = f.effective_value
        out.append(
            opp.SimpleRecord(
                record_type=rec.record_type,
                values=values,
                page_id=rec.page_id,
                page_number=rec.page.number if rec.page else None,
            )
        )
    return out


def file_sites(sf: SourceFile, spec: TemplateSpec) -> list[str]:
    if not (spec.customer_record and spec.site_field):
        return []
    sites: list[str] = []
    for f in Field.objects.filter(
        record__source_file=sf, record__record_type=spec.customer_record, key=spec.site_field
    ).order_by("id"):
        v = f.effective_value
        if v and v not in sites:
            sites.append(v)
    return sites


def customer_name(sf: SourceFile, spec: TemplateSpec) -> str:
    if not (spec.customer_record and spec.customer_name_field):
        return ""
    f = (
        Field.objects.filter(
            record__source_file=sf, record__record_type=spec.customer_record, key=spec.customer_name_field
        )
        .order_by("id")
        .first()
    )
    return f.effective_value if f else ""


def finalize_file(sf: SourceFile, spec: TemplateSpec) -> None:
    """Recompute everything derived from the fields (after extraction or review)."""
    threshold = float(conf.get("confidence_threshold"))
    sites = file_sites(sf, spec)
    name = customer_name(sf, spec)
    records = simple_records(sf)
    drafts = opp.compute(spec, records, sites[0] if sites else "")

    with transaction.atomic():
        sf.opportunities.all().delete()
        Opportunity.objects.bulk_create(
            Opportunity(
                source_file=sf,
                rule_id=d.rule_id,
                label=d.label,
                site=d.site,
                reason=d.reason,
                due_date=d.due_date,
                page_id=d.page_id,
                evidence=d.evidence,
            )
            for d in drafts
        )
        needs_check = Field.objects.filter(record__source_file=sf).exclude(
            status__in=[Field.Status.APPROVED, Field.Status.CORRECTED, Field.Status.UNREADABLE]
        )
        sf.needs_check_count = sum(1 for f in needs_check if f.confidence < threshold or f.status == Field.Status.DEFERRED) + (
            0 if name else 1
        )
        sf.customer_name = name[:300]
        sf.site_summary = "; ".join(sites)[:500]
        sf.suggested_name = (
            naming.suggest(spec.suggested_name, name, sites[0] if sites else "", Path(sf.rel_path).suffix)
            if sf.looks_unnamed or not name
            else ""
        )
        if sf.looks_unnamed and not sf.suggested_name:
            sf.suggested_name = ""
        sf.save(
            update_fields=["needs_check_count", "customer_name", "site_summary", "suggested_name"]
        )


# --- Runs ----------------------------------------------------------------------

def _refresh(run: ExtractionRun) -> ExtractionRun:
    run.refresh_from_db()
    return run


def process_run(run: ExtractionRun) -> None:
    """Stage 1: discover files, OCR, rules. Free and local."""
    tpl, spec = active_template()
    folder = run.folder
    root = resolve_scope(folder, run.subpath)
    run.status = ExtractionRun.Status.RUNNING
    run.message = f"Template: {tpl.name}"
    run.save(update_fields=["status", "message"])

    paths = [root] if root.is_file() else list(documents.discover(root))
    run.files_total = len(paths)
    run.save(update_fields=["files_total"])
    folder_root = Path(folder.path).resolve()
    touched: list[int] = []

    for path in paths:
        if _refresh(run).cancel_requested:
            run.status = ExtractionRun.Status.CANCELLED
            run.finished_at = timezone.now()
            run.save(update_fields=["status", "finished_at"])
            return
        rel = str(path.resolve().relative_to(folder_root))
        try:
            stat = path.stat()
            sf = SourceFile.objects.filter(folder=folder, rel_path=rel).first()
            # A template edited after the file was read means the file is read again.
            done = bool(sf and sf.status == SourceFile.Status.EXTRACTED and sf.extracted_at and sf.extracted_at >= tpl.updated_at)
            if done and sf.size == stat.st_size and sf.mtime == stat.st_mtime:
                run.files_skipped += 1
                touched.append(sf.id)
                continue
            sha = documents.sha256_of(path)
            if done and sf.sha256 == sha:
                sf.mtime = stat.st_mtime
                sf.save(update_fields=["mtime"])
                run.files_skipped += 1
                touched.append(sf.id)
                continue
            # Reading again deletes the old values, so never do it silently to reviewed work.
            if sf and sf.status in (SourceFile.Status.EXTRACTED, SourceFile.Status.CHANGED) and sf.records.filter(
                fields__status__in=[Field.Status.APPROVED, Field.Status.CORRECTED, Field.Status.UNREADABLE]
            ).exists():
                sf.status = SourceFile.Status.CHANGED
                sf.error = "The scan or the template changed after this file was reviewed. Re-read it to apply the change."
                sf.save(update_fields=["status", "error"])
                run.files_skipped += 1
                touched.append(sf.id)
                continue
            if sf is None:
                sf = SourceFile.objects.create(
                    folder=folder, rel_path=rel, sha256=sha, size=stat.st_size, mtime=stat.st_mtime
                )
            else:
                sf.sha256, sf.size, sf.mtime = sha, stat.st_size, stat.st_mtime
            original = (
                SourceFile.objects.filter(sha256=sha, status=SourceFile.Status.EXTRACTED, duplicate_of=None)
                .exclude(pk=sf.pk)
                .first()
            )
            if original:
                sf.duplicate_of = original
                sf.status = SourceFile.Status.EXTRACTED
                sf.customer_name = original.customer_name
                sf.error = ""
                sf.extracted_at = timezone.now()
                sf.save()
                run.files_skipped += 1
                continue
            sf.status = SourceFile.Status.PROCESSING
            sf.error = ""
            sf.duplicate_of = None
            sf.save()
            process_file(sf, spec)
            finalize_file(sf, spec)
            sf.status = SourceFile.Status.EXTRACTED
            sf.extracted_at = timezone.now()
            sf.save(update_fields=["status", "extracted_at"])
            run.files_done += 1
            run.pages_done += sf.page_count
            touched.append(sf.id)
        except ocr.OCRUnavailable:
            raise
        except Exception as exc:
            logger.exception("Failed to process %s", rel)
            run.files_failed += 1
            SourceFile.objects.filter(folder=folder, rel_path=rel).update(
                status=SourceFile.Status.ERROR, error=str(exc)[:1000]
            )
        finally:
            run.save(update_fields=["files_done", "files_skipped", "files_failed", "pages_done"])

    if run.mode == ExtractionRun.Mode.HYBRID:
        pages = Page.objects.filter(source_file_id__in=touched, needs_cloud=True, cloud_done=False)
        model = conf.get("cloud_model")
        p_in, p_out = conf.price(model)
        estimate = sum((cloud.estimate_page_cost(p.width, p.height, p_in, p_out) for p in pages), Decimal(0))
        run.cloud_pages_planned = pages.count()
        run.estimated_cost = estimate.quantize(Decimal("0.0001"))
        run.cloud_model = model
        if run.cloud_pages_planned:
            run.status = ExtractionRun.Status.AWAITING_APPROVAL
            run.message = (
                f"{run.cloud_pages_planned} page(s) could not be read confidently. "
                f"Estimated cloud cost about ${run.estimated_cost:.2f} with {model}."
            )
            run.save()
            return
    run.status = ExtractionRun.Status.DONE
    run.finished_at = timezone.now()
    run.save()


CLOUD_AGREES = 0.97  # rules and cloud read the same value
CLOUD_DISAGREES_MARGIN = 0.01  # a disagreement is kept just under the review threshold


def _same(ftype: str, a: str, b: str) -> bool:
    if ftype == "phone":
        return re.sub(r"\D", "", a)[-10:] == re.sub(r"\D", "", b)[-10:]
    return re.sub(r"[^a-z0-9]", "", a.lower()) == re.sub(r"[^a-z0-9]", "", b.lower())


def _reconcile(fd: FieldDraft, ftype: str, other_value: str, other_conf: float, other_extractor: str,
               threshold: float) -> None:
    """Compare a cloud value with what the rules read for the same field.

    Agreement raises confidence. On disagreement the cloud value is kept (it
    reads blurred and handwritten text far better than OCR) but flagged as
    "Needs check", with both readings in the evidence.
    """
    if not other_value:
        return
    if _same(ftype, fd.value, other_value):
        fd.confidence = max(fd.confidence, other_conf, CLOUD_AGREES)
        fd.evidence = f"Cloud and {other_extractor} read the same value"
    else:
        fd.confidence = min(fd.confidence, threshold - CLOUD_DISAGREES_MARGIN)
        fd.evidence = f"Cloud read \"{fd.value}\"; {other_extractor} read \"{other_value}\". Check the page."[:300]


def merge_drafts(sf: SourceFile, page: Page, drafts: list[RecordDraft], spec: TemplateSpec) -> None:
    """Merge one page's cloud or handwriting values over the rules' unreviewed ones."""
    threshold = float(conf.get("confidence_threshold"))
    pages = {page.index: page}
    own = nz.OwnDetails(conf.get("own_details"))
    for draft in drafts:  # never accept the business's own details as a customer's
        draft.fields = {k: fd for k, fd in draft.fields.items() if not own.matches(fd.value)}
    footer = rules.footer_phones(ln["text"] for p in sf.pages.all() for ln in p.lines)
    replaced: dict[str, list[dict]] = {}  # this page's rule records taken out, by record type
    with transaction.atomic():
        for draft in drafts:
            rt = spec.record_types[draft.record_type]
            for key, fd in draft.fields.items():
                fspec = rt.fields.get(key)
                ftype = fspec.type if fspec else "text"
                value, factor = normalize_value(ftype, fd.value, fspec)
                fd.value, fd.confidence = value, round(fd.confidence * factor, 3)
                if fd.extractor == "handwriting" and ftype in ("phone", "email", "date") and factor < 0.8:
                    fd.value = ""  # an unreadable handwritten number is noise, not a lead
                if ftype in ("phone", "email") and factor < 0.8:
                    fd.value = ""  # not a valid phone or email: a permit number, OCR noise
            draft.fields = {k: fd for k, fd in draft.fields.items() if fd.value}
            rules.drop_footer_phones(spec, [draft], footer)
            if rt.scope == "file":
                record = sf.records.filter(record_type=rt.key).first()
                if record is None:
                    record = Record.objects.create(source_file=sf, record_type=rt.key, page=page)
                for key, fd in draft.fields.items():
                    fspec = rt.fields.get(key)
                    ftype = fspec.type if fspec else "text"
                    existing = record.fields.filter(key=key).order_by("id").first()
                    if existing is None:
                        _save_field(record, key, fd, pages)
                        continue
                    if existing.is_reviewed or existing.extractor == fd.extractor:
                        continue
                    if fd.extractor == "cloud":
                        if existing.extractor == "filename" and existing.value:
                            continue  # staff typed the file name
                        _reconcile(fd, ftype, existing.value, existing.confidence, existing.extractor, threshold)
                        replace = True
                    else:
                        replace = (
                            existing.confidence < threshold
                            or not existing.value
                            # A box on a known form beats a label guess from the page text,
                            # but not the file name, which staff typed.
                            or (fd.extractor == "handwriting" and existing.extractor == "rules")
                        )
                    if replace:
                        existing.value = existing.original_value = fd.value
                        existing.confidence = fd.confidence
                        existing.extractor = fd.extractor
                        existing.page = page
                        existing.box = None
                        existing.evidence = fd.evidence
                        existing.lines = fd.lines
                        existing.save()
            else:
                # This page's unreviewed rule records of the same type are replaced by the
                # new ones (once per type, so several new records on a page all stay). Values
                # the rules read and the new reading missed are carried over.
                if rt.key not in replaced:
                    replaced[rt.key] = []
                    for rec in sf.records.filter(record_type=rt.key, page=page).prefetch_related("fields"):
                        fields = list(rec.fields.all())
                        if any(f.is_reviewed for f in fields):
                            continue
                        replaced[rt.key].append({f.key: f for f in fields})
                        rec.delete()
                old = replaced[rt.key]
                match = _match_old(rt, draft, old)
                if match is not None:
                    old.remove(match)
                    for key, f in match.items():
                        fspec = rt.fields.get(key)
                        ftype = fspec.type if fspec else "text"
                        if key in draft.fields and draft.fields[key].extractor == "cloud":
                            _reconcile(draft.fields[key], ftype, f.value, f.confidence, f.extractor, threshold)
                        elif key not in draft.fields and f.value:
                            draft.fields[key] = FieldDraft(
                                value=f.value, confidence=f.confidence, page_index=page.index, box=f.box,
                                evidence=f.evidence, extractor=f.extractor, lines=f.lines,
                            )
                save_drafts(sf, [draft], pages)


def _match_old(rt, draft: RecordDraft, old: list[dict]) -> dict | None:
    """The replaced rule record that describes the same thing as ``draft``."""
    if not old:
        return None
    if rt.anchor and rt.anchor in draft.fields:
        want = re.sub(r"[^a-z0-9]", "", draft.fields[rt.anchor].value.lower())
        for o in old:
            f = o.get(rt.anchor)
            if f and re.sub(r"[^a-z0-9]", "", f.value.lower()) == want:
                return o
        return None
    return old[0]


def run_cloud(run: ExtractionRun) -> None:
    """Stage 2 (Hybrid, after approval): send hard pages to the cloud, within the cap."""
    from .secrets_store import get_api_key

    _tpl, spec = active_template()
    api_key = get_api_key()
    if not api_key:
        raise RunError("No cloud API key is saved. Add one in Settings, or use Rules only.")
    model = run.cloud_model or conf.get("cloud_model")
    p_in, p_out = conf.price(model)
    cap = Decimal(run.cost_cap)
    pages = (
        Page.objects.filter(
            source_file__folder=run.folder, needs_cloud=True, cloud_done=False,
            source_file__status=SourceFile.Status.EXTRACTED,
        )
        .select_related("source_file")
        .order_by("source_file__rel_path", "index")
    )
    if run.subpath:
        pages = [p for p in pages if in_subpath(p.source_file.rel_path, run.subpath)]
    touched: set[int] = set()
    for page in pages:
        if _refresh(run).cancel_requested:
            run.status = ExtractionRun.Status.CANCELLED
            break
        next_cost = cloud.estimate_page_cost(page.width, page.height, p_in, p_out)
        if Decimal(run.actual_cost) + next_cost > cap:
            run.message = f"Stopped at the spending cap (${cap:.2f}). Remaining pages were not sent."
            break
        image_path = page_cache_dir() / page.image_name
        with Image.open(image_path) as img:
            img.load()
            result = cloud.extract_page(spec, img, page.index, api_key, model, p_in, p_out,
                                        conf.get("own_details") or "")
        merge_drafts(page.source_file, page, result.records, spec)
        page.cloud_done = True
        page.save(update_fields=["cloud_done"])
        run.actual_cost = (Decimal(run.actual_cost) + result.cost).quantize(Decimal("0.0001"))
        run.cloud_pages_done += 1
        run.save(update_fields=["actual_cost", "cloud_pages_done", "message"])
        touched.add(page.source_file_id)
    for sf in SourceFile.objects.filter(pk__in=touched):
        finalize_file(sf, spec)
    done = (
        f"Cloud read {run.cloud_pages_done} page(s) "
        f"for ${Decimal(run.actual_cost):.4f} with {model}."
    )
    run.message = f"{done} {run.message}" if run.message.startswith("Stopped at") else done
    if run.status != ExtractionRun.Status.CANCELLED:
        run.status = ExtractionRun.Status.DONE
    run.finished_at = timezone.now()
    run.save()
