"""Fill the head, revision history and section 1 of the iLabs Change Request form (Word template, Rev E).

Pure module: a dataclass in, .docx bytes out. Everything is located by label text, never by table
index, so a re-laid-out template keeps working as long as the labels survive.
"""

from __future__ import annotations

import copy
import io
import re
from dataclasses import dataclass
from pathlib import Path

import docx
import docx.shared
import docx.table
from docx.oxml.ns import qn

from ....config import PROJECT_ROOT

CR_TEMPLATE: Path = PROJECT_ROOT / "templates" / "documents" / "iLabs_Change_Request_Form_RevE.docx"


@dataclass
class BaselineDoc:
    code: str
    rev: str | None
    section: str | None
    title: str | None = None   # fills the "Baseline document affected" column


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
    revision: str = "A"                 # the CR document's own revision label, shown in the head
    revision_date: str | None = None    # ISO date of that revision; defaults to date_raised
    revision_description: str = "First issue."   # the revision's line in the document's revision history


def _drop_hint_style(run) -> None:
    """The template's hint text is small grey italic; filled-in text should read as ordinary text."""
    if run.font.color is not None and run.font.color.rgb is not None and str(run.font.color.rgb) == "8A8A8A":
        run.font.italic = None
        run.font.color.rgb = None
        run.font.size = docx.shared.Pt(9)


_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _set_text(target, text: str | None) -> None:
    """Write text into a cell or paragraph's first run and drop the other runs (so the first run's
    formatting is kept). A cell keeps only its first paragraph."""
    text = _CONTROL_CHARS.sub("", text or "")
    paras = target.paragraphs if hasattr(target, "paragraphs") else [target]
    for extra in paras[1:]:
        extra._p.getparent().remove(extra._p)
    para = paras[0]
    if para.runs:
        para.runs[0].text = text
        _drop_hint_style(para.runs[0])
        for run in para.runs[1:]:
            run._r.getparent().remove(run._r)
    else:
        para.add_run(text)


def _unique_cells(row):
    """The row's cells with merged-cell repeats removed."""
    seen, out = set(), []
    for cell in row.cells:
        if id(cell._tc) not in seen:
            seen.add(id(cell._tc))
            out.append(cell)
    return out


def _value_cell_after(doc, label: str):
    """The cell right after the first cell whose stripped text equals `label`."""
    for table in doc.tables:
        for row in table.rows:
            cells = _unique_cells(row)
            for i, cell in enumerate(cells[:-1]):
                if cell.text.strip() == label:
                    return cells[i + 1]
    raise LookupError(f"change request template: no cell labelled {label!r}")


def _section_body(doc, label: str):
    """Body cell of a 2-row section table whose first row is the label."""
    for table in doc.tables:
        if len(table.rows) >= 2 and table.rows[0].cells[0].text.strip() == label:
            return table.rows[1].cells[0]
    raise LookupError(f"change request template: no section {label!r}")


def _tick(doc, marker: str, replacements: list[str]) -> None:
    """In the cell containing `marker`, turn each '☐ X' in `replacements` into '☑ X'."""
    for table in doc.tables:
        for row in table.rows:
            for cell in _unique_cells(row):
                if marker in cell.text:
                    text = cell.text
                    for word in replacements:
                        text = text.replace(f"☐ {word}", f"☑ {word}")
                    _set_text(cell, text)
                    return
    raise LookupError(f"change request template: no checkbox cell with {marker!r}")


def _fill_baseline(doc, baseline_docs: list[BaselineDoc]) -> None:
    table = next(t for t in doc.tables if t.rows[0].cells[0].text.strip() == "Baseline document affected")
    while len(table.rows) - 1 < len(baseline_docs):
        table._tbl.append(copy.deepcopy(table.rows[-1]._tr))
    for row, bd in zip(table.rows[1:], baseline_docs):
        for cell, value in zip(row.cells[0:4], (bd.title, bd.code, bd.rev, bd.section)):
            _set_text(cell, value)


def _fill_revision_history(doc, revision: str, date: str, description: str) -> None:
    """Fill the first row of the document's own revision history: the table right after the
    'Revision history' label (the template's own history, at the end, is labelled differently)."""
    body = doc.element.body
    for el in body.iterchildren():
        if el.tag == qn("w:p") and "".join(t.text or "" for t in el.iter(qn("w:t"))).strip() == "Revision history":
            tbl = el.getnext()
            if tbl is None or tbl.tag != qn("w:tbl"):
                break
            table = docx.table.Table(tbl, doc)
            for cell, value in zip(table.rows[1].cells, (revision, date, description)):
                _set_text(cell, value)
            return
    raise LookupError("change request template: no 'Revision history' table")


def _fill_header(doc, cr_number: str) -> None:
    for section in doc.sections:
        for para in section.header.paragraphs:
            if "CR number:" in para.text:
                _set_text(para, re.sub(r"_{3,}", lambda _m: cr_number, para.text))


def fill_change_request(data: ChangeRequestForm, template: Path = CR_TEMPLATE) -> bytes:
    doc = docx.Document(str(template))

    for label, value in [
        ("CR number", data.cr_number), ("Date raised", data.date_raised),
        ("Revision", data.revision), ("Revision date", data.revision_date or data.date_raised),
        ("Project", data.project), ("Customer", data.customer),
        ("Raised by", data.raised_by), ("iLabs contact", data.ilabs_contact),
        ("Decision needed by", data.decision_needed_by),
        ("Contract reference", data.contract_reference),
        ("Title", data.title), ("Attachments", data.attachments_note),
    ]:
        _set_text(_value_cell_after(doc, label), value)

    for label, value in [
        ("What the baseline says today", data.baseline_today),
        ("Requested change", data.requested_change),
        ("Reason and benefit", data.reason_benefit),
        ("Consequence if the change is not made", data.consequence),
    ]:
        _set_text(_section_body(doc, label), value)

    _fill_baseline(doc, data.baseline_docs)
    _fill_revision_history(doc, data.revision, data.revision_date or data.date_raised, data.revision_description)
    _tick(doc, "☐ Normal", ["Urgent" if data.priority == "urgent" else "Normal"])
    _tick(doc, "☐ Raised", ["Raised"])
    _fill_header(doc, data.cr_number)

    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()
