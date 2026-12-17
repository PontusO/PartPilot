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
