"""Customer-portal support messages delivered to the operator inbox."""

from __future__ import annotations

import os
import smtplib
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from email.utils import formatdate, make_msgid, parseaddr
from uuid import UUID

from edgemint.dev.email_otp import (
    SmtpConfig,
    is_email_address,
    send_smtp_message,
    smtp_config_from_env,
)

SUPPORT_WINDOW = timedelta(minutes=10)
SUPPORT_MAX_PER_WINDOW = 5
DEFAULT_SUPPORT_INBOX = "support@fibonai.app"
_hits: dict[UUID, list[datetime]] = {}
_lock = threading.Lock()


class SupportDeliveryError(Exception):
    def __init__(self, code: str, status: int) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


@dataclass(frozen=True, slots=True)
class CustomerSupportMessage:
    subject: str
    body: str
    customer_name: str
    customer_email: str | None
    principal_id: str
    workspace_id: str


def reset_support_rate_limit() -> None:
    with _lock:
        _hits.clear()


def support_inbox_from_env(environ: Mapping[str, str]) -> str:
    """Read ``EDGEMINT_SUPPORT_INBOX``, or ``support@fibonai.app`` when it is empty."""
    raw = environ.get("EDGEMINT_SUPPORT_INBOX", "").strip() or DEFAULT_SUPPORT_INBOX
    address = parseaddr(raw)[1]
    if not is_email_address(address):
        raise ValueError("EDGEMINT_SUPPORT_INBOX must contain an email address")
    return address


def _single_line(value: str) -> str:
    return " ".join(value.replace("\r", " ").replace("\n", " ").split())


def normalize_support_text(subject: str, message: str) -> tuple[str, str]:
    clean_subject = _single_line(subject)
    clean_message = message.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not clean_subject:
        raise SupportDeliveryError("SUPPORT_SUBJECT_REQUIRED", 422)
    if len(clean_subject) > 120:
        raise SupportDeliveryError("SUPPORT_SUBJECT_REQUIRED", 422)
    if not clean_message:
        raise SupportDeliveryError("SUPPORT_MESSAGE_REQUIRED", 422)
    if len(clean_message) > 4000:
        raise SupportDeliveryError("SUPPORT_MESSAGE_REQUIRED", 422)
    return clean_subject, clean_message


def _reply_address(email: str | None) -> str | None:
    if email is None:
        return None
    address = email.strip()
    if not is_email_address(address):
        return None
    return address


def build_support_message(
    request: CustomerSupportMessage,
    *,
    sender: str,
    inbox: str,
) -> EmailMessage:
    reply_to = _reply_address(request.customer_email)
    customer = request.customer_name.strip() or "Portal user"
    reply_line = reply_to or "none on file"
    plain = (
        "FibonAI support request\n"
        f"From: {customer}\n"
        f"Email: {reply_line}\n"
        f"Principal: {request.principal_id}\n"
        f"Workspace: {request.workspace_id}\n"
        "\n"
        f"{request.body}\n"
    )
    message = EmailMessage()
    safe_subject = _single_line(request.subject)
    message["From"] = sender
    message["To"] = inbox
    if reply_to is not None:
        message["Reply-To"] = reply_to
    message["Date"] = formatdate(localtime=False, usegmt=True)
    message["Message-ID"] = make_msgid(domain=parseaddr(sender)[1].rsplit("@", 1)[-1])
    message["Subject"] = f"FibonAI support: {safe_subject}"
    message.set_content(plain)
    return message


def reserve_support_send(principal_id: UUID, *, now: datetime | None = None) -> bool:
    moment = now or datetime.now(UTC)
    cutoff = moment - SUPPORT_WINDOW
    with _lock:
        recent = [stamp for stamp in _hits.get(principal_id, []) if stamp > cutoff]
        if len(recent) >= SUPPORT_MAX_PER_WINDOW:
            _hits[principal_id] = recent
            return False
        recent.append(moment)
        _hits[principal_id] = recent
        return True


def release_support_send(principal_id: UUID) -> None:
    with _lock:
        recent = _hits.get(principal_id)
        if recent:
            recent.pop()
            if not recent:
                _hits.pop(principal_id, None)


def deliver_customer_support(
    request: CustomerSupportMessage,
    *,
    environ: Mapping[str, str] | None = None,
    environment: str,
    principal_id: UUID,
) -> None:
    """Send one support message. Raises ``SupportDeliveryError`` when it cannot."""
    source = os.environ if environ is None else environ
    try:
        inbox = support_inbox_from_env(source)
        config: SmtpConfig | None = smtp_config_from_env(source, environment=environment)
    except ValueError as exc:
        raise SupportDeliveryError("SUPPORT_EMAIL_UNAVAILABLE", 503) from exc
    if config is None:
        raise SupportDeliveryError("SUPPORT_EMAIL_UNAVAILABLE", 503)
    if not reserve_support_send(principal_id):
        raise SupportDeliveryError("SUPPORT_RATE_LIMITED", 429)
    message = build_support_message(request, sender=config.sender, inbox=inbox)
    try:
        send_smtp_message(message, config=config)
    except (OSError, TimeoutError, smtplib.SMTPException) as exc:
        release_support_send(principal_id)
        raise SupportDeliveryError("SUPPORT_DELIVERY_FAILED", 502) from exc
