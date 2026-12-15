"""Change Requests feature schema: a side table per CR document and its baseline document rows."""

from __future__ import annotations

from ...core import Migration

MIGRATIONS = [
    Migration(
        version=1,
        name="change_requests",
        sql="""
        CREATE TABLE change_requests (
            id                  INTEGER PRIMARY KEY,
            document_id         INTEGER NOT NULL UNIQUE REFERENCES documents(id) ON DELETE CASCADE,
            -- head of the form
            raised_by           TEXT,            -- "Name and company", free text
            ilabs_contact       TEXT,
            customer            TEXT,            -- resolved from the family's customer prefix; editable
            project             TEXT,            -- family product name; editable
            priority            TEXT NOT NULL DEFAULT 'normal' CHECK (priority IN ('normal','urgent')),
            decision_needed_by  TEXT,            -- ISO date or NULL
            contract_reference  TEXT,
            status              TEXT NOT NULL DEFAULT 'raised',
            date_raised         TEXT NOT NULL,   -- ISO date
            -- section 1
            baseline_today      TEXT,
            requested_change    TEXT,
            reason_benefit      TEXT,
            consequence         TEXT,
            attachments_note    TEXT,
            created_at          TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at          TEXT NOT NULL DEFAULT (datetime('now'))
        );

        CREATE TABLE change_request_documents (
            change_request_id   INTEGER NOT NULL REFERENCES change_requests(id) ON DELETE CASCADE,
            document_id         INTEGER NOT NULL REFERENCES documents(id),
            -- snapshot of the revision current when the CR was raised
            baseline_rev        TEXT,
            section             TEXT,            -- free text: "§4.2", "sheet 3", "J7"
            sort_order          INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (change_request_id, document_id)
        );
        CREATE INDEX ix_crdocs_document ON change_request_documents(document_id);
        """,
    ),
]
