"""Assemblies routes: list/view assemblies, edit BOM lines, and import a CSV BOM."""

from __future__ import annotations

import json
import re
import sqlite3
import uuid
from pathlib import Path

from fastapi import APIRouter, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from partpilot.devmgmt import DevmgmtConfig

from ...core.deps import require_role, require_user
from ..catalog import devmgmt_outbox, devmgmt_repo, lifecycle, versions as catalog_versions
from ..purchasing.service import resolve_bom_file
from . import export_xlsx, repo
from .import_bom import apply_import_plan, build_import_plan

router = APIRouter(prefix="/assemblies")

# Roles allowed to edit a BOM (same as catalog writes).
ASSEMBLY_WRITE_ROLES = frozenset({"admin", "purchasing"})
# Deleting a (retired) assembly is irreversible: admin only.
ASSEMBLY_DELETE_ROLES = frozenset({"admin"})

# The three ways a component's factory firmware is written on the board (docs §5.2).
UPDATE_METHODS = ("ota_via_mcu", "local_serial", "local_usb")


def _num(v) -> float | None:
    try:
        return float(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _int(v) -> int | None:
    try:
        return int(float(v)) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


@router.get("", response_class=HTMLResponse)
def assemblies_list(request: Request, q: str | None = None, retired: bool = False):
    user = require_user(request)
    db = request.app.state.database
    templates = request.app.state.templates
    search = (q or "").strip() or None
    return templates.TemplateResponse(
        request,
        "assemblies_list.html",
        {
            "assemblies": repo.list_assemblies(db, search, include_retired=retired),
            "summary": repo.summary(db),
            "q": search or "",
            "retired": retired,
            "can_edit": user.role in ASSEMBLY_WRITE_ROLES,
        },
    )


def _parse_assembly(form) -> dict:
    return {
        "part_no": (form.get("part_no") or "").strip(),
        "value": (form.get("value") or "").strip() or None,
        "rev": (form.get("rev") or "").strip() or None,
        "category": (form.get("category") or "").strip().upper() or None,
        "description": (form.get("description") or "").strip() or None,
        "default_build_days": _int(form.get("default_build_days")),
    }


def _render_assembly_form(request, *, action, heading, submit_label, back_url, values,
                          hint=None, error=None, status=200, created_parts=None,
                          created_docs=None, show_bom_import=False):
    # show_bom_import: the New assembly page offers admins the Setup "Import parts from BOM" tool,
    # which can also create the assembly from the imported file; the edit form does not.
    return request.app.state.templates.TemplateResponse(
        request, "assembly_form.html",
        {"action": action, "heading": heading, "submit_label": submit_label,
         "back_url": back_url, "values": values or {}, "hint": hint, "error": error,
         "created_parts": created_parts or [], "created_docs": created_docs or [],
         "show_bom_import": show_bom_import},
        status_code=status,
    )


@router.get("/new", response_class=HTMLResponse)
def new_assembly_form(request: Request, part_no: str | None = None, desc: str | None = None,
                      created: str | None = None, docs: str | None = None):
    require_role(request, ASSEMBLY_WRITE_ROLES)
    # part_no / desc may be prefilled when returning from an Article Register allocator; `created`
    # carries the stub-part codes the from-template flow just made (added to the BOM), and `docs` the
    # document codes it made (shown for reference — documents are deliverables, not BOM lines).
    db = request.app.state.database
    values = {}
    if (part_no or "").strip():
        values["part_no"] = part_no.strip()
    if (desc or "").strip():
        values["value"] = desc.strip()
    created_parts = []
    if created:
        from ..catalog import repo as catalog_repo
        codes = [c.strip() for c in created.split(",") if c.strip()]
        for code in codes:
            created_parts.append(catalog_repo.find_part_by_part_no(db, code) or {"part_no": code})
        # Carried through the form so they're added to this assembly's BOM once it's created.
        values["bom_parts"] = ",".join(codes)
    created_docs = []
    if docs:
        from ..documents import repo as documents_repo
        for code in [c.strip() for c in docs.split(",") if c.strip()]:
            created_docs.append(documents_repo.document_for_code(db, code) or {"code": code})
    return _render_assembly_form(
        request, action="/assemblies/new", heading="New assembly", show_bom_import=True,
        submit_label="Create assembly", back_url="/assemblies", values=values,
        hint="After creating, add components to its BOM from the assembly page.",
        created_parts=created_parts, created_docs=created_docs,
    )


@router.post("/new", response_class=HTMLResponse)
async def create_assembly(request: Request):
    require_role(request, ASSEMBLY_WRITE_ROLES)
    form = await request.form()
    part = _parse_assembly(form)
    if not part["part_no"]:
        return _render_assembly_form(
            request, action="/assemblies/new", heading="New assembly", show_bom_import=True,
            submit_label="Create assembly", back_url="/assemblies", values=dict(form),
            error="Part number is required.", status=400,
        )
    db = request.app.state.database
    new_id = repo.create_assembly(db, part)
    _add_family_parts_to_bom(db, new_id, form.get("bom_parts"))
    return RedirectResponse(f"/assemblies/{new_id}", status_code=303)


def _add_family_parts_to_bom(db, parent_id: int, codes_csv: str | None) -> None:
    """Add the template-created family parts (carried as a hidden CSV of part numbers) to the new
    assembly's BOM at qty 1. Missing codes and self-references are skipped so a stale field can never
    break assembly creation; the user tunes quantities/refdes afterwards on the BOM page."""
    from ..catalog import repo as catalog_repo
    for code in (c.strip() for c in (codes_csv or "").split(",") if c.strip()):
        child = catalog_repo.find_part_by_part_no(db, code)
        if not child or child["id"] == parent_id:
            continue
        try:
            repo.add_bom_line(db, parent_id, child["id"], 1, None)
        except ValueError:
            pass


@router.get("/{part_id}/edit", response_class=HTMLResponse)
def edit_assembly_form(request: Request, part_id: int):
    require_role(request, ASSEMBLY_WRITE_ROLES)
    a = repo.get_assembly(request.app.state.database, part_id)
    if a is None:
        return request.app.state.templates.TemplateResponse(
            request, "error.html", {"message": "Assembly not found."}, status_code=404)
    return _render_assembly_form(
        request, action=f"/assemblies/{part_id}/edit", heading=f"Edit — {a['part_no']}",
        submit_label="Save changes", back_url=f"/assemblies/{part_id}", values=a,
    )


@router.post("/{part_id}/edit", response_class=HTMLResponse)
async def update_assembly_route(request: Request, part_id: int):
    require_role(request, ASSEMBLY_WRITE_ROLES)
    db = request.app.state.database
    if repo.get_assembly(db, part_id) is None:
        return request.app.state.templates.TemplateResponse(
            request, "error.html", {"message": "Assembly not found."}, status_code=404)
    form = await request.form()
    part = _parse_assembly(form)
    if not part["part_no"]:
        return _render_assembly_form(
            request, action=f"/assemblies/{part_id}/edit", heading="Edit assembly",
            submit_label="Save changes", back_url=f"/assemblies/{part_id}", values=dict(form),
            error="Part number is required.", status=400,
        )
    repo.update_assembly(db, part_id, part)
    return RedirectResponse(f"/assemblies/{part_id}", status_code=303)


def _pricing_view(assembly: dict) -> dict:
    """Flatten an assembly's computed pricing into a plain snapshot (per-line keyed by bom-line id)
    that survives a later cost-tier refresh — so a pre-refresh copy can be shown next to the live one."""
    return {
        "build_qty": assembly["build_qty"],
        "total_cost": assembly["total_cost"],
        "loaded_total": assembly["loaded_total"],
        "lines": {ln["id"]: {"unit_cost": ln["unit_cost"], "loaded_unit": ln["loaded_unit"],
                             "line_cost": ln["line_cost"], "loaded_line": ln["loaded_line"],
                             "exclude": ln["exclude_from_bom_cost"]}
                  for ln in assembly["lines"]},
    }


# An internal family code: PREFIX-NNNNN-suffix. The NNNNN is the running number that ties an
# assembly to its documents (and other family members) — the "product" grouping.
_FAMILY_CODE_RE = re.compile(r"^\d{2}-(\d{5})-\d+$")


def _family_no(part_no: str | None) -> int | None:
    """The Article Register running number embedded in an internal code (PREFIX-NNNNN-suffix), or None
    for a part number that isn't an internal family code."""
    m = _FAMILY_CODE_RE.match((part_no or "").strip())
    return int(m.group(1)) if m else None


def _family_documents(db, running_no: int | None) -> list[dict]:
    """Documents that share this assembly's Article Register running number — i.e. belong to the same
    product. Zero-cost deliverables, shown alongside the BOM but never part of it. Guarded so
    assemblies keeps working if the Documents feature isn't installed."""
    if running_no is None:
        return []
    try:
        from ..documents import repo as documents_repo
        return [d for d in documents_repo.family_documents(db, running_no) if not d.get("retired")]
    except Exception:
        return []


def _render_detail(request: Request, part_id: int, user, error: str | None = None, status: int = 200,
                   build_qty: int = 1, pricing: dict | None = None, refreshed: dict | None = None,
                   notice: str | None = None):
    db = request.app.state.database
    templates = request.app.state.templates
    assembly = repo.get_assembly(db, part_id, build_qty)
    if assembly is None:
        return templates.TemplateResponse(
            request, "error.html", {"message": "Assembly not found."}, status_code=404
        )
    if pricing is None:
        pricing = _pricing_view(assembly)     # normal GET: the current pricing at this volume
    can_edit = user.role in ASSEMBLY_WRITE_ROLES
    # devmgmt publish panel: the product (if any) linked to this assembly + its sync state.
    product = devmgmt_repo.product_for_assembly(db, part_id)
    sync = None
    if product and product.get("variant"):
        sync = devmgmt_outbox.status_for(db, "variant", product["variant"]["ref"])
    return templates.TemplateResponse(
        request,
        "assembly_detail.html",
        {
            "a": assembly,                    # structure (lines, used_in, head)
            "pricing": pricing,               # material/loaded/quote for the main cards + rows
            # A second, refreshed pricing snapshot — shown as an extra set of cards for comparison.
            # None on a normal GET; set only after "Refresh prices & estimate".
            "refreshed": refreshed,
            "can_edit": can_edit,
            "can_delete": user.role in ASSEMBLY_DELETE_ROLES,
            "parts": repo.parts_for_picker(db, part_id) if can_edit else [],
            "error": error,
            "notice": notice,
            "product": product,
            "sync": sync,
            "devmgmt_configured": DevmgmtConfig.from_env() is not None,
            # Zero-cost documents sharing this product's article-register family (drawings, specs,
            # software) — collected under the product, shown as a panel, never in the BOM total.
            "family_no": _family_no(assembly.get("part_no")),
            "documents": _family_documents(db, _family_no(assembly.get("part_no"))),
            # Versions of this assembly (same number, distinct rows). Panel is shared with catalog;
            # version_base prefixes the panel's form actions / links so they hit the assemblies routes.
            "versions": catalog_versions.list_versions(
                db, assembly.get("version_group_id") or part_id),
            "version_base": "/assemblies",
        },
        status_code=status,
    )


@router.get("/{part_id}", response_class=HTMLResponse)
def assembly_detail(request: Request, part_id: int, build_qty: int | None = None):
    """Assembly detail. ``?build_qty=N`` re-prices the existing material/loaded/quote figures in place
    at that build volume, from stored prices — no distributor query (that's the Refresh button)."""
    user = require_user(request)
    return _render_detail(request, part_id, user, build_qty=max(1, build_qty or 1))


@router.post("/{part_id}/estimate", response_class=HTMLResponse)
async def estimate(request: Request, part_id: int):
    """Refresh distributor cost tiers for the BOM components we'd have to buy at the given build
    volume (in-stock ones are left alone), then re-render: the existing cards keep the pre-refresh
    prices and a second set of cards shows the refreshed prices, so the two can be compared. Queries
    the network off the event loop; does not touch parts.unit_cost."""
    user = require_role(request, ASSEMBLY_WRITE_ROLES)
    db = request.app.state.database
    if repo.get_assembly(db, part_id) is None:
        return request.app.state.templates.TemplateResponse(
            request, "error.html", {"message": "Assembly not found."}, status_code=404)
    form = await request.form()
    build_qty = max(1, _int(form.get("build_qty")) or 1)
    # Snapshot the current (pre-refresh) pricing, refresh the cost tiers, then snapshot again. The
    # existing cards show `before`; the extra cards show `after` (the refreshed quote).
    before = await run_in_threadpool(repo.get_assembly, db, part_id, build_qty)
    pricing = _pricing_view(before)
    result = await run_in_threadpool(repo.refresh_bom_for_estimate, db, part_id, build_qty)
    after = await run_in_threadpool(repo.get_assembly, db, part_id, build_qty)
    refreshed = _pricing_view(after)

    bits = []
    if result["refreshed"]:
        bits.append("Refreshed — " + "; ".join(result["refreshed"]))
    if result["in_stock"]:
        bits.append("In stock, kept — " + "; ".join(result["in_stock"]))
    if result["skipped"]:
        bits.append("Skipped — " + "; ".join(result["skipped"]))
    if result["errors"]:
        bits.append("Errors — " + "; ".join(result["errors"]))
    notice = " • ".join(bits) or "No distributor components to refresh."
    return _render_detail(request, part_id, user, build_qty=build_qty, pricing=pricing,
                          refreshed=refreshed, notice=notice)


@router.get("/{part_id}/export.xlsx")
def export_assembly_xlsx(request: Request, part_id: int, build_qty: int = 1):
    """Download the whole product BOM as an Excel workbook (for customer cost/volume talks).

    ``build_qty`` sets the manufacturing volume that selects each component's cost/loaded price tier."""
    require_user(request)
    from functools import partial

    from ..catalog import cost_refresh
    from ..setup import repo as setup_repo

    db = request.app.state.database
    build_qty = max(1, build_qty)
    markup = setup_repo.get_default_markup(db)
    # Parts without a manufacturer of their own are identified live via their default distributor.
    lookup = partial(cost_refresh.fetch_offer_identity, cost_refresh.build_clients())
    assembly = repo.get_assembly_for_export(db, part_id, build_qty=build_qty, default_markup=markup,
                                            identity_lookup=lookup)
    if assembly is None:
        return HTMLResponse("Assembly not found.", status_code=404)
    data = export_xlsx.workbook_bytes(assembly)
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", assembly["part_no"] or f"assembly_{part_id}").strip("_")
    filename = f"{safe or f'assembly_{part_id}'}_BOM.xlsx"
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/{part_id}/lines/add", response_class=HTMLResponse)
async def add_line(request: Request, part_id: int):
    user = require_role(request, ASSEMBLY_WRITE_ROLES)
    form = await request.form()
    child_id = _int(form.get("child_id"))
    qty_per = _num(form.get("qty_per")) or 1
    refdes = (form.get("refdes") or "").strip() or None
    if not child_id:
        return _render_detail(request, part_id, user, error="Choose a component to add.", status=400)
    try:
        repo.add_bom_line(request.app.state.database, part_id, child_id, qty_per, refdes)
    except ValueError as exc:
        return _render_detail(request, part_id, user, error=str(exc), status=400)
    return RedirectResponse(f"/assemblies/{part_id}", status_code=303)


@router.post("/{part_id}/lines/{line_id}/edit")
async def edit_line(request: Request, part_id: int, line_id: int):
    user = require_role(request, ASSEMBLY_WRITE_ROLES)
    form = await request.form()
    qty_per = _num(form.get("qty_per"))
    refdes = (form.get("refdes") or "").strip() or None
    if qty_per is None or qty_per <= 0:
        return _render_detail(request, part_id, user,
                              error="Quantity must be greater than zero.", status=400)
    repo.update_bom_line(request.app.state.database, part_id, line_id, qty_per, refdes)
    return RedirectResponse(f"/assemblies/{part_id}", status_code=303)


@router.post("/{part_id}/lines/{line_id}/delete")
def delete_line(request: Request, part_id: int, line_id: int):
    require_role(request, ASSEMBLY_WRITE_ROLES)
    repo.delete_bom_line(request.app.state.database, part_id, line_id)
    return RedirectResponse(f"/assemblies/{part_id}", status_code=303)


# ---- versioning (a version IS a parts row; the write flows live in catalog.versions) ----

@router.post("/{part_id}/versions/new")
async def new_version(request: Request, part_id: int):
    """Clone this assembly into a new draft version (BOM copied) and open it for editing."""
    require_role(request, ASSEMBLY_WRITE_ROLES)
    db = request.app.state.database
    if repo.get_assembly(db, part_id) is None:
        return request.app.state.templates.TemplateResponse(
            request, "error.html", {"message": "Assembly not found."}, status_code=404)
    form = await request.form()
    rev = (form.get("rev") or "").strip()
    new_id = catalog_versions.create_version(db, part_id, rev=rev)
    return RedirectResponse(f"/assemblies/{new_id}/edit", status_code=303)


@router.post("/{part_id}/versions/release")
def release_version(request: Request, part_id: int):
    """Make this version the current released one; the previous release becomes superseded."""
    require_role(request, ASSEMBLY_WRITE_ROLES)
    db = request.app.state.database
    if repo.get_assembly(db, part_id) is None:
        return request.app.state.templates.TemplateResponse(
            request, "error.html", {"message": "Assembly not found."}, status_code=404)
    catalog_versions.release_version(db, part_id)
    return RedirectResponse(f"/assemblies/{part_id}", status_code=303)


@router.post("/{part_id}/convert-to-component")
def convert_to_component(request: Request, part_id: int):
    user = require_role(request, ASSEMBLY_WRITE_ROLES)
    try:
        repo.convert_to_component(request.app.state.database, part_id)
    except ValueError as exc:
        return _render_detail(request, part_id, user, error=str(exc), status=400)
    # It's now a component — its home is the catalog.
    return RedirectResponse(f"/catalog/{part_id}", status_code=303)


# ---- lifecycle: retire → (admin) delete (shared catalog machinery, assembly-page redirects) ----

@router.post("/{part_id}/retire")
def retire(request: Request, part_id: int):
    user = require_role(request, ASSEMBLY_WRITE_ROLES)
    try:
        lifecycle.retire_part(request.app.state.database, part_id)
    except ValueError as exc:
        return _render_detail(request, part_id, user, error=str(exc), status=400)
    return RedirectResponse(f"/assemblies/{part_id}", status_code=303)


@router.post("/{part_id}/unretire")
def unretire(request: Request, part_id: int):
    user = require_role(request, ASSEMBLY_WRITE_ROLES)
    try:
        lifecycle.unretire_part(request.app.state.database, part_id)
    except ValueError as exc:
        return _render_detail(request, part_id, user, error=str(exc), status=400)
    return RedirectResponse(f"/assemblies/{part_id}", status_code=303)


@router.post("/{part_id}/delete")
def delete(request: Request, part_id: int):
    user = require_role(request, ASSEMBLY_DELETE_ROLES)
    try:
        lifecycle.delete_part(request.app.state.database, part_id)
    except ValueError as exc:
        return _render_detail(request, part_id, user, error=str(exc), status=400)
    return RedirectResponse("/assemblies", status_code=303)


# ---- import a CSV BOM (reuses the purchasing tool's resolution) ----

@router.get("/{part_id}/import", response_class=HTMLResponse)
def import_form(request: Request, part_id: int):
    require_role(request, ASSEMBLY_WRITE_ROLES)
    db = request.app.state.database
    templates = request.app.state.templates
    a = repo.get_assembly(db, part_id)
    if a is None:
        return templates.TemplateResponse(
            request, "error.html", {"message": "Assembly not found."}, status_code=404)
    from ..catalog import repo as catalog_repo   # late import: catalog imports this feature's helpers
    return templates.TemplateResponse(
        request, "assembly_import.html",
        {"a": a, "error": None, "shelves": catalog_repo.locations(db),
         "shelf_selected": catalog_repo.default_shelf_id(db)})


@router.post("/{part_id}/import", response_class=HTMLResponse)
async def import_resolve(request: Request, part_id: int):
    require_role(request, ASSEMBLY_WRITE_ROLES)
    db = request.app.state.database
    templates = request.app.state.templates
    jobs_dir: Path = request.app.state.jobs_dir
    a = repo.get_assembly(db, part_id)
    if a is None:
        return templates.TemplateResponse(
            request, "error.html", {"message": "Assembly not found."}, status_code=404)

    from ..catalog import repo as catalog_repo   # late import: catalog imports this feature's helpers
    form = await request.form()
    upload = form.get("file")
    shelf_ctx = {"shelves": catalog_repo.locations(db), "shelf_selected": catalog_repo.default_shelf_id(db)}
    if not upload or not getattr(upload, "filename", ""):
        return templates.TemplateResponse(
            request, "assembly_import.html", {"a": a, "error": "Choose a CSV BOM file.", **shelf_ctx},
            status_code=400)
    try:
        check_stock, stock_location_id = catalog_repo.parse_stock_shelf(db, form.get("stock_shelf"))
    except ValueError as exc:
        return templates.TemplateResponse(
            request, "assembly_import.html", {"a": a, "error": str(exc), **shelf_ctx}, status_code=400)

    job_id = uuid.uuid4().hex
    bom_path = jobs_dir / f"asmimp-{job_id}-{Path(upload.filename).name}"
    bom_path.write_bytes(await upload.read())
    try:
        run = await run_in_threadpool(
            resolve_bom_file, bom_path, build_qty=1, database=request.app.state.database,
            check_stock=check_stock, stock_location_id=stock_location_id)
    except Exception as exc:  # missing creds, bad file, etc.
        return templates.TemplateResponse(
            request, "assembly_import.html", {"a": a, "error": f"Resolve failed: {exc}", **shelf_ctx},
            status_code=500)
    finally:
        bom_path.unlink(missing_ok=True)

    plan = build_import_plan(db, run, stock_location_id)
    (jobs_dir / f"asmplan-{job_id}.json").write_text(json.dumps(plan))
    return templates.TemplateResponse(
        request, "assembly_import_review.html",
        {"a": a, "plan": plan, "job_id": job_id, "warnings": run.warnings,
         "source": Path(upload.filename).name, "stock_shelf": run.stock_shelf},
    )


@router.post("/{part_id}/import/apply")
async def import_apply(request: Request, part_id: int):
    require_role(request, ASSEMBLY_WRITE_ROLES)
    db = request.app.state.database
    jobs_dir: Path = request.app.state.jobs_dir
    form = await request.form()
    job_id = (form.get("job_id") or "").strip()
    accepted = {int(v) for v in form.getlist("accept") if str(v).isdigit()}

    result = None
    if re.fullmatch(r"[0-9a-f]+", job_id):  # guard against path traversal
        plan_path = jobs_dir / f"asmplan-{job_id}.json"
        if plan_path.exists():
            result = apply_import_plan(db, part_id, json.loads(plan_path.read_text()), accepted)
            plan_path.unlink(missing_ok=True)

    # Nothing imported, or nothing needs a closer look -> straight back to the assembly. Lines left
    # out because they match a retired part are always shown: the BOM is missing them.
    if result is None or not (result.get("review") or result.get("retired")):
        return RedirectResponse(f"/assemblies/{part_id}", status_code=303)
    # Some created parts have an incomplete value notation: show them with edit links to finish.
    a = repo.get_assembly(db, part_id)
    return request.app.state.templates.TemplateResponse(
        request, "assembly_import_result.html", {"a": a, "result": result})


# ---- publish this assembly to devmgmt (product = a model + a variant/SKU) ----

def _slug(text: str) -> str:
    """Normalize a part number / SKU into a wire-safe ref: collapse runs of non-alphanumerics to a
    single '-'. Case is preserved so the ref reads like the part number it came from."""
    return re.sub(r"-+", "-", re.sub(r"[^A-Za-z0-9]+", "-", (text or "").strip())).strip("-")


def _csv_list(text: str | None) -> list[str]:
    """Split a comma/newline-separated field into a clean, de-duplicated list (order preserved)."""
    out: list[str] = []
    for token in re.split(r"[,\n]", text or ""):
        token = token.strip()
        if token and token not in out:
            out.append(token)
    return out


def _parse_targets(form) -> list[dict]:
    """Flashable-target rows from the repeated ft_* fields; blank rows dropped."""
    components = form.getlist("ft_component")
    firmwares = form.getlist("ft_firmware")
    methods = form.getlist("ft_method")
    targets = []
    for i, component in enumerate(components):
        component = (component or "").strip()
        firmware = (firmwares[i] if i < len(firmwares) else "").strip()
        method = (methods[i] if i < len(methods) else "").strip()
        if not component and not firmware:      # an untouched / cleared row
            continue
        targets.append({"component": component, "factory_firmware_ref": firmware,
                        "update_method": method})
    return targets


def _devmgmt_defaults(a: dict) -> dict:
    """Sensible starting values when first publishing an assembly (derived from the part). The
    model ref is just the part number; the variant ref isn't asked for — it's the SKU (see POST)."""
    return {
        "editing": False,
        "model_ref": _slug(a["part_no"]), "model_name": a.get("value") or a["part_no"],
        "radio_capabilities": "", "board_revs": (a.get("rev") or "A"),
        "sku": a["part_no"],
        "enabled_radios": "", "radio_config": "",
        "targets": [{"component": "", "factory_firmware_ref": "", "update_method": "ota_via_mcu"}],
    }


def _devmgmt_values_from_product(product: dict) -> dict:
    """Pre-fill the form from an already-published product for editing."""
    model, variant = product["model"], product["variant"]
    return {
        "editing": True,
        "model_ref": model["ref"], "model_name": model["name"],
        "radio_capabilities": ", ".join(model["radio_capabilities"]),
        "board_revs": ", ".join(b["rev"] for b in model["board_revisions"]),
        "sku": variant["sku"],
        "enabled_radios": ", ".join(variant["enabled_radios"]),
        "radio_config": json.dumps(variant["radio_config"], indent=2) if variant["radio_config"] else "",
        "targets": variant["flashable_targets"] or [
            {"component": "", "factory_firmware_ref": "", "update_method": "ota_via_mcu"}],
    }


def _render_devmgmt_form(request, a, values, *, error=None, status=200):
    return request.app.state.templates.TemplateResponse(
        request, "devmgmt_product_form.html",
        {"a": a, "values": values, "methods": UPDATE_METHODS, "error": error},
        status_code=status,
    )


@router.get("/{part_id}/devmgmt", response_class=HTMLResponse)
def devmgmt_form(request: Request, part_id: int):
    require_role(request, ASSEMBLY_WRITE_ROLES)
    db = request.app.state.database
    a = repo.get_assembly(db, part_id)
    if a is None:
        return request.app.state.templates.TemplateResponse(
            request, "error.html", {"message": "Assembly not found."}, status_code=404)
    product = devmgmt_repo.product_for_assembly(db, part_id)
    values = _devmgmt_values_from_product(product) if product else _devmgmt_defaults(a)
    return _render_devmgmt_form(request, a, values)


@router.post("/{part_id}/devmgmt", response_class=HTMLResponse)
async def devmgmt_publish(request: Request, part_id: int):
    require_role(request, ASSEMBLY_WRITE_ROLES)
    db = request.app.state.database
    a = repo.get_assembly(db, part_id)
    if a is None:
        return request.app.state.templates.TemplateResponse(
            request, "error.html", {"message": "Assembly not found."}, status_code=404)

    form = await request.form()
    model_ref = _slug(form.get("model_ref"))
    model_name = (form.get("model_name") or "").strip()
    sku = (form.get("sku") or "").strip()
    capabilities = _csv_list(form.get("radio_capabilities"))
    board_revs = _csv_list(form.get("board_revs"))
    enabled = _csv_list(form.get("enabled_radios"))
    targets = _parse_targets(form)
    raw_config = (form.get("radio_config") or "").strip()

    # A variant IS its SKU, so we don't ask for a separate ref: a new variant's ref is derived from
    # its SKU. On edit we keep the ORIGINAL ref (snapshot from the first SKU) so renaming the SKU
    # updates the same devmgmt variant instead of creating a new one.
    existing = devmgmt_repo.product_for_assembly(db, part_id)
    if existing and existing.get("variant"):
        variant_ref = existing["variant"]["ref"]
    else:
        variant_ref = _slug(sku)

    # Echo back exactly what was submitted (post-normalization) so an error re-render keeps it.
    values = {
        "editing": bool(existing and existing.get("variant")),
        "model_ref": model_ref, "model_name": model_name,
        "radio_capabilities": ", ".join(capabilities), "board_revs": ", ".join(board_revs),
        "sku": sku, "enabled_radios": ", ".join(enabled),
        "radio_config": raw_config,
        "targets": targets or [{"component": "", "factory_firmware_ref": "", "update_method": "ota_via_mcu"}],
    }

    def fail(msg, status=400):
        return _render_devmgmt_form(request, a, values, error=msg, status=status)

    if not (model_ref and model_name and sku):
        return fail("Model ref, model name and SKU are all required.")
    if not board_revs:
        return fail("Add at least one board revision (e.g. “C”) — devices reference it.")
    unknown = [r for r in enabled if r not in capabilities]
    if unknown:
        return fail(f"Enabled radio(s) {', '.join(unknown)} aren’t in the model’s capabilities.")
    for t in targets:
        if not t["component"] or not t["factory_firmware_ref"]:
            return fail("Each firmware target needs both a component and a firmware ref.")
        if t["update_method"] not in UPDATE_METHODS:
            return fail(f"Firmware target “{t['component']}” has an invalid update method.")
    radio_config = None
    if raw_config:
        try:
            radio_config = json.loads(raw_config)
        except json.JSONDecodeError as exc:
            return fail(f"Radio config isn’t valid JSON: {exc}")
        if not isinstance(radio_config, dict):
            return fail("Radio config must be a JSON object (e.g. {\"lorawan\": {…}}).")

    board_revisions = [{"ref": f"{model_ref}-{rev}", "rev": rev} for rev in board_revs]
    try:
        devmgmt_repo.upsert_model(db, ref=model_ref, name=model_name,
                                  radio_capabilities=capabilities, board_revisions=board_revisions)
        devmgmt_repo.upsert_variant(db, ref=variant_ref, model_ref=model_ref, sku=sku,
                                    enabled_radios=enabled, radio_config=radio_config,
                                    assembly_id=part_id, flashable_targets=targets)
    except (ValueError, sqlite3.IntegrityError) as exc:
        # e.g. a ref/SKU already used by a different assembly's product.
        return fail(f"Couldn’t save: {exc}")
    return RedirectResponse(f"/assemblies/{part_id}", status_code=303)


@router.post("/{part_id}/devmgmt/push")
def devmgmt_push_now(request: Request, part_id: int):
    user = require_role(request, ASSEMBLY_WRITE_ROLES)
    db = request.app.state.database
    product = devmgmt_repo.product_for_assembly(db, part_id)
    if product is None or not product.get("variant"):
        return _render_detail(request, part_id, user,
                              error="Publish this assembly to devmgmt before pushing.", status=400)
    devmgmt_outbox.enqueue_product(db, product["model"]["ref"], product["variant"]["ref"])
    return RedirectResponse(f"/assemblies/{part_id}", status_code=303)


def _variant_ref_or_error(request, part_id, user):
    """The published variant ref for this assembly, or a rendered 400 if there's no product."""
    product = devmgmt_repo.product_for_assembly(request.app.state.database, part_id)
    if product is None or not product.get("variant"):
        return None, _render_detail(request, part_id, user,
                                    error="This assembly isn’t published to devmgmt.", status=400)
    return product["variant"], None


@router.post("/{part_id}/devmgmt/retire")
def devmgmt_retire(request: Request, part_id: int):
    user = require_role(request, ASSEMBLY_WRITE_ROLES)
    variant, err = _variant_ref_or_error(request, part_id, user)
    if err:
        return err
    devmgmt_repo.set_variant_retired(request.app.state.database, variant["ref"], True)
    return RedirectResponse(f"/assemblies/{part_id}", status_code=303)


@router.post("/{part_id}/devmgmt/unretire")
def devmgmt_unretire(request: Request, part_id: int):
    user = require_role(request, ASSEMBLY_WRITE_ROLES)
    variant, err = _variant_ref_or_error(request, part_id, user)
    if err:
        return err
    devmgmt_repo.set_variant_retired(request.app.state.database, variant["ref"], False)
    return RedirectResponse(f"/assemblies/{part_id}", status_code=303)


@router.post("/{part_id}/devmgmt/delete")
def devmgmt_delete(request: Request, part_id: int):
    user = require_role(request, ASSEMBLY_WRITE_ROLES)
    db = request.app.state.database
    variant, err = _variant_ref_or_error(request, part_id, user)
    if err:
        return err
    # Guards enforce the retire→delete discipline (docs §7); PartPilot is authoritative for both.
    if not variant.get("retired_at"):
        return _render_detail(request, part_id, user,
                              error="Retire this product before deleting it.", status=400)
    # The retire flag reaches devmgmt via a queued push; deleting before that push has flushed
    # would drop it (delete supersedes the queued upsert) and devmgmt would then refuse the DELETE
    # forever (its own retire-before-delete guard). Only relevant when devmgmt is actually
    # configured — otherwise there is no remote state to converge with.
    sync = devmgmt_outbox.status_for(db, "variant", variant["ref"])
    if sync and sync["status"] == "pending" and DevmgmtConfig.from_env() is not None:
        return _render_detail(
            request, part_id, user,
            error="This product still has a push queued to devmgmt (the retire flag). "
                  "Wait for the sync to run (about 20 s) and try again.",
            status=409)
    refs = devmgmt_repo.variant_device_count(db, variant["ref"])
    if refs:
        return _render_detail(
            request, part_id, user,
            error=f"{refs} device(s) still reference this SKU — remove them before deleting.",
            status=400)
    # Local hard-delete + queued devmgmt DELETE (no network in the request path).
    devmgmt_repo.delete_variant(db, variant["ref"])
    return RedirectResponse(f"/assemblies/{part_id}", status_code=303)
