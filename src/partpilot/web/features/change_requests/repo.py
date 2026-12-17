"""Change Requests data access (raw sqlite3). CR documents themselves live in ``documents``."""

from __future__ import annotations

from ...core.db import Database
from ..article_register import repo as ar_repo
from ..article_register.codes import CHANGE_REQUEST_PREFIX, DESC_SEP, article_code
from ..contacts import repo as contacts_repo


def next_cr_code(db: Database, running_no: int) -> str:
    return article_code(CHANGE_REQUEST_PREFIX, running_no,
                        ar_repo.next_suffix(db, CHANGE_REQUEST_PREFIX, running_no))


def baseline_candidates(db: Database, running_no: int) -> list[dict]:
    """Non-retired, non-CR documents in the family, with their current revision label."""
    with db.connect() as conn:
        return [dict(r) for r in conn.execute(
            """SELECT d.id, d.code, d.title, r.rev AS current_rev
               FROM documents d
               LEFT JOIN document_revisions r ON r.document_id = d.id AND r.is_current = 1
               WHERE d.running_no = ? AND d.retired = 0 AND d.prefix <> ?
               ORDER BY d.code""",
            (running_no, CHANGE_REQUEST_PREFIX))]


def family_context(db: Database, running_no: int) -> dict | None:
    """Project name and customer for a family, or None when it has no coded entry."""
    coded = [e for e in ar_repo.get_family(db, running_no) if e.get("code")]
    if not coded:
        return None
    named = [e for e in coded if e.get("product")]
    project = ""
    if named:
        chosen = next((e for e in named if e["prefix"] == "98"),
                      sorted(named, key=lambda e: (e["prefix"], e["suffix"]))[0])
        project = (chosen["product"] or "").split(DESC_SEP)[0].strip()
    customer = next((e["prefix_label"] for e in coded if e.get("category") == "customer"), None)
    return {"running_no": running_no, "project": project, "customer": customer}


def customer_names(db: Database) -> list[str]:
    return [c["name"] for c in contacts_repo.list_contacts(db, kind="customer")]


def create_change_request(db: Database, *, document_id: int, head: dict, section1: dict,
                          baseline: list[dict]) -> int:
    with db.connect() as conn:
        cur = conn.execute(
            """INSERT INTO change_requests
                 (document_id, raised_by, ilabs_contact, customer, project, priority,
                  decision_needed_by, contract_reference, date_raised,
                  baseline_today, requested_change, reason_benefit, consequence, attachments_note)
               VALUES (:document_id, :raised_by, :ilabs_contact, :customer, :project, :priority,
                       :decision_needed_by, :contract_reference, :date_raised,
                       :baseline_today, :requested_change, :reason_benefit, :consequence,
                       :attachments_note)""",
            {"document_id": document_id,
             "raised_by": head.get("raised_by"), "ilabs_contact": head.get("ilabs_contact"),
             "customer": head.get("customer"), "project": head.get("project"),
             "priority": head.get("priority") or "normal",
             "decision_needed_by": head.get("decision_needed_by"),
             "contract_reference": head.get("contract_reference"),
             "date_raised": head["date_raised"],
             "baseline_today": section1.get("baseline_today"),
             "requested_change": section1.get("requested_change"),
             "reason_benefit": section1.get("reason_benefit"),
             "consequence": section1.get("consequence"),
             "attachments_note": section1.get("attachments_note")})
        cr_id = cur.lastrowid
        for i, b in enumerate(baseline):
            conn.execute(
                """INSERT INTO change_request_documents
                     (change_request_id, document_id, baseline_rev, section, sort_order)
                   VALUES (?, ?, ?, ?, ?)""",
                (cr_id, b["document_id"], b.get("baseline_rev"), b.get("section"), i))
        return cr_id


def get_for_document(db: Database, document_id: int) -> dict | None:
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM change_requests WHERE document_id = ?",
                           (document_id,)).fetchone()
        if row is None:
            return None
        cr = dict(row)
        cr["baseline"] = [dict(r) for r in conn.execute(
            """SELECT cd.document_id, d.code, d.title, cd.baseline_rev, cd.section
               FROM change_request_documents cd JOIN documents d ON d.id = cd.document_id
               WHERE cd.change_request_id = ? ORDER BY cd.sort_order""", (cr["id"],))]
        return cr


def list_register(db: Database, *, include_retired: bool = False) -> list[dict]:
    where = "" if include_retired else "WHERE d.retired = 0"
    with db.connect() as conn:
        return [dict(r) for r in conn.execute(
            f"""SELECT cr.id, cr.document_id, d.code, d.title, cr.project, cr.raised_by,
                       cr.date_raised, cr.status, cr.decision_needed_by, cr.priority,
                       d.retired, r.rev AS current_rev
                FROM change_requests cr
                JOIN documents d ON d.id = cr.document_id
                LEFT JOIN document_revisions r ON r.document_id = d.id AND r.is_current = 1
                {where}
                ORDER BY cr.date_raised DESC, d.code DESC""")]


def for_baseline(db: Database, document_id: int) -> list[dict]:
    """Change requests whose baseline lists this document, for the document page's linked list."""
    with db.connect() as conn:
        return [dict(r) for r in conn.execute(
            """SELECT cr.document_id, d.code, d.title, d.retired, cr.status, cr.priority,
                      cr.date_raised, cd.baseline_rev, cd.section
               FROM change_request_documents cd
               JOIN change_requests cr ON cr.id = cd.change_request_id
               JOIN documents d ON d.id = cr.document_id
               WHERE cd.document_id = ? ORDER BY d.code""", (document_id,))]


def blocking_change_requests(db: Database, document_id: int) -> list[str]:
    """Codes of the change requests whose baseline references this document."""
    with db.connect() as conn:
        return [r[0] for r in conn.execute(
            """SELECT DISTINCT d.code
               FROM change_request_documents cd
               JOIN change_requests cr ON cr.id = cd.change_request_id
               JOIN documents d ON d.id = cr.document_id
               WHERE cd.document_id = ? ORDER BY d.code""", (document_id,))]
