from __future__ import annotations

import logging
import uuid
from datetime import date
from decimal import Decimal
from pathlib import Path

from django.contrib import messages
from django.contrib.auth import get_user_model, login
from django.contrib.auth.decorators import user_passes_test
from django.core.paginator import Paginator
from django.db.models import Count, Q, Sum
from django.http import FileResponse, Http404, HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from scanledger.paths import data_dir, page_cache_dir, training_dir

from . import audit, conf, documents, exporter, pipeline, secrets_store, updater, worker
from .forms import (
    ApiKeyForm,
    ExportForm,
    FolderForm,
    RunForm,
    SettingsForm,
    SetupForm,
    StaffUserForm,
    TemplateForm,
    UpdateTokenForm,
    UploadForm,
)
from .models import AuditLog, ExtractionRun, Field, Page, Record, SourceFile, SourceFolder, Template, TrainingExample
from .samples import SAMPLES, ensure_samples, sample_text
from .security import bitlocker_status, is_admin
from .template_schema import TemplateError, parse

logger = logging.getLogger(__name__)

admin_required = user_passes_test(is_admin)

QUEUE_FILTERS = {
    "needs_check": ("Needs check", Q(needs_check_count__gt=0, status=SourceFile.Status.EXTRACTED)),
    "all": ("All files", Q()),
    "opportunities": ("Has opportunity", Q(opportunities__isnull=False)),
    "unnamed": ("Unnamed scans", ~Q(suggested_name="")),
    "errors": ("Errors / missing", Q(status__in=[SourceFile.Status.ERROR, SourceFile.Status.MISSING, SourceFile.Status.CHANGED])),
    "do_not_call": ("Do not call", Q(do_not_call=True)),
}


# --- Setup and accounts ---------------------------------------------------------

def setup(request):
    User = get_user_model()
    if User.objects.exists():
        return redirect("login")
    form = SetupForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.save(commit=False)
        user.is_staff = True
        user.is_superuser = True
        user.save()
        ensure_samples()
        audit.log(user, "setup", "Administrator account created")
        login(request, user, backend="django.contrib.auth.backends.ModelBackend")
        messages.success(request, "Welcome. Next, add the folder that holds your scans.")
        return redirect("import")
    return render(request, "core/setup.html", {"form": form})


@admin_required
def users(request):
    User = get_user_model()
    form = StaffUserForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.save(commit=False)
        user.is_staff = user.is_superuser = form.cleaned_data["is_admin"]
        user.save()
        audit.log(request, "user_created", f"{user.username} admin={user.is_superuser}")
        messages.success(request, f"Account {user.username} created.")
        return redirect("users")
    return render(request, "core/users.html", {"form": form, "users": User.objects.order_by("username")})


@admin_required
@require_POST
def user_toggle(request, user_id: int):
    User = get_user_model()
    user = get_object_or_404(User, pk=user_id)
    if user == request.user:
        messages.error(request, "You cannot deactivate your own account.")
    else:
        user.is_active = not user.is_active
        user.save(update_fields=["is_active"])
        audit.log(request, "user_toggled", f"{user.username} active={user.is_active}")
    return redirect("users")


# --- Queue -------------------------------------------------------------------------

def _queue_qs(request):
    key = request.GET.get("filter", "needs_check")
    if key not in QUEUE_FILTERS:
        key = "needs_check"
    qs = SourceFile.objects.filter(QUEUE_FILTERS[key][1]).select_related("folder").distinct()
    q = request.GET.get("q", "").strip()[:200]
    if q:
        qs = qs.filter(Q(customer_name__icontains=q) | Q(site_summary__icontains=q) | Q(rel_path__icontains=q))
    return key, q, qs.order_by("rel_path")


def queue(request):
    key, q, qs = _queue_qs(request)
    request.session["queue_params"] = request.GET.urlencode()
    page = Paginator(qs, 50).get_page(request.GET.get("page"))
    stats = SourceFile.objects.aggregate(
        files=Count("id"),
        pages=Sum("page_count"),
        needs=Count("id", filter=Q(needs_check_count__gt=0)),
    )
    stats["opportunities"] = SourceFile.objects.filter(opportunities__isnull=False).distinct().count()
    ctx = {
        "page": page,
        "filter": key,
        "filters": [(k, v[0]) for k, v in QUEUE_FILTERS.items()],
        "q": q,
        "stats": stats,
        "active_runs": ExtractionRun.objects.filter(
            status__in=[ExtractionRun.Status.QUEUED, ExtractionRun.Status.RUNNING, ExtractionRun.Status.AWAITING_APPROVAL, ExtractionRun.Status.CLOUD]
        ),
        "has_folders": SourceFolder.objects.exists(),
    }
    if request.headers.get("HX-Request"):
        return render(request, "core/_queue_table.html", ctx)
    return render(request, "core/queue.html", ctx)


# --- Review desk ---------------------------------------------------------------------

def _spec():
    tpl = Template.active()
    return parse(tpl.yaml_text) if tpl else None


def _groups(sf: SourceFile, spec):
    groups = []
    records = sf.records.prefetch_related("fields__page").select_related("page")
    order = list(spec.record_types) if spec else []
    for rkey in order + sorted({r.record_type for r in records} - set(order)):
        rt = spec.record_types.get(rkey) if spec else None
        recs = [r for r in records if r.record_type == rkey]
        if not recs:
            continue
        items = []
        for r in recs:
            fields = []
            for f in r.fields.all():
                fspec = rt.fields.get(f.key) if rt else None
                fields.append({"field": f, "label": fspec.label if fspec else f.key, "type": fspec.type if fspec else "text"})
            items.append({"record": r, "fields": fields})
        groups.append({"key": rkey, "label": rt.label if rt else rkey, "items": items})
    return groups


def _marks(groups, page, threshold: float, selected: int) -> list[dict]:
    """Every value read from this page, with where it was read: red needs a check, yellow is unreviewed, green is done."""
    marks = []
    for group in groups:
        for item in group["items"]:
            for fitem in item["fields"]:
                f = fitem["field"]
                if not page or f.page_id != page.id or not f.box:
                    continue
                if f.is_reviewed:
                    colour = "ok"
                elif f.status == Field.Status.DEFERRED or f.confidence < threshold:
                    colour = "bad"
                else:
                    colour = "warn"
                marks.append({"field": f, "label": fitem["label"], "colour": colour, "selected": f.pk == selected})
    return marks


def _mark_targets(groups, spec) -> list[tuple[str, str]]:
    """The fields a box drawn on the page can fill: every template field of every record, found or not."""
    targets = []
    seen_types = set()
    for group in groups:
        seen_types.add(group["key"])
        rt = spec.record_types.get(group["key"]) if spec else None
        many = len(group["items"]) > 1
        for n, item in enumerate(group["items"], 1):
            keys = list(rt.fields) if rt else [fi["field"].key for fi in item["fields"]]
            for key in keys:
                label = rt.fields[key].label if rt else key
                targets.append((f"r{item['record'].pk}:{key}", f"{group['label']}{f' #{n}' if many else ''}: {label}"))
    for rkey, rt in (spec.record_types.items() if spec else []):
        if rkey not in seen_types:  # nothing of this kind found yet: drawing creates it
            targets.extend((f"t:{rkey}:{key}", f"{rt.label} (new): {f.label}") for key, f in rt.fields.items())
    return targets


@require_POST
def page_mark(request, page_id: int):
    """The reviewer drew a box on the page: read the text inside it and put it in the field they chose."""
    page = get_object_or_404(Page.objects.select_related("source_file"), pk=page_id)
    sf = page.source_file
    spec = _spec()
    back = f"{reverse('file_detail', args=[sf.pk])}?page={page.number}"
    try:
        x, y, w, h = (int(float(request.POST.get(k, ""))) for k in ("x", "y", "w", "h"))
    except ValueError:
        return HttpResponseBadRequest("Bad box")
    x, y = max(0, min(x, page.width - 1)), max(0, min(y, page.height - 1))
    w, h = min(w, page.width - x), min(h, page.height - y)
    target = request.POST.get("target", "")
    if w < 5 or h < 5 or not spec:
        messages.error(request, "Draw a larger box around the value.")
        return redirect(back)
    record, key = None, ""
    if target.startswith("r") and ":" in target:
        rid, key = target[1:].split(":", 1)
        record = sf.records.filter(pk=rid if rid.isdigit() else 0).first()
    elif target.startswith("t:") and target.count(":") == 2:
        _, rkey, key = target.split(":")
        if rkey in spec.record_types:
            record = Record(source_file=sf, record_type=rkey, page=page)
    fspec = spec.field_spec(record.record_type, key) if record else None
    if not fspec:
        return HttpResponseBadRequest("Unknown field")

    cache = page_cache_dir().resolve()
    path = (cache / page.image_name).resolve()
    if cache not in path.parents or not path.is_file():
        raise Http404
    from PIL import Image

    from . import ocr

    try:
        ocr.configure(conf.get("tesseract_cmd") or "")
        with Image.open(path) as im:
            # shortcut: reads the saved preview (max 1800 px), not the full-resolution scan.
            text = ocr.read_region(im.crop((x, y, x + w, y + h)), conf.get("ocr_language") or "eng")[:500]
    except Exception:
        logger.exception("Reading a marked box failed")
        text = ""
    if not text:
        messages.error(request, "No text could be read in that box. Type the value into the field instead.")
        return redirect(back)

    value, factor = pipeline.normalize_value(fspec.type, text)
    if record.pk is None:
        record.save()
    f = record.fields.filter(key=key).first() or Field(record=record, key=key)
    f.value, f.page, f.box, f.evidence, f.extractor, f.lines = value or text, page, [x, y, w, h], text, "manual", []
    if fspec.type in ("phone", "email", "date") and factor < 1.0:
        f.status, f.confidence = Field.Status.PROPOSED, 0.3  # stays red until someone fixes it
        messages.warning(request, f"{fspec.label}: read \u201c{text}\u201d, which does not look right. Check it.")
    else:
        if not f.original_value:
            f.original_value = f.value
        f.status, f.confidence = Field.Status.CORRECTED, 1.0
        f.reviewed_by, f.reviewed_at = request.user, timezone.now()
    f.save()
    pipeline.finalize_file(sf, spec)
    audit.log(request, "value_marked", f"file {sf.pk} page {page.number} -> {record.record_type}.{key}")
    return redirect(f"{back}&field={f.pk}#field-{f.pk}")


def file_detail(request, file_id: int):
    sf = get_object_or_404(SourceFile.objects.select_related("folder", "duplicate_of"), pk=file_id)
    spec = _spec()
    pages = list(sf.pages.all())
    try:
        current = int(request.GET.get("page", "1"))
    except ValueError:
        current = 1
    current_page = next((p for p in pages if p.number == current), pages[0] if pages else None)
    groups = _groups(sf, spec)
    threshold = float(conf.get("confidence_threshold"))
    try:
        selected = int(request.GET.get("field", "0"))
    except ValueError:
        selected = 0
    ctx = {
        "sf": sf,
        "pages": pages,
        "current_page": current_page,
        "marks": _marks(groups, current_page, threshold, selected),
        "targets": _mark_targets(groups, spec),
        "groups": groups,
        "opportunities": sf.opportunities.select_related("page"),
        "threshold": threshold,
        "queue_params": request.session.get("queue_params", ""),
        "source_missing": not sf.abs_path.exists(),
    }
    sf.last_worked_at = timezone.now()
    sf.save(update_fields=["last_worked_at"])
    if request.headers.get("HX-Request") and request.GET.get("viewer"):
        return render(request, "core/_viewer.html", ctx)
    return render(request, "core/file_detail.html", ctx)


def page_image(request, page_id: int):
    page = get_object_or_404(Page, pk=page_id)
    cache = page_cache_dir().resolve()
    path = (cache / page.image_name).resolve()
    if cache not in path.parents or not path.is_file():
        raise Http404
    response = FileResponse(open(path, "rb"), content_type="image/jpeg")
    response["Cache-Control"] = "private, max-age=3600"
    return response


def field_line_image(request, field_id: int, n: int):
    """One handwritten box of a field, as the reader saw it."""
    f = get_object_or_404(Field, pk=field_id)
    if not 0 <= n < len(f.lines):
        raise Http404
    cache = page_cache_dir().resolve()
    path = (cache / str(f.lines[n].get("image", ""))).resolve()
    if cache not in path.parents or not path.is_file():
        raise Http404
    response = FileResponse(open(path, "rb"), content_type="image/png")
    response["Cache-Control"] = "private, max-age=3600"
    return response


def field_train(request, field_id: int):
    """Ask what is written in each handwritten box; save the pairs as training examples."""
    f = get_object_or_404(Field.objects.select_related("record__source_file"), pk=field_id)
    pending = [(n, line) for n, line in enumerate(f.lines) if not line.get("trained")]
    error, added = "", 0
    if request.method == "POST":
        texts = {n: request.POST.get(f"text-{n}", "").strip()[:300] for n, _ in pending}
        if not any(texts.values()):
            error = "Type what is written in at least one box."
        else:
            cache, out = page_cache_dir().resolve(), training_dir()
            for n, line in pending:
                src = (cache / str(line.get("image", ""))).resolve()
                if not texts[n] or cache not in src.parents or not src.is_file():
                    continue
                name = f"{uuid.uuid4().hex}.png"
                (out / name).write_bytes(src.read_bytes())
                TrainingExample.objects.create(image_name=name, text=texts[n], field=f, created_by=request.user)
                line["trained"] = True
                added += 1
            f.save(update_fields=["lines"])
            audit.log(request, "training_examples_added", f"{added} from field {f.pk} ({f.key})")
            pending = []
    # A corrected one-box name or address is what is written; a phone or date is stored reformatted, so not those.
    spec = _spec()
    fspec = spec.field_spec(f.record.record_type, f.key) if spec else None
    single = len(f.lines) == 1 and f.status == Field.Status.CORRECTED and (fspec is None or fspec.type in ("text", "name", "address"))
    return render(request, "core/_train.html", {"f": f, "pending": pending, "error": error, "added": added, "prefill_value": single})


@admin_required
def training_download(request):
    """All training examples as a zip: the images plus labels.csv (file_name,text)."""
    import csv
    import io
    import zipfile

    buf, rows = io.BytesIO(), io.StringIO()
    writer = csv.writer(rows)
    writer.writerow(["file_name", "text"])
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for ex in TrainingExample.objects.all():
            path = training_dir() / ex.image_name
            if path.is_file():
                zf.write(path, f"images/{ex.image_name}")
                writer.writerow([ex.image_name, ex.text])
        zf.writestr("labels.csv", rows.getvalue())
    audit.log(request, "training_set_downloaded", f"{TrainingExample.objects.count()} examples")
    response = HttpResponse(buf.getvalue(), content_type="application/zip")
    response["Content-Disposition"] = 'attachment; filename="scanledger-training-set.zip"'
    return response


@require_POST
def field_action(request, field_id: int):
    f = get_object_or_404(Field.objects.select_related("record__source_file", "page"), pk=field_id)
    sf = f.record.source_file
    action = request.POST.get("action")
    spec = _spec()
    error = ""
    if action == "approve":
        f.status = Field.Status.APPROVED
    elif action == "save":
        value = request.POST.get("value", "").strip()[:500]
        if not value:
            error = "Enter a value, or mark the field unreadable."
        else:
            fspec = spec.field_spec(f.record.record_type, f.key) if spec else None
            normalized, factor = pipeline.normalize_value(fspec.type if fspec else "text", value)
            if fspec and fspec.type in ("phone", "email", "date") and factor < 1.0:
                error = {
                    "phone": "That does not look like a phone number.",
                    "email": "That does not look like an email address.",
                    "date": "Use a date like 2024-03-15.",
                }[fspec.type]
            else:
                f.status = Field.Status.APPROVED if normalized == f.value else Field.Status.CORRECTED
                f.value = normalized
    elif action == "unreadable":
        f.status = Field.Status.UNREADABLE
    elif action == "defer":
        f.status = Field.Status.DEFERRED
    else:
        return HttpResponseBadRequest("Unknown action")
    if not error:
        f.reviewed_by = request.user
        f.reviewed_at = timezone.now()
        f.save()
        if spec:
            pipeline.finalize_file(sf, spec)
        sf.refresh_from_db()
    fspec = spec.field_spec(f.record.record_type, f.key) if spec else None
    ctx = {
        "item": {"field": f, "label": fspec.label if fspec else f.key, "type": fspec.type if fspec else "text"},
        "sf": sf,
        "error": error,
        "typed": request.POST.get("value", ""),
        "threshold": float(conf.get("confidence_threshold")),
        "oob": True,
        "opportunities": sf.opportunities.select_related("page"),
    }
    response = render(request, "core/_field.html", ctx)
    if error:
        response.status_code = 200
    return response


@require_POST
def file_flags(request, file_id: int):
    sf = get_object_or_404(SourceFile, pk=file_id)
    sf.do_not_call = request.POST.get("do_not_call") == "on"
    sf.opted_out_at = date.today() if sf.do_not_call else None
    sf.save(update_fields=["do_not_call", "opted_out_at"])
    audit.log(request, "do_not_call", f"{sf.rel_path} -> {sf.do_not_call}")
    messages.success(request, "Do not call " + ("set." if sf.do_not_call else "removed."))
    return redirect("file_detail", file_id=sf.pk)


@require_POST
def file_reread(request, file_id: int):
    """Read a changed file again on purpose; this replaces its reviewed values."""
    sf = get_object_or_404(SourceFile.objects.select_related("folder"), pk=file_id)
    sf.status = SourceFile.Status.NEW
    sf.save(update_fields=["status"])
    run = ExtractionRun.objects.create(
        folder=sf.folder, subpath=sf.rel_path, mode=ExtractionRun.Mode.RULES, started_by=request.user
    )
    audit.log(request, "file_reread", sf.rel_path)
    worker.kick()
    return redirect("run_detail", run_id=run.pk)


def next_file(request, file_id: int):
    """Open the next file in the remembered queue order, or go back to the queue."""
    from django.http import QueryDict

    params = QueryDict(request.session.get("queue_params", ""))
    request.GET = params
    _key, _q, qs = _queue_qs(request)
    current = get_object_or_404(SourceFile, pk=file_id)
    nxt = qs.filter(rel_path__gt=current.rel_path).exclude(pk=file_id).first()
    if nxt:
        return redirect("file_detail", file_id=nxt.pk)
    messages.info(request, "No more files match the queue filter.")
    return redirect(reverse("queue") + ("?" + params.urlencode() if params else ""))


# --- Import and runs ---------------------------------------------------------------

def import_view(request):
    folder_form = FolderForm(prefix="folder")
    run_form = RunForm(prefix="run", initial={"mode": conf.get("extraction_mode")})
    upload_form = UploadForm(prefix="upload")
    if request.method == "POST":
        if "folder-path" in request.POST:
            if not is_admin(request.user):
                messages.error(request, "Only an administrator can add folders.")
                return redirect("import")
            folder_form = FolderForm(request.POST, prefix="folder")
            if folder_form.is_valid():
                folder, created = SourceFolder.objects.get_or_create(
                    path=folder_form.cleaned_data["path"], defaults={"label": folder_form.cleaned_data["label"]}
                )
                audit.log(request, "folder_added", folder.path)
                messages.success(request, "Folder added. scanledger only reads it; it never changes your files.")
                return redirect("import")
        elif "run-folder" in request.POST:
            run_form = RunForm(request.POST, prefix="run")
            if run_form.is_valid():
                mode = run_form.cleaned_data["mode"]
                if mode == ExtractionRun.Mode.HYBRID and not is_admin(request.user):
                    messages.error(request, "Only an administrator can start a Hybrid run, because it can spend money.")
                elif mode == ExtractionRun.Mode.HYBRID and not secrets_store.get_api_key():
                    messages.error(request, "Hybrid needs a cloud API key. Add one in Settings, or choose Rules only.")
                else:
                    run = ExtractionRun.objects.create(
                        folder=run_form.cleaned_data["folder"],
                        subpath=run_form.cleaned_data["subpath"],
                        mode=mode,
                        started_by=request.user,
                        cost_cap=Decimal(str(conf.get("cost_cap_per_run"))),
                        cloud_model=conf.get("cloud_model") if mode == ExtractionRun.Mode.HYBRID else "",
                    )
                    audit.log(request, "run_started", f"run={run.pk} {run.folder.path} / {run.subpath} mode={mode}")
                    worker.kick()
                    return redirect("run_detail", run_id=run.pk)
        elif "upload-files" in request.FILES or request.FILES:
            files = request.FILES.getlist("upload-files")
            saved = _save_uploads(files)
            if saved:
                audit.log(request, "upload", f"{saved} file(s)")
                messages.success(request, f"{saved} file(s) added to the Uploads folder. Start a run to read them.")
            else:
                messages.error(request, "No supported files were uploaded (TIFF, JPG, PNG or PDF).")
            return redirect("import")
    return render(
        request,
        "core/import.html",
        {
            "folder_form": folder_form,
            "run_form": run_form,
            "upload_form": upload_form,
            "folders": SourceFolder.objects.annotate(n=Count("files")),
            "runs": ExtractionRun.objects.select_related("folder")[:15],
        },
    )


MAX_UPLOAD_BYTES = 500 * 1024 * 1024


def _save_uploads(files) -> int:
    root = data_dir() / "uploads"
    batch = root / timezone.now().strftime("%Y-%m-%d")
    saved = 0
    for upload in files[:200]:
        name = Path(upload.name).name
        if not documents.is_supported(Path(name)) or upload.size > MAX_UPLOAD_BYTES:
            continue
        batch.mkdir(parents=True, exist_ok=True)
        dest = batch / f"{uuid.uuid4().hex[:8]}_{name}"
        with open(dest, "wb") as out:
            for chunk in upload.chunks():
                out.write(chunk)
        saved += 1
    if saved:
        SourceFolder.objects.get_or_create(path=str(root.resolve()), defaults={"label": "Uploads"})
    return saved


def run_detail(request, run_id: int):
    run = get_object_or_404(ExtractionRun.objects.select_related("folder"), pk=run_id)
    if run.is_active:
        worker.ensure_started()
    template = "core/_run_status.html" if request.headers.get("HX-Request") else "core/run_detail.html"
    return render(request, template, {"run": run})


@admin_required
@require_POST
def run_approve(request, run_id: int):
    run = get_object_or_404(ExtractionRun, pk=run_id, status=ExtractionRun.Status.AWAITING_APPROVAL)
    try:
        cap = Decimal(request.POST.get("cost_cap", ""))
    except ArithmeticError:
        cap = run.cost_cap
    # The cap from Settings is the ceiling: approving can only lower it.
    if cap.is_finite():
        run.cost_cap = max(Decimal("0"), min(cap, run.cost_cap))
    run.status = ExtractionRun.Status.CLOUD
    run.save(update_fields=["cost_cap", "status"])
    audit.log(request, "cloud_approved", f"run={run.pk} est=${run.estimated_cost} cap=${run.cost_cap}")
    worker.kick()
    return redirect("run_detail", run_id=run.pk)


@require_POST
def run_cancel(request, run_id: int):
    run = get_object_or_404(ExtractionRun, pk=run_id)
    if run.status == ExtractionRun.Status.AWAITING_APPROVAL:
        run.status = ExtractionRun.Status.DONE
        run.message = "Cloud step skipped. Rules results are kept."
        run.finished_at = timezone.now()
        run.save()
    elif run.is_active:
        run.cancel_requested = True
        run.save(update_fields=["cancel_requested"])
    audit.log(request, "run_cancelled", f"run={run.pk}")
    return redirect("run_detail", run_id=run.pk)


# --- Export ---------------------------------------------------------------------------

def export_view(request):
    form = ExportForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        spec = _spec()
        if spec is None:
            messages.error(request, "No template is set up.")
            return redirect("export")
        folder = form.cleaned_data["folder"]
        opts = exporter.ExportOptions(
            include_do_not_call=form.cleaned_data["include_do_not_call"],
            only_with_opportunities=form.cleaned_data["only_with_opportunities"],
            folder_id=folder.pk if folder else None,
            subpath=form.cleaned_data["subpath"].strip(),
        )
        content, n = exporter.build_workbook(spec, opts)
        audit.log(
            request,
            "export",
            f"rows={n} folder={folder.path if folder else 'all'} sub={opts.subpath} dnc={opts.include_do_not_call}",
        )
        filename = f"scanledger-call-list-{timezone.localdate().isoformat()}.xlsx"
        response = HttpResponse(
            content, content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response
    return render(
        request,
        "core/export.html",
        {"form": form, "dnc_warning": exporter.DNC_WARNING, "ready": SourceFile.objects.filter(status=SourceFile.Status.EXTRACTED).count()},
    )


def ignored_view(request):
    """Pages left out of extraction (supplier slips, ignored forms such as handwritten invoices)."""
    pages = Page.objects.exclude(skip_reason="").select_related("source_file").order_by("source_file__rel_path", "index")
    return render(request, "core/ignored.html", {"page": Paginator(pages, 200).get_page(request.GET.get("p"))})


# --- Templates (admin) -----------------------------------------------------------------

@admin_required
def templates_view(request):
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "activate":
            tpl = get_object_or_404(Template, pk=request.POST.get("template_id"))
            Template.objects.update(is_active=False)
            tpl.is_active = True
            tpl.save(update_fields=["is_active", "updated_at"])  # files read with another template get re-read
            audit.log(request, "template_activated", tpl.name)
            messages.success(request, f"'{tpl.name}' is now the active template. New runs will use it.")
        elif action == "add_sample" and request.POST.get("sample") in SAMPLES:
            slug = request.POST["sample"]
            text = sample_text(slug)
            new_slug = f"{slug}-{uuid.uuid4().hex[:6]}"
            Template.objects.create(name=f"{parse(text).name} (copy)", slug=new_slug, yaml_text=text)
            audit.log(request, "template_added", new_slug)
            messages.success(request, "Copy created. Edit it to match your paperwork.")
        return redirect("templates")
    return render(request, "core/templates.html", {"templates": Template.objects.all(), "samples": SAMPLES})


@admin_required
def template_edit(request, template_id: int):
    tpl = get_object_or_404(Template, pk=template_id)
    form = TemplateForm(request.POST or None, initial={"yaml_text": tpl.yaml_text})
    errors: list[str] = []
    if request.method == "POST" and form.is_valid():
        text = form.cleaned_data["yaml_text"].replace("\r\n", "\n")
        try:
            spec = parse(text)
        except TemplateError as exc:
            errors = exc.errors
        else:
            tpl.yaml_text = text
            tpl.name = spec.name
            tpl.edited = True
            tpl.save()
            audit.log(request, "template_saved", tpl.name)
            messages.success(request, "Template saved. Re-run extraction to apply field changes; opportunities update on the next review.")
            return redirect("templates")
    return render(request, "core/template_edit.html", {"tpl": tpl, "form": form, "errors": errors})


# --- Settings (admin) --------------------------------------------------------------------

@admin_required
def settings_view(request):
    model = conf.get("cloud_model")
    p_in, p_out = conf.price(model)
    initial = {
        "extraction_mode": conf.get("extraction_mode"),
        "cloud_model": model,
        "cost_cap_per_run": conf.get("cost_cap_per_run"),
        "confidence_threshold": conf.get("confidence_threshold"),
        "price_input": p_in,
        "price_output": p_out,
        "tesseract_cmd": conf.get("tesseract_cmd"),
        "own_details": conf.get("own_details"),
    }
    form = SettingsForm(None if request.POST.get("action") else request.POST or None, initial=initial, prefix="s")
    key_form = ApiKeyForm(prefix="k")
    token_form = UpdateTokenForm(prefix="u")
    update = None
    if request.method == "POST":
        if request.POST.get("action") == "save_key":
            key_form = ApiKeyForm(request.POST, prefix="k")
            if key_form.is_valid():
                if secrets_store.set_api_key(key_form.cleaned_data["api_key"]):
                    audit.log(request, "api_key_saved", "stored in the system credential store")
                    messages.success(request, "API key saved in Windows Credential Manager.")
                else:
                    messages.error(request, "No secure credential store is available on this computer; the key was not saved.")
                return redirect("settings")
        elif request.POST.get("action") == "delete_key":
            secrets_store.delete_api_key()
            audit.log(request, "api_key_removed")
            messages.success(request, "API key removed.")
            return redirect("settings")
        elif request.POST.get("action") == "save_update_token":
            token_form = UpdateTokenForm(request.POST, prefix="u")
            if token_form.is_valid():
                if secrets_store.set_api_key(token_form.cleaned_data["token"], secrets_store.UPDATE_ACCOUNT):
                    audit.log(request, "update_token_saved", "stored in the system credential store")
                    messages.success(request, "Update token saved in Windows Credential Manager.")
                else:
                    messages.error(request, "No secure credential store is available on this computer; the token was not saved.")
                return redirect("settings")
        elif request.POST.get("action") == "delete_update_token":
            secrets_store.delete_api_key(secrets_store.UPDATE_ACCOUNT)
            audit.log(request, "update_token_removed")
            messages.success(request, "Update token removed.")
            return redirect("settings")
        elif request.POST.get("action") in ("check_update", "install_update"):
            try:
                release = updater.latest_release()
                if not updater.is_newer(release.version, updater.current_version()):
                    messages.success(request, f"scanledger is up to date (latest release {release.version}).")
                elif request.POST.get("action") == "check_update":
                    update = release
                else:
                    path = updater.download(release)
                    audit.log(request, "update_installed", f"{updater.current_version()} -> {release.version}")
                    updater.run_installer_and_quit(path)
                    return render(request, "core/updating.html", {"version": release.version})
            except updater.UpdateError as exc:
                messages.error(request, str(exc))
        elif form.is_valid():
            d = form.cleaned_data
            conf.set("extraction_mode", d["extraction_mode"])
            conf.set("cloud_model", d["cloud_model"])
            conf.set("cost_cap_per_run", float(d["cost_cap_per_run"]))
            conf.set("confidence_threshold", float(d["confidence_threshold"]))
            conf.set("tesseract_cmd", d["tesseract_cmd"].strip())
            conf.set("own_details", d["own_details"].strip())
            pin = dict(conf.get("price_input_per_mtok"))
            pout = dict(conf.get("price_output_per_mtok"))
            pin[d["cloud_model"]] = float(d["price_input"])
            pout[d["cloud_model"]] = float(d["price_output"])
            conf.set("price_input_per_mtok", pin)
            conf.set("price_output_per_mtok", pout)
            audit.log(request, "settings_saved", f"mode={d['extraction_mode']} model={d['cloud_model']} cap={d['cost_cap_per_run']}")
            messages.success(request, "Settings saved.")
            return redirect("settings")
    return render(
        request,
        "core/settings.html",
        {
            "form": form,
            "key_form": key_form,
            "masked_key": secrets_store.masked(),
            "store_available": secrets_store.store_available(),
            "bitlocker": bitlocker_status(),
            "training_count": TrainingExample.objects.count(),
            "training_folder": training_dir(),
            "token_form": token_form,
            "masked_token": secrets_store.masked(secrets_store.UPDATE_ACCOUNT),
            "version": updater.current_version(),
            "update": update,
        },
    )


@admin_required
def audit_view(request):
    page = Paginator(AuditLog.objects.all(), 100).get_page(request.GET.get("page"))
    return render(request, "core/audit.html", {"page": page})
