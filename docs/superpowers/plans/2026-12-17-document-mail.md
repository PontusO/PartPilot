# Sending Documents by Mail — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A "Send" button on every document revision that mails that revision from the company mailbox, with a prefilled dialog, Reply-To the sending user, and a Sent log on the document page.

**Architecture:** A small standard-library mail module (`partpilot/mail.py`) owns settings-from-env, address parsing and SMTP delivery. The Documents feature gains a `document_mails` table, a send route and the dialog; the user store gains an `email` column edited under Setup → Users; Setup & Tools gains a Mail page with a test send. The modal CSS used by Contacts is promoted to the shared base stylesheet.

**Tech Stack:** Python stdlib `smtplib` + `email.message.EmailMessage` (no new dependency), FastAPI + Jinja + raw sqlite3, pytest with monkeypatched SMTP classes.

**Spec:** `docs/superpowers/specs/2026-12-17-document-mail-design.md`

**Branch:** `document-mail`, split from `change-requests` (worktree `/home/service1/partpilot/.claude/worktrees/document-mail`). Baseline: 846 passed.

## Global Constraints

- Python commands run with `uv run`. Tests never hit the network: every test that reaches `send_mail` monkeypatches `smtplib.SMTP_SSL` / `smtplib.SMTP` (Task 1) or `partpilot.mail.send_mail` itself (later tasks). `load_dotenv()` never overrides variables already in the process, so tests pin mail state with `monkeypatch.setenv` (e.g. `SMTP_HOST=""` for "not configured"), even though the worktree has a real `.env` symlink.
- Commit after every task. Behaviour changes get the `🟥 **⚠ SYSTEM BEHAVIOUR CHANGE:**` banner in the terminal and a `docs/user-manual.md` edit in the same commit.
- UI follows `docs/design-rules.md`: real buttons in table rows (`button.ghost`), page actions as `.act-btn` / `.act-btn.secondary`, utility close/cancel as `button.quiet`, no new per-page `<style>` blocks.
- Never edit a shipped migration; add `Migration(version, name, sql)`.
- Env keys, exactly: `SMTP_HOST`, `SMTP_PORT` (default `465`), `SMTP_USER`, `SMTP_PASSWORD`, `MAIL_FROM`, `MAIL_FROM_NAME`. Configured = `SMTP_HOST` and `MAIL_FROM` both non-empty. Port `465` → `smtplib.SMTP_SSL`; any other port → `smtplib.SMTP` then `starttls()`. Login only when `SMTP_USER` is non-empty. Timeout 30 s.
- Address rule: split on commas, semicolons and whitespace; each token must match `^[^@\s]+@[^@\s]+\.[^@\s]+$`.
- Send roles: `WRITE_ROLES` of the documents router (admin, purchasing). Setup pages: `SETUP_ROLES` (admin).
- Attachment cap 20 MB (`20 * 1024 * 1024` bytes). Subject cap 200 characters; CR and LF in the subject are replaced by a space before sending.
- Exact user-facing copy is in each task; the manual quotes it verbatim.
- Commit trailer: blank line, then `Co-Authored-By: Claude Fable 5.1 <noreply@anthropic.com>`.

## Review Focus

Inputs the spec implies but no step would otherwise test; each has its test in the owning task.

1. **Display-name addresses** like `Anna <anna@kund.se>` typed into To — must be refused naming the bad token, not silently mangled (Task 1, `test_parse_addresses_rejects_display_name_form`).
2. **Header injection** — a subject containing `\r\n` must not become extra headers; the route folds line breaks to spaces (Task 4, `test_subject_newlines_are_folded`).
3. **Non-ASCII** in subject, body and attachment filename (`Ritning å.pdf`) must round-trip through the message (Task 1, `test_message_carries_utf8_subject_body_and_filename`).
4. **File gone from disk** for a revision that still has `rel_path` — 400 with the revision named, nothing sent, nothing recorded (Task 4, `test_missing_file_is_reported_not_sent`).
5. **Flash spoofing** — `?sent=` pointing at another document's mail row or at garbage must show no flash (Task 4, `test_sent_flash_ignores_foreign_or_bad_id`).

---

### Task 1: Mail module

**Files:**
- Create: `src/partpilot/mail.py`
- Create: `tests/test_mail.py`
- Modify: `README.md:240` (the `.env` row of the Configuration table — add `SMTP_*`, `MAIL_FROM`, `MAIL_FROM_NAME`)

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) class MailSettings: host: str; port: int; user: str; password: str; from_addr: str; from_name: str` with `@classmethod from_env(cls) -> MailSettings` (calls `load_dotenv()` first, like `DigiKeyCredentials.from_env`) and `@property configured -> bool`.
  - `@dataclass(frozen=True) class Attachment: filename: str; data: bytes; content_type: str`.
  - `class MailError(Exception)`.
  - `def parse_addresses(text: str | None) -> list[str]` — raises `ValueError(f"{token!r} is not an email address.")` for the first bad token; empty/None → `[]`; duplicates kept in order.
  - `def send_mail(settings: MailSettings, *, to: list[str], cc: list[str] = (), reply_to: str | None = None, subject: str, body: str, attachment: Attachment | None = None) -> None`.
  - `def display_from(settings) -> str` → `"Invector Labs <info@invector.se>"` when `from_name` set, else the bare address.

- [ ] **Step 1: Write the failing tests** in `tests/test_mail.py`

```python
import smtplib
import pytest
from partpilot import mail
from partpilot.mail import Attachment, MailError, MailSettings, parse_addresses, send_mail

SET = MailSettings(host="smtp.example", port=465, user="info@x.se", password="pw",
                   from_addr="info@x.se", from_name="X Labs")

class FakeSMTP:
    instances: list["FakeSMTP"] = []
    fail_login = False
    def __init__(self, host, port, timeout=None):
        self.host, self.port, self.timeout = host, port, timeout
        self.started_tls = False; self.logged_in = None; self.sent = []; self.quit_called = False
        FakeSMTP.instances.append(self)
    def __enter__(self): return self
    def __exit__(self, *a): self.quit_called = True
    def starttls(self): self.started_tls = True
    def login(self, u, p):
        if FakeSMTP.fail_login: raise smtplib.SMTPAuthenticationError(535, b"bad")
        self.logged_in = (u, p)
    def send_message(self, msg): self.sent.append(msg)

@pytest.fixture(autouse=True)
def fake_smtp(monkeypatch):
    FakeSMTP.instances = []; FakeSMTP.fail_login = False
    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSMTP)
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)

def test_settings_from_env_and_configured(monkeypatch):
    for k in ("SMTP_HOST", "SMTP_PORT", "SMTP_USER", "SMTP_PASSWORD", "MAIL_FROM", "MAIL_FROM_NAME"):
        monkeypatch.setenv(k, "")
    assert MailSettings.from_env().configured is False
    assert MailSettings.from_env().port == 465
    monkeypatch.setenv("SMTP_HOST", "send.one.com"); monkeypatch.setenv("MAIL_FROM", "info@invector.se")
    monkeypatch.setenv("SMTP_PORT", "587")
    s = MailSettings.from_env()
    assert s.configured and s.port == 587 and s.host == "send.one.com"

def test_parse_addresses_splits_and_validates():
    assert parse_addresses("a@x.se, b@y.com;c@z.org  d@w.io") == ["a@x.se", "b@y.com", "c@z.org", "d@w.io"]
    assert parse_addresses("") == [] and parse_addresses(None) == []
    with pytest.raises(ValueError, match="'nobody' is not an email address."):
        parse_addresses("a@x.se, nobody")

def test_parse_addresses_rejects_display_name_form():
    with pytest.raises(ValueError, match="'Anna' is not an email address."):
        parse_addresses("Anna <anna@kund.se>")

def test_send_uses_ssl_on_465_and_logs_in():
    send_mail(SET, to=["a@kund.se"], subject="Hi", body="Body")
    smtp = FakeSMTP.instances[0]
    assert (smtp.host, smtp.port, smtp.timeout) == ("smtp.example", 465, 30)
    assert smtp.started_tls is False and smtp.logged_in == ("info@x.se", "pw") and smtp.quit_called
    msg = smtp.sent[0]
    assert msg["From"] == "X Labs <info@x.se>" and msg["To"] == "a@kund.se" and msg["Subject"] == "Hi"
    assert msg["Date"] and msg["Message-ID"] and msg["Reply-To"] is None and msg["Cc"] is None
    assert msg.get_content().strip() == "Body"

def test_send_uses_starttls_on_other_ports_and_skips_login_without_user():
    s = MailSettings(host="h", port=587, user="", password="", from_addr="f@x.se", from_name="")
    send_mail(s, to=["a@kund.se"], cc=["me@x.se", "you@x.se"], reply_to="me@x.se", subject="S", body="B")
    smtp = FakeSMTP.instances[0]
    assert smtp.started_tls is True and smtp.logged_in is None
    msg = smtp.sent[0]
    assert msg["From"] == "f@x.se" and msg["Cc"] == "me@x.se, you@x.se" and msg["Reply-To"] == "me@x.se"

def test_message_carries_utf8_subject_body_and_filename():
    att = Attachment(filename="Ritning å.pdf", data=b"%PDF", content_type="application/pdf")
    send_mail(SET, to=["a@kund.se"], subject="Ändring J7 – rev A", body="Hej,\n\nvänliga hälsningar", attachment=att)
    msg = FakeSMTP.instances[0].sent[0]
    assert msg["Subject"] == "Ändring J7 – rev A"
    parts = list(msg.iter_attachments())
    assert len(parts) == 1 and parts[0].get_filename() == "Ritning å.pdf"
    assert parts[0].get_content_type() == "application/pdf" and parts[0].get_payload(decode=True) == b"%PDF"
    assert msg.get_body(("plain",)).get_content().startswith("Hej,")

def test_errors_are_wrapped():
    with pytest.raises(MailError, match="Mail isn't configured"):
        send_mail(MailSettings("", 465, "", "", "", ""), to=["a@kund.se"], subject="s", body="b")
    FakeSMTP.fail_login = True
    with pytest.raises(MailError, match="refused the login"):
        send_mail(SET, to=["a@kund.se"], subject="s", body="b")

def test_connection_failure_is_wrapped(monkeypatch):
    class Dead(FakeSMTP):
        def __init__(self, *a, **k): raise OSError("connection refused")
    monkeypatch.setattr(smtplib, "SMTP_SSL", Dead)
    with pytest.raises(MailError, match="Could not reach smtp.example"):
        send_mail(SET, to=["a@kund.se"], subject="s", body="b")
```

- [ ] **Step 2: Run to verify failure**

Run: `uv run pytest tests/test_mail.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'partpilot.mail'`

- [ ] **Step 3: Implement `src/partpilot/mail.py`** per the Interfaces block. `send_mail` builds an `EmailMessage`, `set_content(body)`, `add_attachment(data, maintype, subtype, filename=...)` (split `content_type` on `/`; fall back to `application/octet-stream`), sets `Date` via `email.utils.formatdate(localtime=True)` and `Message-ID` via `email.utils.make_msgid()`. Error mapping: not configured → `MailError("Mail isn't configured — set SMTP_HOST and MAIL_FROM in .env.")`; `smtplib.SMTPAuthenticationError` → `MailError("Mail server refused the login for <user>.")`; other `smtplib.SMTPException` → `MailError(f"Mail server error: {exc}")`; `OSError` (includes timeouts) → `MailError(f"Could not reach {host}:{port}.")`. Use the SMTP class as a context manager.

- [ ] **Step 4: Run to verify pass**

Run: `uv run pytest tests/test_mail.py -q`
Expected: 9 passed

- [ ] **Step 5: README** — in the Configuration table row for `.env` (line ~240) append `` `SMTP_HOST/PORT/USER/PASSWORD`, `MAIL_FROM`, `MAIL_FROM_NAME` (outgoing mail for Documents → Send) ``.

- [ ] **Step 6: Commit**

```bash
git add src/partpilot/mail.py tests/test_mail.py README.md
git commit -m "Mail: SMTP settings from .env, address parsing and delivery with attachments"
```

---

### Task 2: User email address

**Files:**
- Modify: `src/partpilot/web/auth.py:28-33` (User), `:66-84` (schema + `_user`), `:116-128` (`create_user`), `:194-198` (add `set_email` after `set_full_name`), and every `SELECT` that feeds `_user` (lines ~95-170: `list_users`, `verify`, `get`, `get_any`) to include `email`.
- Modify: `src/partpilot/web/features/setup/router.py:135-200` (users page: add-user form reads `email`; new route `POST /users/{user_id}/email`).
- Modify: `src/partpilot/web/features/setup/templates/users.html:25-70` (rows) and `:84-88` (add form).
- Modify: `docs/user-manual.md:871-875` (Setup & Tools → Users bullet).
- Test: `tests/test_auth.py`, `tests/test_users.py`

**Interfaces:**
- Produces: `User.email: str = ""`; `UserStore.create_user(username, password, role="purchasing", full_name="", email="")`; `UserStore.set_email(user_id: int, email: str) -> None`. Route `POST /setup/users/{id}/email` form field `email`.
- Consumes: `partpilot.mail.parse_addresses` (Task 1) for validation.

- [ ] **Step 1: Failing store tests** (append to `tests/test_auth.py`)

```python
def test_email_column_added_to_existing_db_and_roundtrips(tmp_path):
    import sqlite3
    db = tmp_path / "u.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT NOT NULL UNIQUE,"
                 " salt TEXT NOT NULL, password_hash TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'purchasing',"
                 " created_at TEXT NOT NULL DEFAULT (datetime('now')))")
    conn.commit(); conn.close()
    store = UserStore(db)                                   # must add the column, not fail
    u = store.create_user("anna", "pw", role="purchasing", email="anna@invector.se")
    assert u.email == "anna@invector.se" and store.get(u.id).email == "anna@invector.se"
    assert store.verify("anna", "pw").email == "anna@invector.se"
    store.set_email(u.id, "")
    assert store.get_any(u.id).email == "" and store.list_users()[0].email == ""
```

(Use the same `UserStore` import the file already has.)

- [ ] **Step 2: Failing web tests** (append to `tests/test_users.py`)

```python
def test_add_user_with_email_and_edit_it(app):
    admin = TestClient(app); _login(admin, "boss", "pw")
    r = admin.post("/setup/users", data={"username": "anna", "password": "pw", "full_name": "Anna",
                                         "role": "purchasing", "email": "anna@invector.se"})
    assert r.status_code == 200 and "anna@invector.se" in r.text
    uid = next(u.id for u in app.state.store.list_users() if u.username == "anna")
    r = admin.post(f"/setup/users/{uid}/email", data={"email": "a.svensson@invector.se"})
    assert r.status_code == 200 and "Email for anna saved." in r.text
    assert app.state.store.get(uid).email == "a.svensson@invector.se"
    r = admin.post(f"/setup/users/{uid}/email", data={"email": "not-an-address"})
    assert r.status_code == 400 and "Enter one email address, like name@invector.se." in r.text
    r = admin.post(f"/setup/users/{uid}/email", data={"email": "a@x.se, b@y.se"})
    assert r.status_code == 400
    r = admin.post(f"/setup/users/{uid}/email", data={"email": ""})
    assert r.status_code == 200 and app.state.store.get(uid).email == ""

def test_email_edit_is_admin_only(app):
    buyer = TestClient(app); _login(buyer, "buyer1", "pw")
    uid = next(u.id for u in app.state.store.list_users() if u.username == "buyer1")
    assert buyer.post(f"/setup/users/{uid}/email", data={"email": "x@y.se"}, follow_redirects=False).status_code == 403
```

- [ ] **Step 3: Run to verify failure**

Run: `uv run pytest tests/test_auth.py tests/test_users.py -q`
Expected: FAIL (`unexpected keyword argument 'email'`, 404 on the email route)

- [ ] **Step 4: Implement** — `ALTER TABLE users ADD COLUMN email TEXT NOT NULL DEFAULT ''` in the additive block; `User.email`; include `email` in `_user` and every SELECT; `create_user(..., email="")` inserts it; `set_email`. Setup: add-user form reads `email` (validate same rule when non-empty); new route re-renders via `_users_page` with `saved=f"Email for {target.username} saved."` or `error="Enter one email address, like name@invector.se."` (status 400). Validation = `parse_addresses(value)` must return exactly one address when value is non-empty. 404 "No such user." via the existing pattern. Template: each row shows the email under the full name as `.note`; the Actions cell gains a form `POST /setup/users/{{ u.id }}/email` with `<input name="email" type="text" value="{{ u.email }}" placeholder="name@invector.se" autocomplete="off">` and `<button class="ghost" type="submit">Save email</button>`; the add form gains `<label for="email">Email</label><input id="email" name="email" type="text" autocomplete="off">`.

- [ ] **Step 5: Run to verify pass**

Run: `uv run pytest tests/test_auth.py tests/test_users.py -q`
Expected: all pass

- [ ] **Step 6: Manual** — Users bullet: add `username, full name, **email**, password, group` to the Add user text and a sentence: `**"Save email"** sets the address replies go to when that person mails a document (see *Documents → Sending a document by mail*).`

- [ ] **Step 7: Commit** (🟥 banner: users table gains `email`)

```bash
git add src/partpilot/web/auth.py src/partpilot/web/features/setup/router.py src/partpilot/web/features/setup/templates/users.html tests/test_auth.py tests/test_users.py docs/user-manual.md
git commit -m "Users: email address per account, edited under Setup → Users"
```

---

### Task 3: Sent-mail table and repo

**Files:**
- Modify: `src/partpilot/web/features/documents/migrations.py` (append `Migration(version=3, name="document_mails", sql=...)` — the spec's `CREATE TABLE document_mails` + index verbatim)
- Modify: `src/partpilot/web/features/documents/repo.py` (append three functions)
- Test: `tests/test_documents.py`

**Interfaces:**
- Produces:
  - `record_mail(db, *, document_id: int, revision_id: int, rev: str, to_addrs: str, cc_addrs: str, reply_to: str | None, subject: str, body: str, attachment: str | None, sent_by: str) -> int` (new row id).
  - `list_mails(db, document_id: int) -> list[dict]` newest first (`ORDER BY sent_at DESC, id DESC`), all columns.
  - `get_mail(db, document_id: int, mail_id: int) -> dict | None` scoped to the document.
  - `customer_email(db, running_no: int) -> str` — the family's customer label (`change_requests.repo.family_context(db, running_no)["customer"]`, imported lazily inside the function as the documents router already does for `cr_repo`) matched case-insensitively against `contacts` rows with `kind='customer'`; first match with non-empty `email` wins, else `""`. `""` also when `family_context` is None or has no customer.

- [ ] **Step 1: Failing tests** (append to `tests/test_documents.py`; reuse the file's `db` fixture, `_alloc` (returns `(running_no, code)`), `ar_repo` and `repo`)

```python
def _doc_with_rev(db, prefix="54"):
    rn, code = _alloc(db, prefix)
    doc_id = repo.create_document(db, code=code, running_no=rn, prefix=prefix, title="Schematic",
                                  storage_kind="file", created_by="buyer")
    rev_id = repo.add_file_revision(db, doc_id, rev="A", filename="sch.pdf", rel_path=f"{doc_id}/x.pdf",
                                    byte_size=4, content_type="application/pdf", uploaded_by="buyer")
    return doc_id, rev_id, rn

def test_record_and_list_mails(db):
    doc_id, rev_id, _ = _doc_with_rev(db)
    assert repo.list_mails(db, doc_id) == []
    m1 = repo.record_mail(db, document_id=doc_id, revision_id=rev_id, rev="A", to_addrs="a@kund.se",
                          cc_addrs="", reply_to=None, subject="S1", body="B1", attachment="sch.pdf", sent_by="buyer")
    m2 = repo.record_mail(db, document_id=doc_id, revision_id=rev_id, rev="A", to_addrs="a@kund.se, b@kund.se",
                          cc_addrs="me@x.se", reply_to="me@x.se", subject="S2", body="B2", attachment=None, sent_by="boss")
    rows = repo.list_mails(db, doc_id)
    assert [r["id"] for r in rows] == [m2, m1] and rows[0]["cc_addrs"] == "me@x.se" and rows[1]["attachment"] == "sch.pdf"
    assert repo.get_mail(db, doc_id, m1)["subject"] == "S1"
    assert repo.get_mail(db, doc_id + 1, m1) is None

def test_mails_are_deleted_with_the_document(db):
    doc_id, rev_id, _ = _doc_with_rev(db)
    repo.record_mail(db, document_id=doc_id, revision_id=rev_id, rev="A", to_addrs="a@kund.se", cc_addrs="",
                     reply_to=None, subject="S", body="B", attachment=None, sent_by="buyer")
    repo.delete_document(db, doc_id)
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM document_mails").fetchone()[0] == 0

def test_customer_email_from_family_customer_contact(db):
    from partpilot.web.features.contacts import repo as contacts_repo
    doc_id, _, rn = _doc_with_rev(db)
    assert repo.customer_email(db, rn) == ""                       # no customer line in the family yet
    # prefix 06 is the seeded customer-category prefix labelled "miThings"
    ar_repo.create_entry(db, prefix="06", running_no=rn, suffix=1, product="GW motherboard")
    assert repo.customer_email(db, rn) == ""                       # customer known, no contact with an email
    contacts_repo.create_contact(db, {"kind": "customer", "name": "MITHINGS", "email": ""})
    contacts_repo.create_contact(db, {"kind": "supplier", "name": "miThings", "email": "sales@mithings.se"})
    assert repo.customer_email(db, rn) == ""                       # supplier kind and empty email don't count
    contacts_repo.create_contact(db, {"kind": "customer", "name": "mithings", "email": "orders@mithings.se"})
    assert repo.customer_email(db, rn) == "orders@mithings.se"     # case-insensitive name match
    assert repo.customer_email(db, 99999) == ""
```

- [ ] **Step 2: Run to verify failure**

Run: `uv run pytest tests/test_documents.py -q -k "mail or customer_email"`
Expected: FAIL (`no such table: document_mails`, `AttributeError: record_mail`)

- [ ] **Step 3: Implement** migration v3 and the four repo functions.

- [ ] **Step 4: Run to verify pass**

Run: `uv run pytest tests/test_documents.py -q`
Expected: all pass

- [ ] **Step 5: Commit** (🟥 banner: new table `document_mails`)

```bash
git add src/partpilot/web/features/documents/migrations.py src/partpilot/web/features/documents/repo.py tests/test_documents.py
git commit -m "Documents: document_mails table, sent-log repo, family customer email lookup"
```

---

### Task 4: Send route, dialog, Sent log

**Files:**
- Modify: `src/partpilot/web/features/documents/router.py` (`detail` at :276-290; new `send` route after `download` :378-393; import `from ... import mail` and `MAX_MAIL_BYTES = 20 * 1024 * 1024`)
- Modify: `src/partpilot/web/features/documents/templates/document_detail.html` (Revisions rows :95-105, new Sent section after :112, modal + script at the end of the content block, flash near the top)
- Modify: `src/partpilot/web/core/templates/base.html:68-72` (add `.modal`, `.modal-card`, `.modal-head` rules next to `button.quiet`)
- Modify: `src/partpilot/web/features/contacts/templates/contact_detail.html:14-18` (delete the three now-shared rules; keep `.agrid`)
- Modify: `docs/design-rules.md` (dialog pattern paragraph in the components section + change-log line dated 2026-12-17), `docs/user-manual.md:808` (new `### Sending a document by mail` before `### Change requests`)
- Create: `tests/test_document_mail_web.py`

**Interfaces:**
- Consumes: Task 1 `mail.MailSettings.from_env()`, `mail.parse_addresses`, `mail.send_mail`, `mail.Attachment`, `mail.MailError`, `mail.display_from`; Task 2 `user.email`, `user.full_name`; Task 3 `repo.record_mail`, `repo.list_mails`, `repo.get_mail`, `repo.customer_email`.
- Produces: `POST /documents/{document_id}/revisions/{revision_id}/send` (form: `to`, `cc`, `subject`, `body`); `GET /documents/{document_id}?sent=<mail_id>`; a helper `_mail_prefill(doc, rev, user) -> dict(subject=..., body=...)` in the router; shared `.modal` CSS in `base.html`.

**Behaviour (exact copy):**
- Default subject: `f"{code} rev {rev}: {title}"`.
- Default body (file revision):
  ```
  Hello,

  Please find attached {code} rev {rev} – {title}.

  Best regards,
  {full_name or username}
  Invector Labs
  ```
  Link revision: second paragraph `{code} rev {rev} – {title} is available at {external_url}.`
- Dialog note: `Sent from {from_addr}. Replies go to {sender_email}.` / `Sent from {from_addr}. Your account has no email address, so replies go to the shared mailbox — ask an admin to add one under Setup → Users.` (when mail is not configured, `{from_addr}` shows as `the company mailbox`).
- Errors (status): retired → 400 `Retired documents can't be sent.`; no To → 400 `Enter at least one recipient address.`; bad token → 400 the `ValueError` text; blank subject → 400 `Give the mail a subject.`; subject > 200 → 400 `Keep the subject to 200 characters.`; not configured → 400 `Mail isn't configured — set SMTP_HOST, MAIL_FROM and SMTP_PASSWORD in .env (Setup → Mail shows the current state).`; file missing → 400 `The file for revision {rev} is missing on disk.`; too big → 400 `The file is {size:.1f} MB; mails are limited to {MAX_MAIL_BYTES // 1048576} MB.`; `MailError` → 502 with its text. All errors re-render `document_detail.html` with `mail_error`, `mail_open_rev` (the revision id) and `mail_values` (the four posted strings), modal shown with `style="display:flex"`.
- Success: `record_mail(...)` then 303 to `/documents/{id}?sent={mail_id}`; `detail` resolves `sent` with `int()` in a try, `repo.get_mail(db, document_id, mail_id)`, and passes `sent_mail` (or None); flash: `<div class="badge ok" ...>Sent revision {rev} to {to_addrs}</div>` near the top of the panel.
- `detail` also passes `mail_configured`, `mail_from` (display address or ""), `sender_email`, `customer_email`, `mails`, and `prefills: dict[rev_id -> {subject, body}]`.
- Revisions row: `<button type="button" class="ghost" data-action="/documents/{id}/revisions/{rid}/send" data-rev="{rev}" data-subject="…" data-body="…" onclick="openSend(this)">Send</button>` when `can_edit and not doc.retired`, for every revision (file or link).
- Sent section: `<h2>Sent</h2>` table with columns `Sent | Rev | To | Cc | Subject | By`; empty row `Not sent yet.` (shown to every signed-in user).
- Modal `#sendModal` (rendered only when the Send buttons are, i.e. `can_edit and not doc.retired`, so a read-only page contains no `>Send</button>` at all) → `.modal` > `.modal-card` > `.modal-head` (`<b>Send document</b>` + `button.quiet` ✕) + form `id="sendForm" method="post"` with fields `to` (label **To**, required), `cc` (**Cc**), `subject` (**Subject**), `body` (textarea rows=10, **Body**), the note line, and a footer `<button type="submit" class="act-btn">Send</button> <button type="button" class="quiet" onclick="closeSend()">Cancel</button>`. Inline script: `openSend(btn)` copies the data attributes into the form, sets `to`/`cc` to the customer/sender prefills only when the fields are empty, sets `form.action`, shows the modal; `sendForm.onsubmit` disables the submit button; clicking the backdrop closes.

- [ ] **Step 1: Failing tests** — create `tests/test_document_mail_web.py`

```python
import re
import pytest
from fastapi.testclient import TestClient
import partpilot.web.app as web_app
from partpilot import mail
from partpilot.web.features.documents import repo as doc_repo

@pytest.fixture(autouse=True)
def mail_env(monkeypatch):
    monkeypatch.setenv("SMTP_HOST", "send.one.com"); monkeypatch.setenv("SMTP_PORT", "465")
    monkeypatch.setenv("SMTP_USER", "info@invector.se"); monkeypatch.setenv("SMTP_PASSWORD", "pw")
    monkeypatch.setenv("MAIL_FROM", "info@invector.se"); monkeypatch.setenv("MAIL_FROM_NAME", "Invector Labs")

@pytest.fixture
def sent(monkeypatch):
    calls = []
    def fake(settings, **kw): calls.append(kw)
    monkeypatch.setattr(mail, "send_mail", fake)
    return calls

def _app(tmp_path):
    app = web_app.create_app(db_path=tmp_path / "p.db", data_dir=tmp_path / "data", secret_key="t")
    app.state.store.create_user("buyer", "pw", role="purchasing", full_name="Anna Svensson", email="anna@invector.se")
    app.state.store.create_user("noemail", "pw", role="purchasing")
    app.state.store.create_user("wh", "pw", role="warehouse")
    app.state.store.create_user("boss", "pw", role="admin")
    return app

def _login(app, username):
    c = TestClient(app); c.post("/login", data={"username": username, "password": "pw"}, follow_redirects=False); return c

def _file_doc(client, title="Schematic"):
    r = client.post("/documents/new", data={"mode": "new", "prefix": "54", "title": title, "storage_kind": "file", "rev": "A"},
                    files={"file": ("sch.pdf", b"%PDF-1.4 body", "application/pdf")}, follow_redirects=False)
    doc_id = int(r.headers["location"].rsplit("/", 1)[1])
    return doc_id

def _rev_id(app, doc_id):
    return doc_repo.get_document(app.state.database, doc_id)["revisions"][0]["id"]

def _send(client, doc_id, rev_id, **over):
    data = {"to": "kund@example.se", "cc": "", "subject": "Subj", "body": "Body"}; data.update(over)
    return client.post(f"/documents/{doc_id}/revisions/{rev_id}/send", data=data, follow_redirects=False)

def test_send_button_prefills_and_visibility(tmp_path):
    app = _app(tmp_path); buyer = _login(app, "buyer"); doc_id = _file_doc(buyer, title="Move J7")
    page = buyer.get(f"/documents/{doc_id}").text
    assert ">Send</button>" in page and 'id="sendModal"' in page
    assert re.search(r'data-subject="54-\d{5}-1 rev A: Move J7"', page)
    assert "Please find attached 54-" in page and "Anna Svensson" in page and "Invector Labs" in page
    assert "Replies go to anna@invector.se" in page and "Not sent yet." in page
    assert ">Send</button>" not in _login(app, "wh").get(f"/documents/{doc_id}").text
    buyer.post(f"/documents/{doc_id}/retire")
    assert ">Send</button>" not in buyer.get(f"/documents/{doc_id}").text

def test_no_sender_email_note(tmp_path):
    app = _app(tmp_path); c = _login(app, "noemail"); doc_id = _file_doc(c)
    assert "Your account has no email address" in c.get(f"/documents/{doc_id}").text

def test_send_file_revision_records_and_flashes(tmp_path, sent):
    app = _app(tmp_path); buyer = _login(app, "buyer"); doc_id = _file_doc(buyer); rev_id = _rev_id(app, doc_id)
    r = _send(buyer, doc_id, rev_id, to="a@kund.se; b@kund.se", cc="anna@invector.se", subject="Rev A", body="Hello")
    assert r.status_code == 303
    kw = sent[0]
    assert kw["to"] == ["a@kund.se", "b@kund.se"] and kw["cc"] == ["anna@invector.se"] and kw["reply_to"] == "anna@invector.se"
    assert kw["subject"] == "Rev A" and kw["attachment"].filename == "sch.pdf" and kw["attachment"].data == b"%PDF-1.4 body"
    assert kw["attachment"].content_type == "application/pdf"
    rows = doc_repo.list_mails(app.state.database, doc_id)
    assert len(rows) == 1 and rows[0]["to_addrs"] == "a@kund.se, b@kund.se" and rows[0]["sent_by"] == "buyer" and rows[0]["attachment"] == "sch.pdf"
    page = buyer.get(r.headers["location"]).text
    assert "Sent revision A to a@kund.se, b@kund.se" in page and "Rev A" in page and "Not sent yet." not in page

def test_send_link_revision_has_no_attachment_and_url_in_body(tmp_path, sent):
    app = _app(tmp_path); buyer = _login(app, "buyer")
    r = buyer.post("/documents/new", data={"mode": "new", "prefix": "95", "title": "Firmware", "storage_kind": "link",
                   "external_url": "https://github.com/x/y", "rev": "A"}, follow_redirects=False)
    doc_id = int(r.headers["location"].rsplit("/", 1)[1]); rev_id = _rev_id(app, doc_id)
    page = buyer.get(f"/documents/{doc_id}").text
    assert "is available at https://github.com/x/y." in page
    _send(buyer, doc_id, rev_id)
    assert sent[0]["attachment"] is None
    assert doc_repo.list_mails(app.state.database, doc_id)[0]["attachment"] is None

def test_reply_to_is_none_without_sender_email(tmp_path, sent):
    app = _app(tmp_path); c = _login(app, "noemail"); doc_id = _file_doc(c)
    _send(c, doc_id, _rev_id(app, doc_id))
    assert sent[0]["reply_to"] is None

@pytest.mark.parametrize("over,msg", [
    ({"to": ""}, "Enter at least one recipient address."),
    ({"to": "kund@example.se, nobody"}, "&#39;nobody&#39; is not an email address."),
    ({"subject": "  "}, "Give the mail a subject."),
    ({"subject": "x" * 201}, "Keep the subject to 200 characters."),
])
def test_validation_errors_keep_values_and_send_nothing(tmp_path, sent, over, msg):
    app = _app(tmp_path); buyer = _login(app, "buyer"); doc_id = _file_doc(buyer); rev_id = _rev_id(app, doc_id)
    r = _send(buyer, doc_id, rev_id, body="Keep me", **over)
    assert r.status_code == 400 and msg in r.text and "Keep me" in r.text and 'style="display:flex"' in r.text
    assert sent == [] and doc_repo.list_mails(app.state.database, doc_id) == []

def test_subject_newlines_are_folded(tmp_path, sent):
    app = _app(tmp_path); buyer = _login(app, "buyer"); doc_id = _file_doc(buyer)
    _send(buyer, doc_id, _rev_id(app, doc_id), subject="Rev A\r\nBcc: evil@x.se")
    assert sent[0]["subject"] == "Rev A Bcc: evil@x.se"

def test_not_configured_and_mail_error(tmp_path, monkeypatch):
    app = _app(tmp_path); buyer = _login(app, "buyer"); doc_id = _file_doc(buyer); rev_id = _rev_id(app, doc_id)
    monkeypatch.setenv("SMTP_HOST", "")
    r = _send(buyer, doc_id, rev_id)
    assert r.status_code == 400 and "Mail isn&#39;t configured" in r.text
    monkeypatch.setenv("SMTP_HOST", "send.one.com")
    def boom(settings, **kw): raise mail.MailError("Could not reach send.one.com:465.")
    monkeypatch.setattr(mail, "send_mail", boom)
    r = _send(buyer, doc_id, rev_id)
    assert r.status_code == 502 and "Could not reach send.one.com:465." in r.text
    assert doc_repo.list_mails(app.state.database, doc_id) == []

def test_missing_file_is_reported_not_sent(tmp_path, sent):
    app = _app(tmp_path); buyer = _login(app, "buyer"); doc_id = _file_doc(buyer); rev_id = _rev_id(app, doc_id)
    rev = doc_repo.get_revision(app.state.database, doc_id, rev_id)
    (app.state.documents_dir / rev["rel_path"]).unlink()
    r = _send(buyer, doc_id, rev_id)
    assert r.status_code == 400 and "The file for revision A is missing on disk." in r.text and sent == []

def test_oversize_file_is_refused(tmp_path, sent, monkeypatch):
    from partpilot.web.features.documents import router as doc_router
    monkeypatch.setattr(doc_router, "MAX_MAIL_BYTES", 8)
    app = _app(tmp_path); buyer = _login(app, "buyer"); doc_id = _file_doc(buyer)
    r = _send(buyer, doc_id, _rev_id(app, doc_id))
    assert r.status_code == 400 and "mails are limited to" in r.text and sent == []

def test_retired_and_roles_and_scoping(tmp_path, sent):
    app = _app(tmp_path); buyer = _login(app, "buyer"); doc_id = _file_doc(buyer); rev_id = _rev_id(app, doc_id)
    assert _send(_login(app, "wh"), doc_id, rev_id).status_code == 403
    other = _file_doc(buyer)
    assert _send(buyer, other, rev_id).status_code == 404
    buyer.post(f"/documents/{doc_id}/retire")
    r = _send(buyer, doc_id, rev_id)
    assert r.status_code == 400 and "Retired documents can&#39;t be sent." in r.text and sent == []

def test_sent_flash_ignores_foreign_or_bad_id(tmp_path, sent):
    app = _app(tmp_path); buyer = _login(app, "buyer")
    a = _file_doc(buyer); b = _file_doc(buyer)
    loc = _send(buyer, a, _rev_id(app, a)).headers["location"]
    mail_id = loc.rsplit("=", 1)[1]
    assert "Sent revision A" not in buyer.get(f"/documents/{b}?sent={mail_id}").text
    assert buyer.get(f"/documents/{a}?sent=abc").status_code == 200

def test_customer_email_prefill(tmp_path):
    from partpilot.web.features.article_register import repo as ar_repo
    from partpilot.web.features.contacts import repo as contacts_repo
    app = _app(tmp_path); buyer = _login(app, "buyer"); doc_id = _file_doc(buyer)
    rn = doc_repo.get_document(app.state.database, doc_id)["running_no"]
    page = buyer.get(f"/documents/{doc_id}").text
    assert 'data-customer=""' in page and 'data-sender="anna@invector.se"' in page
    ar_repo.create_entry(app.state.database, prefix="06", running_no=rn, suffix=1, product="GW")   # customer miThings
    contacts_repo.create_contact(app.state.database, {"kind": "customer", "name": "miThings", "email": "orders@mithings.se"})
    assert 'data-customer="orders@mithings.se"' in buyer.get(f"/documents/{doc_id}").text
```

The prefill addresses sit on the modal element as `data-customer` and `data-sender`; `openSend` copies them into To and Cc.

- [ ] **Step 2: Run to verify failure**

Run: `uv run pytest tests/test_document_mail_web.py -q`
Expected: FAIL (405/404 on the send route, missing markup)

- [ ] **Step 3: Implement router + template + shared modal CSS.** The send route is `async def`, reads the form, runs the checks in the spec's order, reads the file with `Path.read_bytes()` after the same traversal guard as `download`, and calls `mail.send_mail(mail.MailSettings.from_env(), ...)`. On error, call a `_render_detail(request, doc, user, *, status, mail_error, mail_open_rev, mail_values)` helper that `detail` also uses, so both paths build the same context. Move `.modal`, `.modal-card`, `.modal-head` from the Contacts template into `base.html` unchanged; delete them from `contact_detail.html`.

- [ ] **Step 4: Run to verify pass, plus neighbours**

Run: `uv run pytest tests/test_document_mail_web.py tests/test_documents_web.py tests/test_documents.py tests/test_change_requests_web.py -q` and `uv run pytest -q -k contact`
Expected: all pass

- [ ] **Step 5: Docs** — `docs/user-manual.md`: new `### Sending a document by mail` before `### Change requests`, quoting **"Send"**, the four fields, the prefills (customer email, your own address in Cc, subject `number rev X: title`), who can send (admin, purchasing), that retired documents can't be sent, that link documents send the link instead of a file, the 20 MB limit, the **Sent** list, and that replies go to you only when your account has an email (Setup → Users). `docs/design-rules.md`: a short "Dialogs" paragraph (`.modal` > `.modal-card` > `.modal-head`, close with `button.quiet` ✕, primary action `.act-btn`, cancel `button.quiet`, open by setting `display:flex`, backdrop click closes) and the change-log line `- **2026-12-17** — Dialogs: the Contacts address modal CSS is now the shared .modal pattern in base.html; first reused by Documents → Send.`

- [ ] **Step 6: Commit** (🟥 banner: PartPilot now sends mail; document revisions can be mailed to customers)

```bash
git add src/partpilot/web/features/documents src/partpilot/web/core/templates/base.html src/partpilot/web/features/contacts/templates/contact_detail.html tests/test_document_mail_web.py docs/user-manual.md docs/design-rules.md
git commit -m "Documents: Send a revision by mail — dialog, attachment, Reply-To sender, Sent log"
```

---

### Task 5: Setup → Mail page

**Files:**
- Modify: `src/partpilot/web/features/setup/router.py:44-80` (TOOLS card) and append routes `GET /mail`, `POST /mail/test`
- Create: `src/partpilot/web/features/setup/templates/mail.html`
- Modify: `docs/user-manual.md` (Setup & Tools bullet list: add **Mail**)
- Test: `tests/test_setup_mail_web.py` (new)

**Interfaces:**
- Consumes: Task 1 `mail.MailSettings.from_env()`, `mail.send_mail`, `mail.MailError`, `mail.parse_addresses`, `mail.display_from`; Task 2 `user.email`.
- Produces: TOOLS entry `{"label": "Mail", "url": "/setup/mail", "icon": "✉️", "description": "Outgoing mail for Documents → Send: shows the SMTP settings from .env and sends a test mail."}`.

**Page copy:** heading `Mail`; definition rows `Server` (`host:port` or `—`), `Mailbox` (user or `—`), `From` (display_from or `—`), `Password` (`set` / `not set`), `State` (`<span class="badge ok">Configured</span>` / `<span class="badge bad">Not configured</span>`); a `.note` saying the values come from `.env` and the service must be restarted after editing it; form `POST /setup/mail/test` with `<label for="to">To</label><input id="to" name="to" value="{{ me.email }}">` and `<button class="act-btn" type="submit">Send test mail</button>`. Test mail: subject `PartPilot test mail`, body `This is a test mail from PartPilot at {socket.gethostname()}.`, no attachment. Results: `Test mail sent to {to}.` (green box like webshop.html's `tested`) / errors in `.err`: `Enter one email address.` for an invalid or empty To; the `MailError` text otherwise. Not configured → the test form is still shown but submitting returns the `MailError` text from `send_mail`.

- [ ] **Step 1: Failing tests** — `tests/test_setup_mail_web.py`

```python
import pytest
from fastapi.testclient import TestClient
import partpilot.web.app as web_app
from partpilot import mail

def _app(tmp_path):
    app = web_app.create_app(db_path=tmp_path / "p.db", data_dir=tmp_path / "data", secret_key="t")
    app.state.store.create_user("boss", "pw", role="admin", email="boss@invector.se")
    app.state.store.create_user("buyer", "pw", role="purchasing")
    return app

def _login(app, u):
    c = TestClient(app); c.post("/login", data={"username": u, "password": "pw"}, follow_redirects=False); return c

def test_mail_page_shows_state(tmp_path, monkeypatch):
    for k, v in {"SMTP_HOST": "send.one.com", "SMTP_PORT": "465", "SMTP_USER": "info@invector.se",
                 "SMTP_PASSWORD": "pw", "MAIL_FROM": "info@invector.se", "MAIL_FROM_NAME": "Invector Labs"}.items():
        monkeypatch.setenv(k, v)
    app = _app(tmp_path); admin = _login(app, "boss")
    assert "/setup/mail" in admin.get("/setup").text
    page = admin.get("/setup/mail").text
    assert "send.one.com:465" in page and "Invector Labs &lt;info@invector.se&gt;" in page
    assert "Configured" in page and ">set<" in page and 'value="boss@invector.se"' in page
    assert _login(app, "buyer").get("/setup/mail", follow_redirects=False).status_code == 403
    monkeypatch.setenv("SMTP_HOST", ""); monkeypatch.setenv("SMTP_PASSWORD", "")
    page = admin.get("/setup/mail").text
    assert "Not configured" in page and ">not set<" in page

def test_test_mail_sends_and_reports(tmp_path, monkeypatch):
    monkeypatch.setenv("SMTP_HOST", "send.one.com"); monkeypatch.setenv("MAIL_FROM", "info@invector.se")
    calls = []
    monkeypatch.setattr(mail, "send_mail", lambda settings, **kw: calls.append(kw))
    app = _app(tmp_path); admin = _login(app, "boss")
    r = admin.post("/setup/mail/test", data={"to": "boss@invector.se"})
    assert r.status_code == 200 and "Test mail sent to boss@invector.se." in r.text
    assert calls[0]["to"] == ["boss@invector.se"] and calls[0]["subject"] == "PartPilot test mail"
    assert calls[0]["body"].startswith("This is a test mail from PartPilot at ") and calls[0]["attachment"] is None
    r = admin.post("/setup/mail/test", data={"to": "nope"})
    assert r.status_code == 400 and "Enter one email address." in r.text
    def boom(settings, **kw): raise mail.MailError("Mail server refused the login for info@invector.se.")
    monkeypatch.setattr(mail, "send_mail", boom)
    r = admin.post("/setup/mail/test", data={"to": "boss@invector.se"})
    assert r.status_code == 502 and "refused the login" in r.text
```

- [ ] **Step 2: Run to verify failure**

Run: `uv run pytest tests/test_setup_mail_web.py -q`
Expected: FAIL (404 on `/setup/mail`)

- [ ] **Step 3: Implement** the card, two routes and `mail.html` (extend `base.html`, `panel` with `max-width:620px`, `← Setup & Tools` link, like `webshop.html`).

- [ ] **Step 4: Run to verify pass**

Run: `uv run pytest tests/test_setup_mail_web.py tests/test_users.py -q`
Expected: all pass

- [ ] **Step 5: Manual** — Setup & Tools list: `- **Mail.** Shows the outgoing-mail settings read from the server's .env (server, mailbox, From address, whether the password is set) and whether mail is **Configured**. **"Send test mail"** sends a short test to the address you enter. Documents are mailed with *Documents → "Send"*.`

- [ ] **Step 6: Commit**

```bash
git add src/partpilot/web/features/setup tests/test_setup_mail_web.py docs/user-manual.md
git commit -m "Setup: Mail page showing SMTP state with a test send"
```

---

### Task 6: Verification (controller)

- [ ] **Step 1:** `uv run pytest -q` → all pass (expect ≥ 846 + new tests, 1 pre-existing warning).
- [ ] **Step 2:** Smoke on a scratch server from the worktree: `PARTPILOT_DATA_DIR=/home/service1/partpilot/data uv run partpilot serve --scratch-db --host 0.0.0.0 --port 8011` (8010 is serving the change-requests branch). Log in, set an email on the admin under Setup → Users, open Setup → Mail (expect **Configured**), open a document, press **Send**, check the prefills, cancel. Do **not** send a real mail unless the user asks; the real `.env` password is live.
- [ ] **Step 3:** No commit; report the 🟥 banners (new table, users column, outbound mail) and the deploy note: fill `.env` (done), `sudo systemctl restart partpilot.service`; outbound TCP 465 to `send.one.com` must be open.
