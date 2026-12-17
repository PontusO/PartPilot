"""Change Requests routes; writes are gated to Admin + Purchasing.

A change request is a class-60 controlled document numbered inside a product family. Raising one
allocates the Article Register number, generates the iLabs CR form (.docx) as revision A of a
Document, and stores the structured head/section-1 fields in the feature's side tables.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from ...auth import PURCHASE_ROLES
from ...core.deps import require_role, require_user
from ..article_register import repo as ar_repo
from ..article_register.codes import CHANGE_REQUEST_PREFIX
from ..documents import repo as documents_repo
from ..documents.router import _sanitize
from . import repo
from .form_fill import BaselineDoc, ChangeRequestForm, fill_change_request

router = APIRouter(prefix="/change-requests")

WRITE_ROLES = PURCHASE_ROLES

DOCX_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
BASELINE_ROWS = 3
MAX_TITLE = 150
MAX_STEM = 120
_BASELINE_ERROR = "Affected documents must be non-retired documents in this family."


def _not_found(request: Request):
    return request.app.state.templates.TemplateResponse(
        request, "error.html", {"message": "Product family not found."}, status_code=404)


def _render_form(request: Request, *, ctx: dict, values: dict, error=None, status=200):
    db = request.app.state.database
    running_no = ctx["running_no"]
    return request.app.state.templates.TemplateResponse(
        request, "change_request_form.html",
        {"ctx": ctx, "predicted_code": repo.next_cr_code(db, running_no),
         "candidates": repo.baseline_candidates(db, running_no), "customers": repo.customer_names(db),
         "values": values, "error": error, "today": date.today().isoformat()},
        status_code=status)


def _int(value):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _write_docx(documents_dir: Path, doc_id: int, safe: str, blob: bytes) -> str:
    doc_dir = documents_dir / str(doc_id)
    doc_dir.mkdir(parents=True, exist_ok=True)
    stem, suffix = (safe[:-5], safe[-5:]) if safe.lower().endswith(".docx") else (safe, ".docx")
    path = doc_dir / f"{uuid4().hex}_{stem[:MAX_STEM]}{suffix}"
    path.write_bytes(blob)
    return str(path.relative_to(documents_dir))


def _pad_baseline(rows: list[dict]) -> list[dict]:
    rows = rows[:BASELINE_ROWS]
    return rows + [{"document_id": "", "rev": "", "section": ""}] * (BASELINE_ROWS - len(rows))


def _parse_baseline(form) -> list[dict]:
    ids = form.getlist("baseline_document_id")
    revs = form.getlist("baseline_rev")
    sections = form.getlist("baseline_section")
    rows = []
    for i, doc_id in enumerate(ids):
        rows.append({"document_id": (doc_id or "").strip(),
                     "rev": (revs[i] if i < len(revs) else "").strip(),
                     "section": (sections[i] if i < len(sections) else "").strip()})
    return rows


@router.get("", response_class=HTMLResponse)
def register(request: Request, retired: str | None = None):
    user = require_user(request)
    db = request.app.state.database
    return request.app.state.templates.TemplateResponse(
        request, "change_requests_list.html",
        {"rows": repo.list_register(db, include_retired=bool(retired)),
         "include_retired": bool(retired), "can_edit": user.role in WRITE_ROLES})


def _render_start(request: Request, error=None, status=200):
    return request.app.state.templates.TemplateResponse(
        request, "change_request_start.html", {"error": error}, status_code=status)


@router.get("/start", response_class=HTMLResponse)
def start_form(request: Request):
    require_role(request, WRITE_ROLES)
    return _render_start(request)


@router.post("/start", response_class=HTMLResponse)
async def start(request: Request):
    require_role(request, WRITE_ROLES)
    form = await request.form()
    running_no = _int(form.get("running_no"))
    if running_no is None:
        return _render_start(request, "Enter the family's running number.", 400)
    if repo.family_context(request.app.state.database, running_no) is None:
        return _render_start(request, f"No product family has running number {running_no:05d}.", 400)
    return RedirectResponse(f"/change-requests/new?running_no={running_no}", status_code=303)


@router.get("/new", response_class=HTMLResponse)
def new_form(request: Request, running_no: int, document_id: int | None = None):
    user = require_role(request, WRITE_ROLES)
    db = request.app.state.database
    ctx = repo.family_context(db, running_no)
    if ctx is None:
        return _not_found(request)
    first = {"document_id": "", "rev": "", "section": ""}
    for cand in repo.baseline_candidates(db, running_no):
        if cand["id"] == document_id:
            first = {"document_id": cand["id"], "rev": cand["current_rev"] or "", "section": ""}
    values = {
        "date_raised": date.today().isoformat(), "project": ctx["project"] or "",
        "customer": ctx["customer"] or "", "raised_by": "",
        "ilabs_contact": user.full_name or user.username, "priority": "normal",
        "decision_needed_by": "", "contract_reference": "", "title": "", "baseline_today": "",
        "requested_change": "", "reason_benefit": "", "consequence": "", "attachments_note": "",
        "baseline": _pad_baseline([first]),
    }
    return _render_form(request, ctx=ctx, values=values)


@router.post("/new", response_class=HTMLResponse)
async def create(request: Request):
    user = require_role(request, WRITE_ROLES)
    db = request.app.state.database
    documents_dir: Path = request.app.state.documents_dir
    form = await request.form()

    def f(name: str) -> str:
        return (form.get(name) or "").strip()

    running_no = _int(form.get("running_no"))
    ctx = repo.family_context(db, running_no) if running_no is not None else None
    if ctx is None:
        return _not_found(request)

    priority = f("priority") if f("priority") in ("normal", "urgent") else "normal"
    values = {name: f(name) for name in (
        "project", "customer", "raised_by", "ilabs_contact", "decision_needed_by",
        "contract_reference", "title", "baseline_today", "requested_change", "reason_benefit",
        "consequence", "attachments_note")}
    values["date_raised"] = f("date_raised") or date.today().isoformat()
    values["priority"] = priority
    values["ilabs_contact"] = values["ilabs_contact"] or user.full_name or user.username
    posted_rows = _parse_baseline(form)
    values["baseline"] = _pad_baseline(posted_rows)

    def fail(message: str):
        return _render_form(request, ctx=ctx, values=values, error=message, status=400)

    if not values["title"]:
        return fail("Give the change request a title.")
    if not values["requested_change"]:
        return fail("Describe the requested change.")
    if not values["raised_by"]:
        return fail("Say who raised the request.")

    if len(values["title"]) > MAX_TITLE:
        return fail(f"Keep the title to {MAX_TITLE} characters.")
    for name in ("date_raised", "decision_needed_by"):
        if values[name]:
            try:
                date.fromisoformat(values[name])
            except ValueError:
                return fail("Dates must be YYYY-MM-DD.")

    candidates = {c["id"]: c for c in repo.baseline_candidates(db, running_no)}
    baseline = []
    seen_ids: set[int] = set()
    for row in posted_rows:
        if not row["document_id"]:
            continue
        cand = candidates.get(_int(row["document_id"]))
        if cand is None:
            return fail(_BASELINE_ERROR)
        if cand["id"] in seen_ids:
            return fail("List each affected document once; put several sections in one row.")
        seen_ids.add(cand["id"])
        baseline.append({"document_id": cand["id"], "code": cand["code"], "title": cand["title"],
                         "baseline_rev": row["rev"] or cand["current_rev"] or None,
                         "section": row["section"] or None})

    def build(code: str) -> bytes:
        return fill_change_request(ChangeRequestForm(
            cr_number=code, date_raised=values["date_raised"], project=values["project"] or None,
            customer=values["customer"] or None, raised_by=values["raised_by"],
            ilabs_contact=values["ilabs_contact"], priority=priority,
            decision_needed_by=values["decision_needed_by"] or None,
            contract_reference=values["contract_reference"] or None, title=values["title"],
            baseline_docs=[BaselineDoc(b["code"], b["baseline_rev"], b["section"], b["title"])
                           for b in baseline],
            revision="A", revision_date=values["date_raised"],
            baseline_today=values["baseline_today"] or None,
            requested_change=values["requested_change"], reason_benefit=values["reason_benefit"] or None,
            consequence=values["consequence"] or None,
            attachments_note=values["attachments_note"] or None))

    def allocate(code: str) -> None:
        ar_repo.create_entry(db, prefix=CHANGE_REQUEST_PREFIX, running_no=running_no,
                             suffix=int(code.rsplit("-", 1)[1]), product=values["title"],
                             created_by=user.username, source="manual")

    code = repo.next_cr_code(db, running_no)
    blob = await run_in_threadpool(build, code)
    try:
        allocate(code)
    except ar_repo.DuplicateNumber:
        # Someone else took the number between the form render and now: take the next one, once.
        code = repo.next_cr_code(db, running_no)
        blob = await run_in_threadpool(build, code)
        try:
            allocate(code)
        except ar_repo.DuplicateNumber as exc:
            return fail(str(exc))

    doc_id = documents_repo.create_document(
        db, code=code, running_no=running_no, prefix=CHANGE_REQUEST_PREFIX, title=values["title"],
        storage_kind="file", doc_type="change request", created_by=user.username)
    repo.create_change_request(
        db, document_id=doc_id,
        head={"raised_by": values["raised_by"], "ilabs_contact": values["ilabs_contact"],
              "customer": values["customer"] or None, "project": values["project"] or None,
              "priority": priority, "decision_needed_by": values["decision_needed_by"] or None,
              "contract_reference": values["contract_reference"] or None,
              "date_raised": values["date_raised"]},
        section1={k: values[k] or None for k in (
            "baseline_today", "requested_change", "reason_benefit", "consequence", "attachments_note")},
        baseline=[{"document_id": b["document_id"], "baseline_rev": b["baseline_rev"],
                   "section": b["section"]} for b in baseline])
    safe = _sanitize(f"{code} {values['title']}.docx")
    rel_path = await run_in_threadpool(_write_docx, documents_dir, doc_id, safe, blob)
    documents_repo.add_file_revision(
        db, doc_id, rev="A", filename=safe, rel_path=rel_path, byte_size=len(blob),
        content_type=DOCX_TYPE, uploaded_by=user.username, notes="Generated from the CR form template")
    return RedirectResponse(f"/documents/{doc_id}", status_code=303)
