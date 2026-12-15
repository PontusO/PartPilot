# Change Requests — design

*2026-12-15. Brainstormed with Pontus; decisions marked "theirs" came from the conversation, decisions
marked "my call" are the designer's defaults and can be overridden.*

## Intent and why

A customer rings and asks to move a connector or lengthen a PCB. Today that request is recorded as a
revision line inside the schematic or layout source file and nothing else. The request, who raised it,
why, and what was decided get lost or forgotten.

iLabs has a paper process for this: the **Change Request form** (`iLabs_Change_Request_Form_RevA.docx`,
one form per requested change to an agreed baseline, four sections: Requested change / Impact
assessment / Decision / Implementation and closure, plus a process page). PartPilot should become the
**CR register** the form's process page talks about: the place a CR is numbered, registered, tied to
the baseline document it affects, and kept forever.

This round is the **basic functionality**: register a CR, number it, generate the form pre-filled with
the head and section 1, store it as a controlled document. Status tracking of sections 2–4 is a later
round (theirs).

## Goals

- Register a change request against a product family and the baseline document(s) it affects.
- Give it a document number from the Article Register, class **60 — Change requests** (theirs).
- Generate the CR form as a `.docx` with the head and section 1 filled in, and store it as the CR
  document's first revision (theirs: "one-shot generation with the initial details").
- A CR **is a document**: it must be handled like any other document — revisions, download, edit
  title/notes, retire, delete, appears in the family panel on the Article Register page (theirs).
- Keep the blank form template in a dedicated templates area of the repo, not loose at the root
  (theirs).

## Non-goals (this round)

- Editing the CR's status in PartPilot after registration, or regenerating the form as sections 2–4
  are filled in. The form is generated once; later states of the form are uploaded by hand as new
  revisions through the ordinary **Upload new revision** flow.
- Impact assessment / decision / closure fields in PartPilot.
- Linking a later document revision back to the CR that caused it.
- E-mailing the form to the customer.

## Anti-goals

- A parallel "change requests" table that duplicates what `documents` already stores (title, code,
  revisions, retired). CR-specific data is a *side table* keyed to the document, nothing more.
- Any numbering scheme other than the Article Register's `PREFIX-NNNNN-S`. The form's process page
  mentions `CR-<project>-<nnn>`; that text is superseded by this design and the template's process
  page should be edited to say `60-<family>-<n>` (my call; see "Template changes").
- Forking the Documents create path. The CR flow calls the same repo functions
  (`ar_repo.create_entry`, `repo.create_document`, `repo.add_file_revision`).

## Numbering (theirs)

- New Article Register prefix **`60`**, label **"Change requests"**, category `document`. Added by a
  new `article_register` migration (never edit the seed migration). It then appears automatically in
  `documents.repo.document_prefixes()` and the Documents class filter.
- **The Raise flow is the only way a class-60 number comes into being** (my call). Because category
  `document` plugs prefix 60 into every existing document-class pathway, those pathways must exclude
  it explicitly, the way `SOFTWARE_PREFIX` is special-cased today:
  - Documents **"New document"** class picker: 60 is not offered.
  - Article Register **New product / From template / Add lines / template editor** prefix pickers
    (`prefixes_grouped()`): 60 is not offered, and `_create_stub_documents` never stubs a 60 line.
  - **Duplicate entry** on a 60 line is refused.
  - Family page per-line **"Create document"** button is hidden for 60 lines (a CR document that was
    deleted leaves its number allocated, like any document; that number stays empty).
  Filtering, listing, the family panel and the CR register still see 60 as a document class. A
  single constant `CHANGE_REQUEST_PREFIX = "60"` lives next to `SOFTWARE_PREFIX`.
- A CR is numbered **inside the product family**: `60-<family running no>-<n>` where `n` is the next
  free suffix for prefix 60 in that family (`ar_repo.next_suffix(db, "60", running_no)`). So
  `60-00123-2` is the second CR ever raised on product family 00123. A CR never gets a fresh running
  number.
- Allocation happens at submit (same as Documents: recompute at submit, no stale reservations).

## Data model

### `article_prefixes`

One new row: `('60', 'Change requests', 'document')`. Migration in the `article_register` feature.

### `documents` / `document_revisions`

Unchanged. The CR row has `prefix = '60'`, `storage_kind = 'file'`, `doc_type = 'change request'`
(my call: a fixed tag so lists can recognise CRs without joining the side table). Revision `A` is the
generated form.

### `change_requests` (new side table, owned by the new feature)

```
CREATE TABLE change_requests (
    id                  INTEGER PRIMARY KEY,
    document_id         INTEGER NOT NULL UNIQUE REFERENCES documents(id) ON DELETE CASCADE,
    -- head of the form
    raised_by           TEXT,            -- "Name and company", free text
    ilabs_contact       TEXT,            -- defaults to the registering user's full name (or username)
    customer            TEXT,            -- resolved from the family's customer prefix; editable free text
    project             TEXT,            -- family product name; editable free text
    priority            TEXT NOT NULL DEFAULT 'normal' CHECK (priority IN ('normal','urgent')),
    decision_needed_by  TEXT,            -- ISO date or NULL
    contract_reference  TEXT,
    status              TEXT NOT NULL DEFAULT 'raised',   -- forward-compatible; not editable this round
    date_raised         TEXT NOT NULL,   -- ISO date
    -- section 1
    baseline_today      TEXT,            -- "What the baseline says today"
    requested_change    TEXT,
    reason_benefit      TEXT,
    consequence         TEXT,            -- "Consequence if the change is not made"
    attachments_note    TEXT,
    created_at          TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at          TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE change_request_documents (
    change_request_id   INTEGER NOT NULL REFERENCES change_requests(id) ON DELETE CASCADE,
    document_id         INTEGER NOT NULL REFERENCES documents(id),
    -- snapshot of the revision that was current when the CR was raised; the baseline stays in force
    baseline_rev        TEXT,
    section             TEXT,            -- free text: "§4.2", "sheet 3", "J7"
    sort_order          INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (change_request_id, document_id)
);
```

The CR's title lives in `documents.title` (the form's "Title: one line that names the change").

`documents` is referenced by the new tables, so the new feature must be registered **after**
`documents` in `FEATURES`. Deleting a CR document cascades to the side rows; deleting a *baseline*
document that a CR references must be blocked. Documents has no blocker check today
(`repo.delete_document` returns the file paths to remove from disk, nothing else), so one has to be
added: the delete route refuses with "Referenced by change request 60-00123-2" when a
`change_request_documents` row points at the document. Whether that is a query in the documents repo
or a hook the new feature registers is the builder's choice.

## Feature module

New feature `web/features/change_requests/` with the conventional layout (`feature.py`, `router.py`,
`repo.py`, `migrations.py`, `templates/`, plus `form_fill.py` for the docx generation). Registered after
`documents`. Roles: same as Documents — create needs `PURCHASE_ROLES` (admin, purchasing); anyone who
can see Documents can see CRs (my call).

**Nav:** no separate top-level nav entry. CRs are reached through Documents (my call — "handled like
any other document"). The Documents nav stays where it is.

### Routes

| Route | What |
|---|---|
| `GET /change-requests/new?running_no=…&document_id=…` | The **Raise change request** form, pre-filled from the family and (optionally) one affected document. |
| `POST /change-requests/new` | Validate, allocate `60-<family>-<n>`, create document + side rows, generate docx, store as revision A, redirect to `/documents/<id>`. |
| `GET /change-requests` | The CR register: Documents list filtered to class 60 with CR columns. May also be the Documents list page with `prefix=60` rendering extra columns — builder's choice, but the URL `/change-requests` must exist. |

The CR's detail page **is** the document detail page `/documents/<id>`. When the document is a CR, the
page shows an extra **Change request** panel above the revisions: raised by, iLabs contact, customer,
project, priority, decision needed by, contract reference, status, date raised, the affected baseline
documents (as buttons to their detail pages), and section 1 texts. Read-only this round, except
through the normal **Edit** which keeps editing title/type/notes only.

### Entry points (buttons)

Per `docs/design-rules.md` — real buttons, action bar pattern:

- Document detail page (any non-CR, non-retired document): **"Raise change request"** in the action
  bar → `/change-requests/new?running_no=<doc.running_no>&document_id=<doc.id>`.
- Article Register family page: **"Raise change request"** next to the existing **"Create document"**
  → `/change-requests/new?running_no=<n>`.
- Documents list action bar: **"Change requests"** (opens `/change-requests`) and on that register
  page, **"+ Raise change request"** (which asks for the family first since there is no context).

### The Raise form

Head, pre-filled where possible:

| Field | Pre-fill | Editable |
|---|---|---|
| CR number | shown as "will be `60-<family>-<n>`" (computed for display; recomputed at submit) | no |
| Date raised | today | yes |
| Project | family product name: the `product` of the family's first non-null-prefix entry in `ar_repo.get_family()`, with a template-line label tail (" – Schematic" and the like, see `codes.compose_description`) stripped | yes |
| Customer | the label of the family's customer-category prefix (codes 01–89 with `category = 'customer'`) if the family has one, else blank. Free text with a `<datalist>` of Contacts `kind = 'customer'` names so the usual customers are one keystroke away (my call: most families have no customer prefix, so the pre-fill alone would leave the field blank most of the time). Stored as text. | yes |
| Raised by | blank | yes (required) |
| iLabs contact | logged-in user's `full_name`, falling back to username | yes |
| Priority | Normal | yes |
| Decision needed by | blank | yes |
| Contract reference | blank | yes |

Section 1:

| Field | Notes |
|---|---|
| Title | required; becomes `documents.title` and the form's Title cell |
| Affected baseline documents | 0–3 rows (the form has 2 blank rows; the generator adds rows if needed). Each row: a `<select>` of **non-retired, non-CR documents in the same family**, revision (pre-filled with that document's current revision label, editable), section (free text). The `document_id` query param pre-selects row 1. |
| What the baseline says today | textarea |
| Requested change | textarea, required (my call: a CR with no requested change is meaningless) |
| Reason and benefit | textarea |
| Consequence if the change is not made | textarea |
| Attachments | textarea (a note listing files/messages; actual files are uploaded as further revisions or separate documents) |

Validation errors re-render the form with values kept, same pattern as Documents.

### Form generation (`form_fill.py`)

- Dependency: **`python-docx`** (add to `pyproject.toml`; `uv lock`). My call; it is the standard
  library for this and the template is a plain table-based docx with no content controls.
- Template path: `templates/documents/iLabs_Change_Request_Form_RevA.docx` at the repo root, resolved
  like `config/` is (`PROJECT_ROOT / "templates"`). Move the file there (it is untracked today; the
  move is the first time it is committed). (Theirs:
  "put the template in a space for templates"; the exact folder is my call.) The directory is for
  document templates only; Jinja templates stay where they are.
- Filling strategy: locate cells **by label text**, never by hard-coded table index, so a Rev B of the
  template that reorders tables still works. Template layout as of Rev A (for the builder's reference):
  - Table 0, rows: `CR number | _ | Date raised | _`, `Project | _ | Customer | _`,
    `Raised by | "Name and company" | iLabs contact | _`, `Priority | "☐ Normal ☐ Urgent" | Decision
    needed by | _`, `Contract reference | hint`, `Status | "☐ Raised ☐ In assessment …"`.
  - Table 1: `Title | hint`. Table 2: header row then two blank 4-col rows for baseline documents.
  - Tables 3–6: a label row then one hint/blank row (write into the second row's cell).
  - Table 7: `Attachments | hint`.
  - Header: "Change Request · CR number: ____" → replace the underscores with the CR number.
  - Footer: "Change request form, document number to be assigned, Rev A." → leave as is (that is the
    template's own document number, not the CR's).
- Writing into a cell **replaces** the hint text (hints are grey placeholder text; the builder should
  preserve the cell's run formatting but drop the hint styling if it is a distinct style — if that is
  awkward, plain text is acceptable).
- Checkboxes: replace `☐ Normal` with `☑ Normal` (or `☐ Urgent` → `☑ Urgent`); set `☑ Raised` on
  the status line.
- Baseline document rows: write `<code> | <rev> | <section>` per affected document; the first column
  stays blank (it is the row label column). If more than 2 rows are needed, copy the last row.
- Output filename: `<code> <title>.docx` sanitised the way Documents sanitises upload names, e.g.
  `60-00123-2 Move J7 to the board edge.docx`. Stored via the existing `_save_upload`/`_move_into_doc`
  path (or an equivalent that writes bytes directly under `data/documents/<doc_id>/`), revision `A`,
  `content_type` `application/vnd.openxmlformats-officedocument.wordprocessingml.document`.
- Generation happens **before** allocation so a template error leaves no orphan number (mirrors the
  Documents "stage upload before allocate" rule).

### Template changes (theirs: "update to the new 60-<family>-<n> format")

Edit the process page of the Rev A template (becomes **Rev B**, dated the day of the change, "Numbering
changed to Article Register class 60" in its revision history): step 2 "Register" should read
"Gives the request its number (`60-<family>-<n>`, the next change request in the product's Article
Register family), registers it in PartPilot and confirms receipt…". The header/footer stay. Keep the
file name's `Rev` in step with the content: `iLabs_Change_Request_Form_RevB.docx`, and make the
template path a single constant so a later Rev C is a one-line change.

### Documents feature changes

- Detail page: **"Raise change request"** button; **Change request** panel when the document is a CR.
- List page: **"Change requests"** button; when `prefix=60` (or on `/change-requests`) show the CR
  columns: number, title, project, raised by, date raised, status, decision needed by.
- `delete_document` blockers: a document referenced by `change_request_documents` cannot be deleted
  (message: "Referenced by change request 60-00123-2").
- `document_prefixes()` needs no change; `60` is category `document`.

### Article Register changes

- Migration adding prefix 60.
- Family page: **"Raise change request"** button.
- Family panel already lists documents by running number, so CRs appear there with no change.

### Home / stats

No new home card this round (my call).

## User manual and design rules

- `docs/user-manual.md`, **Documents** chapter: new section **"Change requests"** describing the
  class-60 numbering, the Raise form, what gets pre-filled, that the form is generated once and later
  states are uploaded as revisions, and the three entry points. Quote button labels exactly.
- `docs/design-rules.md` change log: note the "Raise change request" button and the CR panel if any
  new UI convention is introduced (probably none).

## Tests

- Migration adds prefix 60; `document_prefixes()` includes it.
- `next_suffix` numbering: second CR on a family gets suffix 2; CR never allocates a new running no.
- Raise flow creates `documents` + `change_requests` + `change_request_documents` rows and a revision
  A file that is a valid docx containing the CR number, title and the baseline document codes
  (unzip and grep `word/document.xml`, or read back with python-docx).
- Checkbox ticking: `☑ Urgent` present and `☐ Urgent` absent when priority is urgent.
- Pre-fill: customer resolves from the family's customer prefix; project from the product name;
  iLabs contact from the user's full name.
- Validation: missing title / requested change / raised by re-renders with error and allocates
  nothing.
- Deleting a baseline document referenced by a CR is blocked; deleting the CR document cascades.
- The affected-document picker excludes retired documents and other CRs.
- Prefix 60 is absent from the Documents "New document" class picker and from the Article Register
  prefix pickers; `_create_stub_documents` skips 60 lines; duplicating a 60 line is refused.
- The CR panel and register recognise a CR by its `change_requests` side row, not by `doc_type`
  (the tag is user-editable).
- Role gating: warehouse user gets 403 on `POST /change-requests/new`.

## Left to the builder

- Whether `/change-requests` is its own template or the Documents list template with a CR mode.
- Exact docx manipulation details (run formatting, row copying) as long as the label-based strategy
  and the tests above hold.
- How the delete-blocker hook is wired between the two features.
- Layout details of the Raise form and the CR panel, within `docs/design-rules.md`.

## Open for Pontus

None. The template question (edit the process page to the new numbering and bump to Rev B) was
answered yes on 2026-12-15.
