# Change Requests Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Register a Change Request as an Article Register class-60 document numbered inside the product family, with the iLabs CR form generated pre-filled as its revision A.

**Architecture:** A new feature module `web/features/change_requests/` (registered after `documents`) owns a side table keyed to `documents.id`, the Raise form, the CR register page and the docx generator. The Documents and Article Register features get small, explicit hooks: prefix 60 is excluded from every create/allocate picker, the document detail page grows a CR panel and a "Raise change request" button, and deleting a baseline document referenced by a CR is refused. Nothing in the Documents create path is forked; the Raise flow calls the same repo functions.

**Tech Stack:** FastAPI + Jinja (existing), raw sqlite3 (existing), `python-docx` (new runtime dependency) for filling the Word template.

**Spec:** `docs/superpowers/specs/2026-12-15-change-requests-design.md`

## Global Constraints

- Python commands run with `uv run`. Full suite: `uv run pytest`. Tests never hit the network.
- Commit after every task (CLAUDE.md). Behaviour changes get the `🟥 **⚠ SYSTEM BEHAVIOUR CHANGE:**` banner in the terminal and a manual edit in the same commit.
- UI follows `docs/design-rules.md`: real buttons in table rows (`button.ghost`), page actions in `.act-bar` as `.act-btn` / `.act-btn.secondary`, no per-page `<style>` blocks.
- Never edit a shipped migration; add a new `Migration(version, name, sql)`.
- New prefix: code `60`, label `Change requests`, category `document`.
- CR code format: `60-<running_no:05d>-<n>` via `article_code("60", running_no, suffix)`; suffix from `ar_repo.next_suffix(db, "60", running_no)` recomputed at submit.
- `documents.doc_type` for a CR is the literal `change request`; `storage_kind` is `file`; first revision label `A`.
- Template lives at `templates/documents/iLabs_Change_Request_Form_RevB.docx`, resolved from `PROJECT_ROOT` (`partpilot.config.PROJECT_ROOT`).
- Generated filename: `<code> <title>.docx` passed through the Documents `_sanitize()` rule (`[^A-Za-z0-9._-]+` → `_`).
- Generated docx content type: `application/vnd.openxmlformats-officedocument.wordprocessingml.document`.
- Roles: create needs `PURCHASE_ROLES` (admin, purchasing); reads need any signed-in user.
- Status values stored: `raised` only this round. Priority values: `normal` | `urgent`.
- Checkbox glyphs in the template: unticked `☐` (U+2610), ticked `☑` (U+2611).

## Review Focus

1. A family that has parts but no documents yet: Raise from the family page must work with zero affected documents and still generate a form. Test in Task 4.
2. A title with filename-hostile characters (`Move J7 / connector: edge?`) must produce a safe filename and a valid docx. Test in Task 4.
3. An affected document posted from another family, a retired one, or another CR must be rejected without allocating a number. Test in Task 4.
4. Two users raising on the same family at once: the number shown on the GET is advisory; the POST must recompute the suffix. Test in Task 4.
5. A CR with three affected documents when the template has two blank rows: the generator must add a row, not drop a document. Test in Task 2.

---

### Task 1: Prefix 60 exists and is allocatable only through the Raise flow

**Files:**
- Modify: `src/partpilot/web/features/article_register/codes.py` (add constant)
- Modify: `src/partpilot/web/features/article_register/migrations.py` (new migration v3)
- Modify: `src/partpilot/web/features/article_register/repo.py:40-50` (`prefixes_grouped`)
- Modify: `src/partpilot/web/features/article_register/router.py:206-235` (`create`), `:516-524` (`duplicate`), `:111-126` (`_create_stub_documents`)
- Modify: `src/partpilot/web/features/article_register/templates/article_register_detail.html:108-111` (hide "Create document" for 60 lines)
- Modify: `src/partpilot/web/features/documents/repo.py:17-29` (`document_prefixes`), `src/partpilot/web/features/documents/router.py:132-141` (`_render_form`), `:218-221` (allowed check in `create`)
- Test: `tests/test_article_register.py`, `tests/test_documents.py:72-74`, `tests/test_documents_web.py`

**Interfaces:**
- Produces: `CHANGE_REQUEST_PREFIX = "60"` in `article_register/codes.py`.
- Produces: `documents.repo.document_prefixes(db, *, creatable: bool = False) -> list[dict]` — with `creatable=True` the list omits `CHANGE_REQUEST_PREFIX`; default (filter use) includes it.
- Produces: `ar_repo.prefixes_grouped(db)` never contains prefix 60.

- [ ] **Step 1: Write the failing tests**

In `tests/test_article_register.py` (uses the module's existing `db` fixture):

```python
def test_prefix_60_is_seeded_but_not_offered_for_allocation(db):
    rows = {p["code"]: p for p in repo.list_prefixes(db)}
    assert rows["60"]["label"] == "Change requests" and rows["60"]["category"] == "document"
    offered = {p["code"] for g in repo.prefixes_grouped(db) for p in g["prefixes"]}
    assert "60" not in offered
```

In `tests/test_documents.py` replace the body of `test_document_prefixes_are_document_class_plus_software`:

```python
def test_document_prefixes_are_document_class_plus_software(db):
    codes = [p["code"] for p in repo.document_prefixes(db)]
    assert codes == ["50", "51", "52", "53", "54", "55", "56", "57", "58", "59", "60", "95"]
    creatable = [p["code"] for p in repo.document_prefixes(db, creatable=True)]
    assert "60" not in creatable and "54" in creatable and "95" in creatable
```

In `tests/test_documents_web.py` (uses `_app`, `_login`):

```python
def test_prefix_60_cannot_be_created_outside_the_raise_flow(tmp_path):
    app = _app(tmp_path)
    client = _login(app, "buyer")
    r = client.post("/documents/new",
                    data={"mode": "new", "prefix": "60", "title": "x", "storage_kind": "file", "rev": "A"},
                    files={"file": ("a.docx", b"a", "application/octet-stream")}, follow_redirects=False)
    assert r.status_code == 400 and "Pick a document class" in r.text
    r = client.post("/article-register/new", data={"mode": "new", "prefix": "60", "product": "x"},
                    follow_redirects=False)
    assert r.status_code == 400 and "Change requests are raised from" in r.text
    assert 'value="60"' not in client.get("/documents/new").text
    assert 'value="60"' not in client.get("/article-register/product").text

def test_duplicate_of_a_60_line_is_refused_and_family_page_hides_create_document(tmp_path):
    app = _app(tmp_path)
    client = _login(app, "buyer")
    rn = ar_repo.next_running_no(app.state.database)
    eid = ar_repo.create_entry(app.state.database, prefix="60", running_no=rn, suffix=1, product="CR")
    r = client.post(f"/article-register/{eid}/duplicate", follow_redirects=False)
    assert r.status_code == 400
    page = client.get(f"/article-register/{rn}").text
    assert article_code("60", rn, 1) in page and "Create document" not in page
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest tests/test_article_register.py::test_prefix_60_is_seeded_but_not_offered_for_allocation tests/test_documents.py::test_document_prefixes_are_document_class_plus_software tests/test_documents_web.py -k "prefix_60 or duplicate_of_a_60" -v`
Expected: FAIL (KeyError `'60'`, `TypeError` on `creatable`, wrong status codes).

- [ ] **Step 3: Add the constant and migration**

`codes.py`: `CHANGE_REQUEST_PREFIX = "60"` with a one-line comment (class 60 is allocated only by the change_requests feature).

`article_register/migrations.py`: append `Migration(version=3, name="prefix 60 change requests", sql="INSERT OR IGNORE INTO article_prefixes (code, label, category) VALUES ('60', 'Change requests', 'document');")`. Check the existing seed insert's column list (`active` may have a default) and match it.

- [ ] **Step 4: Exclude 60 from the pickers and guard the routes**

- `prefixes_grouped()`: skip rows whose `code == CHANGE_REQUEST_PREFIX` before grouping.
- `documents.repo.document_prefixes(db, *, creatable=False)`: when `creatable`, drop `CHANGE_REQUEST_PREFIX`. `_render_form` and the `allowed = {...}` check in `documents.router.create` pass `creatable=True`.
- `article_register.router.create`: after `prefix = prefix.zfill(2)`, if `prefix == CHANGE_REQUEST_PREFIX` → `_render_form(..., error="Change requests are raised from a document or family page, not allocated here.", status=400)`.
- `article_register.router.duplicate`: if `entry["prefix"] == CHANGE_REQUEST_PREFIX` → return the family page re-rendered? Simpler: return `request.app.state.templates.TemplateResponse(request, "error.html", {"message": "A change request number cannot be duplicated."}, status_code=400)`.
- `_create_stub_documents`: also skip when `e.get("prefix") == CHANGE_REQUEST_PREFIX`.
- `article_register_detail.html` doc_lines loop: wrap the `Create document` button in `{% if e.prefix != '60' %}`. Pass nothing new; the template reads `e.prefix`.

- [ ] **Step 5: Run the tests and the full suite**

Run: `uv run pytest -q`
Expected: all pass (the article register `prefixes_grouped` count test at `tests/test_article_register.py:29` still holds because 60 is excluded).

- [ ] **Step 6: Manual + commit**

`docs/user-manual.md` Article Register "The number format" bullet: after `50`–`59` add `60` change requests (raised from Documents, never allocated directly). Print the banner: `🟥 **⚠ SYSTEM BEHAVIOUR CHANGE:** new Article Register class 60 "Change requests"; it cannot be allocated from New Product / New Number / templates / Duplicate.`

```bash
git add -A src tests docs/user-manual.md
git commit -m "Article Register: class 60 Change requests, allocatable only through the change-request flow"
```

---

### Task 2: Template Rev B in `templates/documents/` and the docx generator

**Files:**
- Create: `templates/documents/iLabs_Change_Request_Form_RevB.docx` (from the root `iLabs_Change_Request_Form_RevA.docx`, which is untracked; delete the root copy after)
- Create: `src/partpilot/web/features/change_requests/__init__.py` (empty)
- Create: `src/partpilot/web/features/change_requests/form_fill.py`
- Modify: `pyproject.toml` (add `"python-docx>=1.1"` to `dependencies`), then `uv lock && uv sync`
- Test: `tests/test_change_request_form.py`

**Interfaces:**
- Produces in `form_fill.py`:
  ```python
  CR_TEMPLATE: Path  # PROJECT_ROOT / "templates" / "documents" / "iLabs_Change_Request_Form_RevB.docx"

  @dataclass
  class BaselineDoc:
      code: str
      rev: str | None
      section: str | None

  @dataclass
  class ChangeRequestForm:
      cr_number: str
      date_raised: str            # ISO date
      project: str | None
      customer: str | None
      raised_by: str | None
      ilabs_contact: str | None
      priority: str               # 'normal' | 'urgent'
      decision_needed_by: str | None
      contract_reference: str | None
      title: str
      baseline_docs: list[BaselineDoc]
      baseline_today: str | None
      requested_change: str | None
      reason_benefit: str | None
      consequence: str | None
      attachments_note: str | None

  def fill_change_request(data: ChangeRequestForm, template: Path = CR_TEMPLATE) -> bytes
  ```
- Produces in `tests/conftest.py`: `def docx_text(blob: bytes) -> str` (plain-text dump of the document, header and footer XML); later test modules import it with `from conftest import docx_text` (the tests dir has no `__init__.py`, so pytest puts it on `sys.path`).

- [ ] **Step 1: Produce Rev B of the template**

Write a throwaway script in the scratchpad that opens the Rev A file with `python-docx` (install first: edit `pyproject.toml`, run `uv lock && uv sync`) and:
- In the process table (the one whose header row is `# | Step | Who | What happens | Target time`), row with step `Register`, replace the "What happens" cell text with: `Gives the request its number (60-<family>-<n>: class 60, the product's running number, and the next change request in that family), registers it in PartPilot and confirms receipt. Asks for what is missing if the request cannot be assessed as written.`
- In the "Revision history of this template" table append a row `Rev B | 2026-12-15 | Numbering changed to Article Register class 60 (60-<family>-<n>); registered in PartPilot.`
- In the footer, replace `Rev A.` with `Rev B.`
- Save as `templates/documents/iLabs_Change_Request_Form_RevB.docx`; `rm iLabs_Change_Request_Form_RevA.docx`.

Verify: `unzip -p templates/documents/iLabs_Change_Request_Form_RevB.docx word/document.xml | grep -o "60-&lt;family&gt;-&lt;n&gt;" | head -1` prints the match, and `unzip -p … word/footer1.xml | grep -c "Rev B"` prints `1`.

- [ ] **Step 2: Write the failing tests**

`tests/test_change_request_form.py`:

In `tests/conftest.py` add:

```python
def docx_text(blob: bytes) -> str:
    """Plain text of a .docx's body, headers and footers (tags stripped) for assertions."""
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        parts = [z.read(n).decode("utf8") for n in z.namelist()
                 if re.fullmatch(r"word/(document|header\d*|footer\d*)\.xml", n)]
    return re.sub(r"<[^>]+>", "", "\n".join(parts))
```

`tests/test_change_request_form.py`:

```python
from conftest import docx_text
from partpilot.web.features.change_requests.form_fill import (
    CR_TEMPLATE, BaselineDoc, ChangeRequestForm, fill_change_request)

def _form(**over):
    base = dict(cr_number="60-00123-2", date_raised="2026-12-15", project="Slice VB",
                customer="Slice", raised_by="Anna Kund, Slice AB", ilabs_contact="Pontus Oldberg",
                priority="normal", decision_needed_by="2027-01-15", contract_reference="SOW-7",
                title="Move J7 to the board edge",
                baseline_docs=[BaselineDoc("54-00123-1", "B", "sheet 3")],
                baseline_today="J7 sits 12 mm in.", requested_change="Move J7 to the edge.",
                reason_benefit="Cable routing.", consequence="Enclosure redesign.",
                attachments_note="photo.jpg")
    base.update(over)
    return ChangeRequestForm(**base)

def test_template_is_rev_b():
    assert CR_TEMPLATE.name.endswith("RevB.docx") and CR_TEMPLATE.exists()

def test_head_and_section_1_are_filled():
    t = docx_text(fill_change_request(_form()))
    for s in ["60-00123-2", "2026-12-15", "Slice VB", "Anna Kund, Slice AB", "Pontus Oldberg",
              "SOW-7", "Move J7 to the board edge", "54-00123-1", "sheet 3",
              "J7 sits 12 mm in.", "Move J7 to the edge.", "Cable routing.",
              "Enclosure redesign.", "photo.jpg"]:
        assert s in t, s
    assert "Name and company" not in t           # hint replaced
    assert "CR number: 60-00123-2" in t           # header underscores replaced
    assert "☑ Normal" in t and "☐ Urgent" in t and "☑ Raised" in t

def test_urgent_ticks_urgent_only():
    t = docx_text(fill_change_request(_form(priority="urgent")))
    assert "☑ Urgent" in t and "☐ Normal" in t

def test_three_baseline_docs_add_a_row():
    docs = [BaselineDoc(f"54-00123-{i}", "A", None) for i in (1, 2, 3)]
    t = docx_text(fill_change_request(_form(baseline_docs=docs)))
    assert all(d.code in t for d in docs)

def test_blank_optional_fields_leave_cells_empty_not_none():
    t = docx_text(fill_change_request(_form(customer=None, consequence=None, baseline_docs=[])))
    assert "None" not in t
```

- [ ] **Step 3: Run the tests to verify they fail**

Run: `uv run pytest tests/test_change_request_form.py -v`
Expected: FAIL with `ModuleNotFoundError: partpilot.web.features.change_requests.form_fill`.

- [ ] **Step 4: Implement `form_fill.py`**

Locate everything by label text, never by table index. Helpers (private):
- `_set_text(cell_or_paragraph, text: str)` — write `text or ""` into the first run, remove the other runs (keeps the first run's formatting; a hint-styled run is acceptable to inherit).
- `_find_cell(doc, label: str) -> _Cell` — first cell in any table whose stripped text equals `label`.
- Head fields: for `CR number`, `Date raised`, `Project`, `Customer`, `Raised by`, `iLabs contact`, `Decision needed by`, `Contract reference`: write into the cell *after* the label cell in the same row (`row.cells[idx + 1]`; merged cells repeat, so compare cell `_tc` identity to step past duplicates).
- `Title`, `Attachments`: same next-cell rule.
- Section tables (`What the baseline says today`, `Requested change`, `Reason and benefit`, `Consequence if the change is not made`): the label is row 0 of a 2-row table; write into `table.rows[1].cells[0]`.
- Baseline table: the table whose `rows[0].cells[0].text == "Baseline document affected"`; data rows are `rows[1:]`; write `code / rev / section` into cells 1..3; if more docs than rows, deep-copy the last row's `_tr` and append (`table._tbl.append(copy.deepcopy(row._tr))`).
- Checkboxes: in the cell containing `☐ Normal`, replace `☐ Normal`→`☑ Normal` or `☐ Urgent`→`☑ Urgent` by rewriting the cell text; in the cell containing `☐ Raised`, replace with `☑ Raised`.
- Header: for each section's `header.paragraphs`, if `CR number:` in the text, replace the run of underscores (`_{3,}`) with `data.cr_number` and rewrite the paragraph text.
- Return `bytes` via `doc.save(io.BytesIO())`.

- [ ] **Step 5: Run the tests**

Run: `uv run pytest tests/test_change_request_form.py -v`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add pyproject.toml uv.lock templates/documents src/partpilot/web/features/change_requests tests/test_change_request_form.py
git commit -m "Change requests: CR form template Rev B under templates/documents and a python-docx form filler"
```

---

### Task 3: `change_requests` feature module — tables, repo, registration

**Files:**
- Create: `src/partpilot/web/features/change_requests/migrations.py`, `repo.py`, `feature.py`, `router.py` (router with the prefix only; routes come in Tasks 4 and 6), `templates/` (empty dir, add `.gitkeep` or the first template in Task 4)
- Modify: `src/partpilot/web/app.py:50-67` (import + append after `documents_feature`)
- Test: `tests/test_change_requests.py`

**Interfaces:**
- Consumes: `documents.repo.create_document`, `documents.repo.add_file_revision`, `ar_repo.create_entry`, `ar_repo.next_suffix`, `ar_repo.get_family`, `article_code`, `CHANGE_REQUEST_PREFIX`.
- Produces in `change_requests/repo.py`:
  ```python
  def next_cr_code(db, running_no: int) -> str                       # article_code("60", rn, next_suffix)
  def baseline_candidates(db, running_no: int) -> list[dict]        # non-retired, non-60 documents in the family; keys id, code, title, current_rev
  def family_context(db, running_no: int) -> dict | None            # {"running_no", "project", "customer"} or None when the family has no coded entry
  def customer_names(db) -> list[str]                               # contacts kind='customer', name, ordered
  def create_change_request(db, *, document_id: int, head: dict, section1: dict,
                            baseline: list[dict]) -> int             # inserts side row + baseline rows; baseline items {document_id, baseline_rev, section}
  def get_for_document(db, document_id: int) -> dict | None         # side row + "baseline": [{document_id, code, title, baseline_rev, section}]
  def list_register(db, *, include_retired: bool = False) -> list[dict]
      # one row per CR: id, document_id, code, title, project, raised_by, date_raised, status,
      # decision_needed_by, priority, retired, current_rev — ORDER BY date_raised DESC, code DESC
  def blocking_change_requests(db, document_id: int) -> list[str]  # codes of CRs whose baseline rows reference document_id
  ```
- `family_context.project` = `_family_product` rule: the `98` line's product else lowest-prefix coded line's, split on `DESC_SEP` and stripped. `customer` = the `label` of the family's first prefix with `category == 'customer'`, else `None`.

- [ ] **Step 1: Write the failing tests**

`tests/test_change_requests.py`, fixture like `tests/test_documents.py` but registering `change_requests_feature` last:

```python
@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "a.db")
    reg = FeatureRegistry()
    reg.register(catalog_feature, contacts_feature, article_register_feature, documents_feature,
                 change_requests_feature)
    database.apply_migrations(reg)
    return database

def _family(db, *, customer_prefix="06", product="GW motherboard"):
    rn = ar_repo.next_running_no(db)
    ar_repo.create_entry(db, prefix="98", running_no=rn, suffix=1, product=product)
    ar_repo.create_entry(db, prefix="54", running_no=rn, suffix=1, product=f"{product} – Schematic")
    if customer_prefix:
        ar_repo.create_entry(db, prefix=customer_prefix, running_no=rn, suffix=1, product=product)
    sch = doc_repo.create_document(db, code=article_code("54", rn, 1), running_no=rn, prefix="54",
                                   title="Schematic", storage_kind="file")
    doc_repo.add_file_revision(db, sch, rev="B", filename="s.pdf", rel_path=f"{sch}/s.pdf", byte_size=1)
    return rn, sch

def test_next_cr_code_counts_within_family(db):
    rn, _ = _family(db)
    assert repo.next_cr_code(db, rn) == article_code("60", rn, 1)
    ar_repo.create_entry(db, prefix="60", running_no=rn, suffix=1, product="CR")
    assert repo.next_cr_code(db, rn) == article_code("60", rn, 2)

def test_family_context_project_and_customer(db):
    rn, _ = _family(db)
    ctx = repo.family_context(db, rn)
    assert ctx == {"running_no": rn, "project": "GW motherboard", "customer": "miThings"}
    rn2, _ = _family(db, customer_prefix=None)
    assert repo.family_context(db, rn2)["customer"] is None
    assert repo.family_context(db, 99999) is None

def test_baseline_candidates_exclude_retired_and_crs(db):
    rn, sch = _family(db)
    cands = repo.baseline_candidates(db, rn)
    assert [c["code"] for c in cands] == [article_code("54", rn, 1)]
    assert cands[0]["current_rev"] == "B"
    doc_repo.set_retired(db, sch, True)
    assert repo.baseline_candidates(db, rn) == []

def test_create_get_list_and_blockers(db):
    rn, sch = _family(db)
    code = repo.next_cr_code(db, rn)
    ar_repo.create_entry(db, prefix="60", running_no=rn, suffix=1, product="Move J7")
    cr_doc = doc_repo.create_document(db, code=code, running_no=rn, prefix="60", title="Move J7",
                                      storage_kind="file", doc_type="change request")
    cr_id = repo.create_change_request(
        db, document_id=cr_doc,
        head={"raised_by": "Anna, Slice", "ilabs_contact": "PO", "customer": "miThings",
              "project": "GW motherboard", "priority": "urgent", "decision_needed_by": "2027-01-15",
              "contract_reference": None, "date_raised": "2026-12-15"},
        section1={"baseline_today": "a", "requested_change": "b", "reason_benefit": None,
                  "consequence": None, "attachments_note": None},
        baseline=[{"document_id": sch, "baseline_rev": "B", "section": "sheet 3"}])
    got = repo.get_for_document(db, cr_doc)
    assert got["id"] == cr_id and got["status"] == "raised" and got["priority"] == "urgent"
    assert got["baseline"] == [{"document_id": sch, "code": article_code("54", rn, 1),
                                "title": "Schematic", "baseline_rev": "B", "section": "sheet 3"}]
    rows = repo.list_register(db)
    assert len(rows) == 1 and rows[0]["code"] == code and rows[0]["project"] == "GW motherboard"
    assert repo.blocking_change_requests(db, sch) == [code]
    assert repo.blocking_change_requests(db, cr_doc) == []
    doc_repo.delete_document(db, cr_doc)                 # cascade
    assert repo.get_for_document(db, cr_doc) is None
    assert repo.blocking_change_requests(db, sch) == []

def test_feature_is_registered_after_documents():
    from partpilot.web.app import FEATURES
    names = [f.name for f in FEATURES]
    assert names.index("change_requests") > names.index("documents")
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest tests/test_change_requests.py -v`
Expected: FAIL on import of `change_requests_feature`.

- [ ] **Step 3: Implement migrations, repo, feature, registration**

`migrations.py`: `MIGRATIONS = [Migration(version=1, name="change_requests", sql=<the two CREATE TABLE statements from the spec, plus CREATE INDEX ix_crdocs_document ON change_request_documents(document_id)>)]`.

`repo.py` per the Interfaces block. `list_register` joins `change_requests cr JOIN documents d ON d.id = cr.document_id LEFT JOIN document_revisions r ON r.document_id = d.id AND r.is_current = 1`. `customer_names` uses `contacts.repo.list_contacts(db, kind="customer")`.

`feature.py`: `Feature(name="change_requests", router=router, nav=None, migrations=MIGRATIONS, template_dir=Path(__file__).parent / "templates")`.

`router.py`: `router = APIRouter(prefix="/change-requests")`, `WRITE_ROLES = PURCHASE_ROLES`, no routes yet.

`app.py`: import `change_requests_feature`; insert right after `documents_feature` with the comment `# FK → documents(id); no nav (reached through Documents)`.

- [ ] **Step 4: Run the tests and the full suite**

Run: `uv run pytest -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/partpilot/web/features/change_requests src/partpilot/web/app.py tests/test_change_requests.py
git commit -m "Change requests: feature module with side tables, repo and registration after Documents"
```

---

### Task 4: The Raise change request form (GET + POST)

**Files:**
- Modify: `src/partpilot/web/features/change_requests/router.py`
- Create: `src/partpilot/web/features/change_requests/templates/change_request_form.html`
- Test: `tests/test_change_requests_web.py`

**Interfaces:**
- Consumes: everything in Task 3's `repo`, Task 2's `fill_change_request` / `ChangeRequestForm` / `BaselineDoc`, Documents router helpers `_sanitize` (import from `..documents.router`), `documents.repo.create_document` / `add_file_revision`, `ar_repo.create_entry` / `DuplicateNumber`, `article_code`, `CHANGE_REQUEST_PREFIX`.
- Produces routes:
  - `GET /change-requests/new?running_no=<int>&document_id=<int|absent>` → 200 form; 404 when `family_context` is `None`.
  - `POST /change-requests/new` form fields: `running_no`, `date_raised`, `project`, `customer`, `raised_by`, `ilabs_contact`, `priority`, `decision_needed_by`, `contract_reference`, `title`, `baseline_document_id` (repeat, up to 3), `baseline_rev` (repeat), `baseline_section` (repeat), `baseline_today`, `requested_change`, `reason_benefit`, `consequence`, `attachments_note`. On success `303` to `/documents/<new doc id>`. Validation errors re-render with `400`.
- Form context keys the template uses: `ctx` (family_context), `predicted_code`, `candidates`, `customers`, `values`, `error`, `today`.

- [ ] **Step 1: Write the failing tests**

`tests/test_change_requests_web.py` — reuse `_app`/`_login` pattern from `tests/test_documents_web.py` (copy the two helpers), plus:

```python
def _family(app, *, customer_prefix="06", product="GW motherboard", with_doc=True): ...  # same as Task 3's, returning (rn, sch_doc_id)

def _raise(client, rn, **over):
    data = {"running_no": rn, "date_raised": "2026-12-15", "raised_by": "Anna, Slice AB",
            "title": "Move J7 to the board edge", "requested_change": "Move J7 to the edge.",
            "priority": "normal"}
    data.update(over)
    return client.post("/change-requests/new", data=data, follow_redirects=False)

def test_get_form_prefills_from_family_and_user(tmp_path):
    app = _app(tmp_path); app.state.store.create_user("pontus", "pw", role="admin", full_name="Pontus Oldberg")
    rn, sch = _family(app)
    page = _login(app, "pontus").get(f"/change-requests/new?running_no={rn}&document_id={sch}").text
    assert article_code("60", rn, 1) in page and "GW motherboard" in page and "miThings" in page
    assert "Pontus Oldberg" in page and 'name="date_raised"' in page
    assert f'<option value="{sch}" selected' in page
    assert "Raise change request" in page

def test_get_form_unknown_family_is_404(tmp_path):
    app = _app(tmp_path)
    assert _login(app, "buyer").get("/change-requests/new?running_no=99999").status_code == 404

def test_raise_creates_document_side_rows_and_docx_revision(tmp_path):
    app = _app(tmp_path); client = _login(app, "buyer")
    rn, sch = _family(app)
    r = _raise(client, rn, baseline_document_id=[str(sch)], baseline_rev=["B"], baseline_section=["sheet 3"],
               baseline_today="J7 sits 12 mm in.", priority="urgent")
    assert r.status_code == 303
    doc_id = int(r.headers["location"].rsplit("/", 1)[1])
    doc = doc_repo.get_document(app.state.database, doc_id)
    assert doc["code"] == article_code("60", rn, 1) and doc["prefix"] == "60"
    assert doc["doc_type"] == "change request" and doc["storage_kind"] == "file"
    rev = doc["revisions"][0]
    assert rev["rev"] == "A" and rev["filename"].endswith(".docx")
    assert rev["content_type"] == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    blob = (tmp_path / "data" / "documents" / rev["rel_path"]).read_bytes()
    t = docx_text(blob)   # from conftest import docx_text
    assert article_code("60", rn, 1) in t and "sheet 3" in t and "☑ Urgent" in t
    cr = cr_repo.get_for_document(app.state.database, doc_id)
    assert cr["raised_by"] == "Anna, Slice AB" and cr["baseline"][0]["baseline_rev"] == "B"
    # the article number exists too
    assert ar_repo.next_suffix(app.state.database, "60", rn) == 2

def test_raise_with_no_documents_in_family(tmp_path):
    app = _app(tmp_path); client = _login(app, "buyer")
    rn, _ = _family(app, with_doc=False)
    r = _raise(client, rn)
    assert r.status_code == 303
    assert cr_repo.get_for_document(app.state.database, int(r.headers["location"].rsplit("/", 1)[1]))["baseline"] == []

def test_hostile_title_yields_safe_filename(tmp_path):
    app = _app(tmp_path); client = _login(app, "buyer")
    rn, _ = _family(app)
    r = _raise(client, rn, title="Move J7 / connector: edge?")
    doc = doc_repo.get_document(app.state.database, int(r.headers["location"].rsplit("/", 1)[1]))
    fn = doc["revisions"][0]["filename"]
    assert fn.endswith(".docx") and "/" not in fn and ":" not in fn and "?" not in fn

def test_validation_errors_allocate_nothing(tmp_path):
    app = _app(tmp_path); client = _login(app, "buyer")
    rn, _ = _family(app)
    for bad in ({"title": ""}, {"requested_change": ""}, {"raised_by": ""}):
        r = _raise(client, rn, **bad)
        assert r.status_code == 400
    assert ar_repo.next_suffix(app.state.database, "60", rn) == 1
    assert cr_repo.list_register(app.state.database) == []

def test_baseline_from_other_family_or_retired_or_cr_is_rejected(tmp_path):
    app = _app(tmp_path); client = _login(app, "buyer")
    rn, sch = _family(app); rn2, sch2 = _family(app)
    assert _raise(client, rn, baseline_document_id=[str(sch2)], baseline_rev=["A"], baseline_section=[""]).status_code == 400
    doc_repo.set_retired(app.state.database, sch, True)
    assert _raise(client, rn, baseline_document_id=[str(sch)], baseline_rev=["A"], baseline_section=[""]).status_code == 400
    doc_repo.set_retired(app.state.database, sch, False)
    first = _raise(client, rn)                       # a real CR on rn
    cr_doc = int(first.headers["location"].rsplit("/", 1)[1])
    assert _raise(client, rn, baseline_document_id=[str(cr_doc)], baseline_rev=["A"], baseline_section=[""]).status_code == 400
    assert ar_repo.next_suffix(app.state.database, "60", rn) == 2   # only the one real CR

def test_suffix_is_recomputed_at_submit(tmp_path):
    app = _app(tmp_path); client = _login(app, "buyer")
    rn, _ = _family(app)
    page = client.get(f"/change-requests/new?running_no={rn}").text
    assert article_code("60", rn, 1) in page
    ar_repo.create_entry(app.state.database, prefix="60", running_no=rn, suffix=1, product="other user")
    r = _raise(client, rn)
    assert r.headers["location"]
    doc = doc_repo.get_document(app.state.database, int(r.headers["location"].rsplit("/", 1)[1]))
    assert doc["code"] == article_code("60", rn, 2)

def test_warehouse_cannot_raise(tmp_path):
    app = _app(tmp_path)
    rn, _ = _family(app)
    assert _login(app, "wh").get(f"/change-requests/new?running_no={rn}").status_code == 403
    assert _raise(_login(app, "wh"), rn).status_code == 403
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest tests/test_change_requests_web.py -v`
Expected: FAIL with 404s (routes missing).

- [ ] **Step 3: Implement the routes**

`GET /new`: `require_role(WRITE_ROLES)`; `ctx = repo.family_context(db, running_no)` or `_not_found` ("Product family not found."); `values` defaults: `date_raised=today ISO`, `project=ctx["project"]`, `customer=ctx["customer"] or ""`, `ilabs_contact=user.full_name or user.username`, `priority="normal"`, `baseline=[{"document_id": document_id or "", "rev": <that doc's current_rev or "">, "section": ""}]` padded to 3 rows; render `change_request_form.html` with `predicted_code=repo.next_cr_code(db, running_no)`, `candidates=repo.baseline_candidates(db, running_no)`, `customers=repo.customer_names(db)`.

`POST /new`, in this order:
1. Parse; rebuild `values`; `ctx` lookup (404 if none).
2. Validate: `title`, `requested_change`, `raised_by` required → 400 with messages "Give the change request a title." / "Describe the requested change." / "Say who raised the request." Baseline rows: drop rows with blank `document_id`; each remaining id must be in `{c["id"] for c in candidates}` else 400 "Affected documents must be non-retired documents in this family." `priority` not in (`normal`, `urgent`) → `normal`.
3. `code = repo.next_cr_code(db, running_no)`; build `ChangeRequestForm`; `blob = fill_change_request(form)` (template failure → 500 naturally; nothing allocated yet).
4. `ar_repo.create_entry(db, prefix=CHANGE_REQUEST_PREFIX, running_no=running_no, suffix=<suffix of code>, product=title, created_by=user.username, source="manual")`; on `DuplicateNumber` recompute `code` once and retry (regenerate the blob with the new number).
5. `doc_id = documents_repo.create_document(db, code=code, running_no=running_no, prefix="60", title=title, storage_kind="file", doc_type="change request", created_by=user.username)`.
6. Write the file: `documents_dir / str(doc_id) / f"{uuid4().hex}_{safe}"` where `safe = _sanitize(f"{code} {title}.docx")`; `rel_path` relative to `documents_dir`; `documents_repo.add_file_revision(db, doc_id, rev="A", filename=safe, rel_path=rel_path, byte_size=len(blob), content_type=<docx type>, uploaded_by=user.username, notes="Generated from the CR form template")`.
7. `repo.create_change_request(db, document_id=doc_id, head=..., section1=..., baseline=...)` with `baseline_rev` taken from the posted `baseline_rev[i]` (falls back to the candidate's `current_rev`).
8. `303 → /documents/{doc_id}`.

- [ ] **Step 4: Write the template**

`change_request_form.html` extends `base.html`. Panel with `<h1>Raise change request</h1>`, note "Class 60 · will be numbered `{{ predicted_code }}` in family {{ '%05d'|format(ctx.running_no) }}". A `<form method="post" action="/change-requests/new">` with hidden `running_no`; fieldsets **Head** (two-column grid of the head fields; `customer` is `<input list="customers">` + `<datalist id="customers">`; `priority` as two radios labelled `Normal` / `Urgent`) and **1 Requested change** (title; a 3-row table of affected documents, each row `<select name="baseline_document_id">` with a blank option + candidates `{{ c.code }} — {{ c.title }}`, `<input name="baseline_rev">`, `<input name="baseline_section">`; then the five textareas). Submit `<button type="submit" class="act-btn">Raise change request</button>`, cancel link back to `/article-register/{{ ctx.running_no }}`. Error in `.badge.bad` block. No `<style>` block.

- [ ] **Step 5: Run the tests and the full suite**

Run: `uv run pytest -q`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add src/partpilot/web/features/change_requests tests/test_change_requests_web.py
git commit -m "Change requests: Raise form allocates 60-<family>-<n>, generates the CR form as revision A"
```

---

### Task 5: Documents and Article Register integration — buttons, CR panel, delete blocker

**Files:**
- Modify: `src/partpilot/web/features/documents/router.py:273-283` (`detail`), `:400-412` (`delete`)
- Modify: `src/partpilot/web/features/documents/templates/document_detail.html:19-30` (act-bar), new panel block before the `Revisions` heading at `:41`
- Modify: `src/partpilot/web/features/documents/templates/documents_list.html:11-14`
- Modify: `src/partpilot/web/features/article_register/templates/article_register_detail.html:78-86`
- Test: `tests/test_change_requests_web.py`

**Interfaces:**
- Consumes: `change_requests.repo.get_for_document`, `blocking_change_requests` (lazy import inside the documents router functions, same style as `_create_stub_documents`).
- Produces: `detail` context gains `change_request` (dict | None) and `can_raise` (bool: `can_edit and doc.prefix != CHANGE_REQUEST_PREFIX and not doc.retired`).

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_change_requests_web.py`:

```python
def test_document_page_offers_raise_button_and_cr_page_shows_panel(tmp_path):
    app = _app(tmp_path); client = _login(app, "buyer")
    rn, sch = _family(app)
    sch_page = client.get(f"/documents/{sch}").text
    assert f'href="/change-requests/new?running_no={rn}&document_id={sch}"' in sch_page
    assert "Raise change request" in sch_page
    r = _raise(client, rn, baseline_document_id=[str(sch)], baseline_rev=["B"], baseline_section=["sheet 3"])
    cr_page = client.get(r.headers["location"]).text
    assert "Change request" in cr_page and "Anna, Slice AB" in cr_page and "Raised" in cr_page
    assert article_code("54", rn, 1) in cr_page and "sheet 3" in cr_page
    assert "Raise change request" not in cr_page          # a CR is not itself a baseline

def test_family_and_list_pages_offer_entry_points(tmp_path):
    app = _app(tmp_path); client = _login(app, "buyer")
    rn, _ = _family(app)
    assert f"/change-requests/new?running_no={rn}" in client.get(f"/article-register/{rn}").text
    assert 'href="/change-requests"' in client.get("/documents").text

def test_deleting_a_baseline_document_is_blocked_but_cr_delete_cascades(tmp_path):
    app = _app(tmp_path); buyer = _login(app, "buyer"); boss = _login(app, "boss")
    rn, sch = _family(app)
    r = _raise(buyer, rn, baseline_document_id=[str(sch)], baseline_rev=["B"], baseline_section=[""])
    cr_doc = int(r.headers["location"].rsplit("/", 1)[1])
    blocked = boss.post(f"/documents/{sch}/delete", follow_redirects=False)
    assert blocked.status_code == 400 and article_code("60", rn, 1) in blocked.text
    assert doc_repo.get_document(app.state.database, sch) is not None
    assert boss.post(f"/documents/{cr_doc}/delete", follow_redirects=False).status_code == 303
    assert cr_repo.get_for_document(app.state.database, cr_doc) is None
    assert boss.post(f"/documents/{sch}/delete", follow_redirects=False).status_code == 303
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest tests/test_change_requests_web.py -k "offers or blocked" -v`
Expected: FAIL (missing markup; delete returns 303 instead of 400).

- [ ] **Step 3: Implement**

- `documents.router.detail`: lazy-import `cr_repo`; add `"change_request": cr_repo.get_for_document(db, document_id)`, `"can_raise": ...` to the context.
- `documents.router.delete`: before `repo.delete_document`, `blockers = cr_repo.blocking_change_requests(db, document_id)`; if any → `_error(request, f"Referenced by change request {', '.join(blockers)}. Retire the document instead, or delete the change request first.", 400)`.
- `document_detail.html`: in the act-bar add `{% if can_raise %}<a href="/change-requests/new?running_no={{ doc.running_no }}&document_id={{ doc.id }}" class="act-btn">Raise change request</a>{% endif %}` as the first button. Before the `Revisions` heading: `{% if change_request %}` a `<h2>Change request</h2>` panel: a two-column definition table with Status (`Raised` capitalised from the stored value), Date raised, Priority, Decision needed by, Raised by, iLabs contact, Customer, Project, Contract reference; then a small table "Affected baseline documents" (Number as `<a href="/documents/{{ b.document_id }}">`, Title, Revision, Section); then the five section-1 texts as labelled `<p class="note">` blocks with `white-space:pre-line`. `{% endif %}`.
- `documents_list.html` act-bar: render the `.act-bar` for every user; keep `{% if can_edit %}` around the `New document` link only, and add `<a href="/change-requests" class="act-btn secondary">Change requests</a>` after it.
- `article_register_detail.html` Documents header: next to `＋ New document` add `<a class="act-btn" href="/change-requests/new?running_no={{ running_no }}">Raise change request</a>` inside the `{% if can_edit %}`.

- [ ] **Step 4: Run the tests and the full suite**

Run: `uv run pytest -q`
Expected: PASS.

- [ ] **Step 5: Manual, design rules, commit**

`docs/user-manual.md` Documents chapter: new `### Change requests` after `### Revisions`:
- what a CR is (one requested change to a frozen baseline), class `60`, numbered `60-<family>-<n>`;
- **"Raise change request"** on a document page or a family page; the head pre-fills (project, customer, iLabs contact, date); fill in **Raised by**, **Priority**, **Decision needed by**, **Contract reference**, **Title**, the affected baseline documents and section 1 texts;
- saving generates the CR form (Word) as revision **A**; later states of the form are added with **Upload new revision**; the **Change request** panel on the document page shows the registered details; status is `Raised` and is not editable in this release;
- a document referenced by a change request cannot be deleted while the CR exists.

`docs/design-rules.md` change log: `- **2026-12-15** — Change requests: "Raise change request" is a primary `.act-btn` on document and family pages; the CR panel on a document page is a plain definition table above Revisions.`

Banner: `🟥 **⚠ SYSTEM BEHAVIOUR CHANGE:** deleting a document that a change request lists as its baseline is now refused.`

```bash
git add -A src docs
git commit -m "Documents: Raise change request buttons, change-request panel, baseline delete guard; manual, design rules"
```

---

### Task 6: The change-request register page

**Files:**
- Modify: `src/partpilot/web/features/change_requests/router.py`
- Create: `src/partpilot/web/features/change_requests/templates/change_requests_list.html`
- Test: `tests/test_change_requests_web.py`

**Interfaces:**
- Consumes: `repo.list_register(db, include_retired=...)`, `ar_repo.list_entries` or `get_family` for the family picker.
- Produces: `GET /change-requests?retired=1` → 200 register; `GET /change-requests/start` → 200 small form asking for the running number; `POST /change-requests/start` with `running_no` → `303` to `/change-requests/new?running_no=<n>` (400 re-render when the family does not exist).

- [ ] **Step 1: Write the failing tests**

```python
def test_register_lists_crs_with_columns_and_links(tmp_path):
    app = _app(tmp_path); client = _login(app, "buyer")
    rn, sch = _family(app)
    r = _raise(client, rn, decision_needed_by="2027-01-15")
    cr_doc = int(r.headers["location"].rsplit("/", 1)[1])
    page = client.get("/change-requests").text
    for s in [article_code("60", rn, 1), "Move J7 to the board edge", "GW motherboard",
              "Anna, Slice AB", "2026-12-15", "Raised", "2027-01-15", f'href="/documents/{cr_doc}"']:
        assert s in page, s
    assert "Raise change request" in page
    doc_repo.set_retired(app.state.database, cr_doc, True)
    assert article_code("60", rn, 1) not in client.get("/change-requests").text
    assert article_code("60", rn, 1) in client.get("/change-requests?retired=1").text

def test_register_start_redirects_to_family_form(tmp_path):
    app = _app(tmp_path); client = _login(app, "buyer")
    rn, _ = _family(app)
    r = client.post("/change-requests/start", data={"running_no": rn}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/change-requests/new?running_no={rn}"
    assert client.post("/change-requests/start", data={"running_no": 99999}, follow_redirects=False).status_code == 400

def test_register_readable_by_warehouse(tmp_path):
    app = _app(tmp_path)
    assert _login(app, "wh").get("/change-requests").status_code == 200
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest tests/test_change_requests_web.py -k register -v`
Expected: FAIL with 404.

- [ ] **Step 3: Implement**

Routes `GET ""` (`require_user`; context `rows`, `include_retired`, `can_edit`), `GET /start` and `POST /start` (`require_role(WRITE_ROLES)`; validate with `repo.family_context`; error "No product family has running number NNNNN."). Register the routes **before** any `/{id}` routes (none exist yet, but keep `/start` and `/new` above future parametrised paths).

`change_requests_list.html`: `<h1>Change requests</h1>`, note "Class 60 — one request per change to a frozen baseline, numbered inside the product's family. The form itself lives on the document page.", act-bar with `<a href="/change-requests/start" class="act-btn">Raise change request</a>` (when `can_edit`) and `<a href="/documents" class="act-btn secondary">Documents</a>`; `show retired` checkbox form as on the Documents list; table columns `Number | Title | Project | Raised by | Date raised | Status | Decision needed by | Rev | ` + a row button `<button type="button" class="ghost" onclick="location.href='/documents/{{ r.document_id }}'">Open</button>`. Status rendered `{{ r.status|capitalize }}`. Retired rows at `opacity:.55` with line-through on the number.

`change_request_start.html` (tiny): one `running_no` number input, submit `Continue`, cancel to `/change-requests`.

- [ ] **Step 4: Run the tests and the full suite**

Run: `uv run pytest -q`
Expected: PASS.

- [ ] **Step 5: Manual + commit**

Add to the manual's `### Change requests`: **"Change requests"** on the Documents page opens the register (number, title, project, raised by, date raised, status, decision needed by); **"Raise change request"** there asks for the family's running number first.

```bash
git add -A src docs tests
git commit -m "Change requests: register page with retired toggle and start-from-running-number entry"
```

---

### Task 7: Final verification and restart note

- [ ] **Step 1: Full suite**

Run: `uv run pytest -q`
Expected: all pass; note the count.

- [ ] **Step 2: Smoke the real app on a scratch DB**

Run: `uv run partpilot serve --scratch-db --port 8010` (see memory note: a worktree needs `.env` symlinked). Log in, open a family with a `54` document, press **Raise change request**, submit, download revision A and confirm Word opens it with the head and section 1 filled. Stop the server.

- [ ] **Step 3: Tell the user**

Report test count, the banner items from Tasks 1 and 5, and that production needs `sudo systemctl restart partpilot.service` (new dependency `python-docx` is installed into `.venv` by `uv sync`, which must run on the production checkout before the restart).
