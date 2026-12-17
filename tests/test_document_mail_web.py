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
    assert 'class="badge ok block"' in page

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
    assert 'badge bad block' in r.text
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
