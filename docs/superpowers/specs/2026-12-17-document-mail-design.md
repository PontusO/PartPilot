# Sending documents by mail — design

Date: 2026-12-17. Builds on the Change Requests work (branch `change-requests`,
spec `2026-12-15-change-requests-design.md`); start the branch from there.

## Intent

A customer asks for a change, an engineer raises a change request in PartPilot and the Word form
sits as revision A on the document page. Today the next step is manual: download the file, open
a mail client, attach it, find the customer's address, type a subject. The same happens for
drawings, specifications and every other controlled document that must reach a customer.

PartPilot should send the document itself. A **Send** button on each revision opens a dialog with
To, Cc, Subject and Body prefilled, attaches that revision's file and sends it from the company
mailbox. Every send is recorded against the document, so anyone can see that the customer has had
revision A on a given day. Because only registered revisions can be sent, what leaves the system is
always a controlled document.

## Goals

- Send any file revision of any document, from the document page, in one dialog.
- Recipients are free text: any address, several addresses, not limited to contacts on file.
- The mail leaves from the shared company mailbox; replies go to the person who sent it.
- Each successful send is logged on the document (when, which revision, to whom, by whom).
- Mail settings live in `.env`; Setup & Tools shows whether mail is configured and can send a test.

## Non-goals (this round)

- Inbound mail, reading replies, threading, or tracking delivery/opens.
- HTML mail, per-customer templates, signatures beyond the standard body text.
- Attaching several revisions or several documents to one mail.
- A send queue, retries or scheduled sending. A send is synchronous; it succeeds or shows an error.
- Changing who can create documents or how revisions work.

## Decisions taken in the conversation

| Decision | Settled as |
|---|---|
| Transport | SMTP through one.com, as the shared mailbox `info@invector.se`. |
| Scope | Every document, not only change requests. |
| Recipient | Free-text To field; prefill is a convenience only. |
| Replies | Reply-To is the sending user. User accounts gain an **Email** field. |
| Record | A sent log on the document page. |
| Config | `.env` keys, populated by the user; Setup & Tools shows status and sends a test mail. |

## Builder's calls (made by the designer, open to challenge)

- **Roles.** Send needs the Documents write roles (`admin`, `purchasing`). Others see no button.
- **Retired documents** show no Send button and the route refuses with 400 "Retired documents can't
  be sent." A retired document is by definition not the one the customer should have.
- **Link revisions** (GitHub etc.) can be sent too: the body carries the URL, nothing is attached.
- **Cc** defaults to the sender's own address when known, so they keep a copy in their mailbox.
- **No sender email** does not block sending. The dialog shows a note and replies go to the shared
  mailbox.
- **Plain text** body only.
- **Dialog, not a page.** One modal on the document page, filled per row from data attributes. The
  modal CSS currently private to the Contacts page is promoted to the shared base stylesheet.

## Configuration

`.env` (keys added now, values filled by the user; `.env.example` documents them):

```
# Outgoing mail (Documents → Send). Leave SMTP_HOST blank to disable sending.
SMTP_HOST=send.one.com
SMTP_PORT=465                 # 465 = implicit TLS; 587 = STARTTLS
SMTP_USER=info@invector.se
SMTP_PASSWORD=
MAIL_FROM=info@invector.se
MAIL_FROM_NAME=Invector Labs
```

`src/partpilot/mail.py` (new, outside the web layer like `fortnox/` and `woocommerce/`):

- `MailSettings(host, port, user, password, from_addr, from_name)` with `from_env()` (calls
  `load_dotenv()` like the other credential loaders) and `configured` = host and from_addr non-empty.
- `send_mail(settings, *, to: list[str], cc: list[str], reply_to: str | None, subject: str,
  body: str, attachment: Attachment | None) -> None` where `Attachment(filename, data: bytes,
  content_type)`. Builds an `email.message.EmailMessage`, `From` as `"<from_name>" <from_addr>`,
  `Reply-To` when given, `Date` and `Message-ID` set. Port 465 → `smtplib.SMTP_SSL`; any other
  port → `smtplib.SMTP` + `starttls()`. Logs in when `user` is non-empty. Timeout 30 s.
- `MailError(str)` wraps `smtplib.SMTPException`, `OSError`/`socket.timeout` and "not configured".
  The message is user-readable ("Mail server refused the login", "Could not reach send.one.com").
- `parse_addresses(text) -> list[str]`: split on commas, semicolons and whitespace; each must
  match `^[^@\s]+@[^@\s]+\.[^@\s]+$`; raise `ValueError` naming the first bad address.
- Tests inject a fake SMTP class (monkeypatch `smtplib.SMTP_SSL`/`smtplib.SMTP`) that records the
  message; nothing touches the network.

## Users: email address

`users.email TEXT NOT NULL DEFAULT ''`, added in `auth.py:_init_schema` with the same additive
`ALTER TABLE` pattern used for `full_name` (the users table is not under the feature migration
runner). `User.email`, `UserStore.set_email(user_id, email)`, `create_user(..., email="")`.

Setup → Users: the add-user form gains an **Email** input; each user row gains an inline form
`POST /setup/users/{id}/email` with the current email and a **Save** button (`button.ghost`).
Non-empty values must pass `parse_addresses` with exactly one address, else 400 "Enter one email
address, like name@invector.se."

## Data model

New documents migration (next version after the shipped ones):

```sql
CREATE TABLE document_mails (
    id           INTEGER PRIMARY KEY,
    document_id  INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    revision_id  INTEGER NOT NULL REFERENCES document_revisions(id) ON DELETE CASCADE,
    rev          TEXT NOT NULL,            -- label at send time, survives relabelling
    to_addrs     TEXT NOT NULL,            -- comma-joined, as sent
    cc_addrs     TEXT NOT NULL DEFAULT '',
    reply_to     TEXT,
    subject      TEXT NOT NULL,
    body         TEXT NOT NULL,
    attachment   TEXT,                     -- filename sent, NULL for a link revision
    sent_by      TEXT NOT NULL,            -- username
    sent_at      TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX ix_docmail_document ON document_mails(document_id, sent_at);
```

Repo (`documents/repo.py`): `record_mail(db, **fields) -> int`, `list_mails(db, document_id)
-> list[dict]` newest first. `get_document` gains nothing; the router calls `list_mails`.

A row is written only after `send_mail` returned without error. A failed send records nothing.

## Routes (documents feature)

`POST /documents/{document_id}/revisions/{revision_id}/send` — `require_role(WRITE_ROLES)`.
Form fields: `to`, `cc`, `subject`, `body`.

1. 404 if document or revision missing or revision not of this document.
2. 400 "Retired documents can't be sent." when `doc.retired`.
3. `parse_addresses(to)` must yield at least one address, else 400 "Enter at least one recipient
   address."; `cc` parsed the same way, may be empty. Bad address → 400 with `ValueError` text.
4. Subject non-blank, else 400 "Give the mail a subject." Subject capped at 200 characters.
5. Mail not configured → 400 "Mail isn't configured — set SMTP_HOST, MAIL_FROM and SMTP_PASSWORD in
   .env (Setup → Mail shows the current state)."
6. File revision: read bytes from `documents_dir / rel_path`; missing file → 400 "The file for
   revision X is missing on disk." Attachment name = `revision.filename`, content type =
   `revision.content_type` or `application/octet-stream`. Link revision: no attachment.
7. `send_mail(...)` with `reply_to = user.email or None`. `MailError` → 502 with the message.
8. `record_mail(...)` returns the new row id; 303 to `/documents/{id}?sent={mail_id}`. The page looks
   that row up (it must belong to this document, else the flash is skipped) and shows "Sent revision A
   to a@customer.se, b@customer.se" (the `.badge.ok` pattern). Nothing user-typed rides in the URL.

A send that succeeds and then fails to record is accepted as a rare unlogged send; the Send button
is disabled by script on submit so a double click cannot send twice. File revisions larger than
20 MB are refused before sending: 400 "The file is 25.3 MB; mails are limited to 20 MB."


Errors re-render the document page (status as above) with the modal open on that revision and
the posted values preserved, so the user corrects and resends without retyping.

`GET /documents/{document_id}` additionally passes:

- `mail_configured: bool`, `sender_email: str` (the logged-in user's email or ""),
- `customer_email: str` — the family's customer (Article Register prefix of category `customer`,
  as `change_requests.repo.family_context` finds it) matched by name, case-insensitively, to
  Contacts records of kind `customer`; the first such contact with a non-empty `email` supplies the
  value, else "". The contact field is free text; whatever it holds is prefilled and
  `parse_addresses` checks it on submit.
- per revision: `mail_subject` and `mail_body` prefills (below),
- `mails: list[dict]` from `list_mails`.

## Dialog

In the Revisions table, each row gets a **Send** `button.ghost` after Download, shown when
`can_edit and not doc.retired`. Clicking it fills and opens the single modal `#sendModal`:

- **To** (text, required) — prefilled with `customer_email`.
- **Cc** (text) — prefilled with `sender_email`.
- **Subject** — `"{code} rev {rev}: {title}"`, e.g. `60-00012-1 rev A: Move connector J7`.
- **Body** (textarea, 10 rows):

  ```
  Hello,

  Please find attached {code} rev {rev} – {title}.

  Best regards,
  {full_name or username}
  Invector Labs
  ```

  For a link revision the second paragraph reads
  `{code} rev {rev} – {title} is available at {external_url}.`

- Below the fields, a `.note` line: "Sent from info@invector.se. Replies go to you@…" or, when the
  sender has no email, "Sent from info@invector.se. Your account has no email address, so replies
  go to the shared mailbox — ask an admin to add one under Setup → Users."
- Footer: **Send** (`.act-btn`) and **Cancel** (`button.quiet`). The form posts to the row's send URL.

The server renders the finished per-row prefills (`data-subject`, `data-body`, `data-action`,
`data-rev`) on the row's Send button, Jinja-escaped; HTML attributes keep newlines, and tests can
assert on the body text in the page. A small inline script copies them into the form, sets the
action and shows the modal. On a server-side error (400 or 502) the full document page is rendered
with that status, the modal open (`style="display:flex"`) and all four posted values plus the
revision's action preserved.

The `.modal`, `.modal-card`, `.modal-head` rules move from `contact_detail.html` into `base.html`
(the Contacts page keeps working unchanged). Record this in `docs/design-rules.md` as the dialog
pattern, with a change-log entry.

## Sent log

Below the Revisions table a **Sent** section (table, same look): columns Sent, Rev, To, Cc, Subject,
By. Newest first. Empty state "Not sent yet." The CR panel, where present, stays above Revisions.

## Setup → Mail

Hub card "Mail" (icon ✉️) added to the hard-coded `TOOLS` list in the Setup & Tools router, which also
hosts `/setup/mail` and `/setup/users/{id}/email`; all gated by `SETUP_ROLES` (admin). Shows a definition list: Server (host:port),
Mailbox (user), From (`from_name <from_addr>`), Password (**set** / **not set**), State
(**Configured** / **Not configured**, badge). Below it a form **Send test mail** with a To field
(prefilled with the admin's own email) and a `.act-btn` **Send test mail**; it sends
subject `PartPilot test mail`, body `This is a test mail from PartPilot at <hostname>.` and shows
"Test mail sent to …" or the `MailError` text. No attachment, nothing recorded.

## Documentation

- `docs/user-manual.md`: Documents chapter gets **Sending a document by mail** (button, fields,
  prefills, who can send, retired rule, the Sent log). Setup chapter gets **Mail** and the Users
  **Email** field, including that replies go to the sender only when the account has an email.
- `README.md`: the `.env` section lists the SMTP/MAIL keys.
- `docs/design-rules.md`: dialog pattern + change-log line.
- 🟥 banner for: new table `document_mails`; users table gains `email`; outbound mail from the
  server is a new capability.

## Testing (never the network)

- `tests/test_mail.py`: settings from env (configured / not), `parse_addresses` good and bad input,
  `send_mail` builds the right headers and attachment and picks SSL vs STARTTLS by port, error
  wrapping into `MailError`.
- `tests/test_documents_web.py` (or a new `test_document_mail_web.py`): button shown/hidden by
  role and retired state; POST success records a row, redirects, flash text; monkeypatched
  `send_mail` captures to/cc/reply_to/subject/attachment; bad address, empty To, blank subject,
  not configured, missing file, `MailError` → expected statuses and messages, no row recorded;
  link revision sends URL in body with no attachment; customer email prefill; sent log renders.
- `tests/test_auth.py` (or existing users tests): email column, `set_email`, Setup → Users email
  form validation.
- Setup → Mail page renders state; test mail posts through the monkeypatched sender.

## Deployment note

After merge: `uv sync` is not needed (standard library only), fill the `.env` keys, then
`sudo systemctl restart partpilot.service`. The restart applies the documents migration and the
users column; a backup is written first. Outbound TCP to the SMTP host on 465 must be allowed from
the server.
