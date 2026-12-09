"""Customer support messages are emailed to the configured inbox."""

from __future__ import annotations

import smtplib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from edgemint.building_blocks.settings import Settings
from edgemint.dev import email_otp, portal_api, support_mail
from edgemint.dev.support_mail import CustomerSupportMessage, build_support_message
from edgemint.security.tokens import BrowserSessionRecord, BrowserSessionStore
from edgemint.services import api_gateway
from fastapi.testclient import TestClient

pytestmark = pytest.mark.filterwarnings("ignore::jwt.InsecureKeyLengthWarning")
TOKEN = "support-session-token"  # noqa: S105


def _record(principal_id: UUID, workspace_id: UUID) -> BrowserSessionRecord:
    now = datetime.now(UTC)
    return BrowserSessionRecord(
        session_id=UUID(int=9),
        public_id="ses_support",
        principal_id=principal_id,
        workspace_id=workspace_id,
        authorization_generation=1,
        risk_state="normal",
        revoked=False,
        absolute_expires_at=now + timedelta(hours=1),
        idle_expires_at=now + timedelta(minutes=30),
        audience="portal",
    )


@pytest.fixture
def gateway(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    email_otp.reset_email_otp_challenges()
    support_mail.reset_support_rate_limit()
    state: dict[str, Any] = {"sent": []}
    settings = Settings(_env_file=None, environment="test", jwt_signing_secret="x" * 32)
    monkeypatch.setattr(api_gateway, "settings", settings)
    monkeypatch.setattr(portal_api, "get_settings", lambda: settings)
    monkeypatch.setenv("EDGEMINT_SUPPORT_INBOX", "FibonAI Support <support@example.com>")
    monkeypatch.setenv("EDGEMINT_OTP_SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("EDGEMINT_OTP_SMTP_SECURITY", "starttls")
    monkeypatch.setenv("EDGEMINT_OTP_SMTP_USERNAME", "mailer@example.com")
    monkeypatch.setenv("EDGEMINT_OTP_SMTP_PASSWORD", "app-password")
    monkeypatch.setenv("EDGEMINT_OTP_SMTP_FROM", "FibonAI <mailer@example.com>")

    @asynccontextmanager
    async def fake_transaction(**_: Any) -> AsyncIterator[object]:
        yield object()

    async def fake_load(self: BrowserSessionStore, _conn: object, *, session_token: str) -> Any:
        return state.get("record") if session_token == TOKEN else None

    async def fake_slide(self: BrowserSessionStore, _conn: object, **_: Any) -> None:
        return None

    async def hydrate() -> None:
        return None

    def capture(message: Any, *, config: Any) -> None:
        state["sent"].append((message, config))

    monkeypatch.setattr(api_gateway, "transaction", fake_transaction)
    monkeypatch.setattr(portal_api, "transaction", fake_transaction)
    monkeypatch.setattr(BrowserSessionStore, "load_by_token", fake_load)
    monkeypatch.setattr(BrowserSessionStore, "slide_expiry", fake_slide)
    monkeypatch.setattr(email_otp, "hydrate_local_accounts", hydrate)
    monkeypatch.setattr(support_mail, "send_smtp_message", capture)
    yield state
    support_mail.reset_support_rate_limit()
    email_otp.reset_email_otp_challenges()


def _client() -> TestClient:
    client = TestClient(api_gateway.app)
    client.cookies.set(BrowserSessionStore.DEV_SESSION_COOKIE, TOKEN)
    return client


def test_support_message_keeps_the_customer_reply_address_out_of_other_headers() -> None:
    message = build_support_message(
        CustomerSupportMessage(
            subject="Need help\nBcc: attacker@example.com",
            body="The total is 42.\nPlease call me.",
            customer_name="Ada",
            customer_email="ada@example.com",
            principal_id="principal-1",
            workspace_id="workspace-1",
        ),
        sender="FibonAI <mailer@example.com>",
        inbox="support@example.com",
    )
    assert message["To"] == "support@example.com"
    assert message["Reply-To"] == "ada@example.com"
    assert "\n" not in message["Subject"]
    assert "Bcc" not in message
    assert message["Subject"] == "FibonAI support: Need help Bcc: attacker@example.com"
    body = message.get_content()
    assert "The total is 42." in body
    assert "ada@example.com" in body
    assert "principal-1" in body
    assert "workspace-1" in body


def test_portal_support_message_is_emailed_to_the_inbox(gateway: dict[str, Any]) -> None:
    identity = email_otp.register_local_account("ada@example.com", "portal-password")
    gateway["record"] = _record(identity.principal_id, identity.workspace_id)
    response = _client().post(
        "/v1/support-messages",
        json={"subject": "Invoice question", "message": "The March invoice looks wrong."},
    )
    assert response.status_code == 202, response.text
    assert response.json() == {"accepted": True}
    [(message, config)] = gateway["sent"]
    assert message["To"] == "support@example.com"
    assert message["Reply-To"] == "ada@example.com"
    assert message["Subject"] == "FibonAI support: Invoice question"
    assert "The March invoice looks wrong." in message.get_content()
    assert config.host == "smtp.example.com"


def test_support_message_requires_a_signed_in_customer(gateway: dict[str, Any]) -> None:
    _ = gateway
    client = TestClient(api_gateway.app)
    response = client.post(
        "/v1/support-messages",
        json={"subject": "Hello", "message": "Is anyone there?"},
    )
    assert response.status_code == 401
    assert gateway["sent"] == []


def test_support_message_rejects_blank_text_and_uses_the_default_inbox(
    gateway: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    identity = email_otp.register_local_account("blank@example.com", "portal-password")
    gateway["record"] = _record(identity.principal_id, identity.workspace_id)
    blank = _client().post("/v1/support-messages", json={"subject": "   ", "message": "Hello"})
    assert blank.status_code == 422
    assert blank.json()["detail"] == "SUPPORT_SUBJECT_REQUIRED"

    monkeypatch.delenv("EDGEMINT_SUPPORT_INBOX", raising=False)
    default_inbox = _client().post(
        "/v1/support-messages",
        json={"subject": "Hello", "message": "Is anyone there?"},
    )
    assert default_inbox.status_code == 202, default_inbox.text
    [(message, _config)] = gateway["sent"]
    assert message["To"] == "support@fibonai.app"

    gateway["sent"].clear()
    monkeypatch.setenv("EDGEMINT_SUPPORT_INBOX", "not-an-email")
    invalid = _client().post(
        "/v1/support-messages",
        json={"subject": "Hello", "message": "Is anyone there?"},
    )
    assert invalid.status_code == 503
    assert invalid.json()["detail"] == "SUPPORT_EMAIL_UNAVAILABLE"
    assert gateway["sent"] == []


def test_support_message_releases_the_rate_slot_when_smtp_fails(
    gateway: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    identity = email_otp.register_local_account("retry@example.com", "portal-password")
    gateway["record"] = _record(identity.principal_id, identity.workspace_id)

    def fail(message: Any, *, config: Any) -> None:
        raise smtplib.SMTPException("mailbox unavailable")

    monkeypatch.setattr(support_mail, "send_smtp_message", fail)
    failed = _client().post(
        "/v1/support-messages",
        json={"subject": "Hello", "message": "Please retry this."},
    )
    assert failed.status_code == 502
    assert failed.json()["detail"] == "SUPPORT_DELIVERY_FAILED"

    def capture(message: Any, *, config: Any) -> None:
        gateway["sent"].append(message)

    monkeypatch.setattr(support_mail, "send_smtp_message", capture)
    retried = _client().post(
        "/v1/support-messages",
        json={"subject": "Hello", "message": "Please retry this."},
    )
    assert retried.status_code == 202, retried.text
    assert len(gateway["sent"]) == 1


def test_support_message_rate_limit_blocks_the_sixth_send(gateway: dict[str, Any]) -> None:
    identity = email_otp.register_local_account("busy@example.com", "portal-password")
    gateway["record"] = _record(identity.principal_id, identity.workspace_id)
    client = _client()
    for index in range(5):
        sent = client.post(
            "/v1/support-messages",
            json={"subject": f"Note {index}", "message": "Still need help."},
        )
        assert sent.status_code == 202, sent.text
    blocked = client.post(
        "/v1/support-messages",
        json={"subject": "One more", "message": "This one should wait."},
    )
    assert blocked.status_code == 429
    assert blocked.json()["detail"] == "SUPPORT_RATE_LIMITED"
    assert len(gateway["sent"]) == 5
