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
