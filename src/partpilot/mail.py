"""Outgoing mail over SMTP (standard library only).

Configured from ``.env``: SMTP_HOST, SMTP_PORT (default 465), SMTP_USER,
SMTP_PASSWORD, MAIL_FROM, MAIL_FROM_NAME. Port 465 uses implicit TLS; any other
port connects in the clear and upgrades with STARTTLS.
"""

from __future__ import annotations

import os
import re
import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid

from dotenv import load_dotenv

_ADDRESS = re.compile(r'^[^@\s<>()\[\]":,;\\]+@[^@\s<>()\[\]":,;\\]+\.[^@\s<>()\[\]":,;\\]+$')
_TIMEOUT = 30


class MailError(Exception):
    """Mail could not be sent; the message is safe to show to the user."""


@dataclass(frozen=True)
class MailSettings:
    host: str
    port: int
    user: str
    password: str
    from_addr: str
    from_name: str

    @classmethod
    def from_env(cls) -> "MailSettings":
        load_dotenv()

        def get(key: str) -> str:
            return (os.getenv(key) or "").strip()

        digits = re.match(r"\d+", get("SMTP_PORT"))
        return cls(
            host=get("SMTP_HOST"),
            port=int(digits.group()) if digits else 465,
            user=get("SMTP_USER"),
            password=get("SMTP_PASSWORD"),
            from_addr=get("MAIL_FROM"),
            from_name=get("MAIL_FROM_NAME"),
        )

    @property
    def configured(self) -> bool:
        return bool(self.host and self.from_addr)


@dataclass(frozen=True)
class Attachment:
    filename: str
    data: bytes
    content_type: str


def parse_addresses(text: str | None) -> list[str]:
    """Split on commas, semicolons and whitespace; every token must be a bare address."""
    tokens = [t for t in re.split(r"[,;\s]+", text or "") if t]
    for token in tokens:
        if not _ADDRESS.match(token):
            raise ValueError(f"{token!r} is not an email address.")
    return tokens


def display_from(settings: MailSettings) -> str:
    if settings.from_name:
        return formataddr((settings.from_name, settings.from_addr))
    return settings.from_addr


def send_mail(
    settings: MailSettings,
    *,
    to: list[str],
    cc: list[str] = (),
    reply_to: str | None = None,
    subject: str,
    body: str,
    attachment: Attachment | None = None,
) -> None:
    if not settings.configured:
        raise MailError("Mail isn't configured — set SMTP_HOST and MAIL_FROM in .env.")

    msg = EmailMessage()
    msg["From"] = display_from(settings)
    msg["To"] = ", ".join(to)
    if cc:
        msg["Cc"] = ", ".join(cc)
    if reply_to:
        msg["Reply-To"] = reply_to
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid()
    msg.set_content(body)
    if attachment is not None:
        maintype, sep, subtype = attachment.content_type.partition("/")
        if not (sep and maintype and subtype):
            maintype, subtype = "application", "octet-stream"
        msg.add_attachment(
            attachment.data, maintype=maintype, subtype=subtype, filename=attachment.filename
        )

    ctx = ssl.create_default_context()
    try:
        if settings.port == 465:
            client = smtplib.SMTP_SSL(settings.host, settings.port, timeout=_TIMEOUT, context=ctx)
        else:
            client = smtplib.SMTP(settings.host, settings.port, timeout=_TIMEOUT)
        with client as smtp:
            if settings.port != 465:
                smtp.starttls(context=ctx)
            if settings.user:
                smtp.login(settings.user, settings.password)
            refused = smtp.send_message(msg)
        if refused:
            raise MailError(f"Mail server refused recipient(s): {', '.join(sorted(refused))}.")
    except smtplib.SMTPAuthenticationError as exc:
        raise MailError(f"Mail server refused the login for {settings.user}.") from exc
    except smtplib.SMTPException as exc:
        raise MailError(f"Mail server error: {exc}") from exc
    except ssl.SSLCertVerificationError as exc:
        raise MailError(f"Mail server certificate for {settings.host} could not be verified.") from exc
    except OSError as exc:
        raise MailError(f"Could not reach {settings.host}:{settings.port}.") from exc
