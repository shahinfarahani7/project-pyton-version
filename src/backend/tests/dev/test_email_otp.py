from __future__ import annotations

import os
import smtplib
from datetime import UTC, datetime, timedelta
from typing import ClassVar

import pytest
from edgemint.building_blocks.settings import Settings
from edgemint.dev import email_otp
from edgemint.dev.fixtures import DEV_PRINCIPAL_ID, DEV_WORKSPACE_PRIMARY
from edgemint.services import api_gateway
from fastapi.testclient import TestClient

TEST_SIGNING_SECRET = "x" * 32

pytestmark = pytest.mark.filterwarnings("ignore::jwt.InsecureKeyLengthWarning")


@pytest.fixture(autouse=True)
def _clear_challenges() -> None:
    email_otp.reset_email_otp_challenges()


def test_unknown_email_is_rejected() -> None:
    with pytest.raises(email_otp.EmailOtpError, match="not registered"):
        email_otp.request_email_otp("nobody@example.com")


def test_valid_code_is_single_use_and_dispatches_email() -> None:
    sent: list[tuple[str, str]] = []

    def send(recipient: str, code: str) -> bool:
        sent.append((recipient, code))
        return True

    issued = email_otp.request_email_otp(email_otp.DEV_LOGIN_EMAIL, send=send)
    assert issued.expires_in_seconds == 120
    assert issued.email_dispatched is True
    assert sent == [(email_otp.DEV_LOGIN_EMAIL, issued.code)]
    assert len(issued.code) == 6 and issued.code.isdigit()

    identity = email_otp.verify_email_otp(
        issued.challenge_id,
        email_otp.DEV_LOGIN_EMAIL,
        issued.code,
    )
    assert identity.principal_id == DEV_PRINCIPAL_ID
    assert identity.workspace_id == DEV_WORKSPACE_PRIMARY
    assert identity.role == "customer"

    with pytest.raises(email_otp.EmailOtpError, match="invalid or expired"):
        email_otp.verify_email_otp(issued.challenge_id, email_otp.DEV_LOGIN_EMAIL, issued.code)


def test_wrong_code_does_not_authenticate_and_locks_after_max_attempts() -> None:
    issued = email_otp.request_email_otp(email_otp.DEV_LOGIN_EMAIL)
    for _ in range(email_otp.MAX_ATTEMPTS):
        with pytest.raises(email_otp.EmailOtpError, match="invalid or expired"):
            email_otp.verify_email_otp(issued.challenge_id, email_otp.DEV_LOGIN_EMAIL, "000000")
    with pytest.raises(email_otp.EmailOtpError, match="invalid or expired"):
        email_otp.verify_email_otp(issued.challenge_id, email_otp.DEV_LOGIN_EMAIL, issued.code)


def test_expired_code_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(email_otp, "OTP_TTL", timedelta(seconds=-1))
    issued = email_otp.request_email_otp(
        email_otp.DEV_LOGIN_EMAIL,
        now=datetime(2026, 10, 7, tzinfo=UTC),
    )
    with pytest.raises(email_otp.EmailOtpError, match="invalid or expired"):
        email_otp.verify_email_otp(
            issued.challenge_id,
            email_otp.DEV_LOGIN_EMAIL,
            issued.code,
            now=datetime(2026, 10, 7, tzinfo=UTC),
        )


def test_http_challenge_rejects_a_wrong_code(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("EDGEMINT_OTP_SMTP_HOST", raising=False)
    monkeypatch.setattr(
        api_gateway,
        "settings",
        Settings(
            _env_file=None,
            environment="test",
            jwt_signing_secret=TEST_SIGNING_SECRET,
            database_url=os.environ.get("EDGEMINT_DATABASE_URL"),
            otp_expose_dev_code=True,
        ),
    )
    client = TestClient(api_gateway.app)
    created = client.post(
        "/auth/email-otp/challenges",
        json={"email": email_otp.DEV_LOGIN_EMAIL},
    )
    assert created.status_code == 200, created.text
    body = created.json()
    assert len(body["devCode"]) == 6
    wrong = "000000" if body["devCode"] != "000000" else "111111"
    rejected = client.post(
        "/auth/email-otp/verify",
        json={
            "challengeId": body["challengeId"],
            "email": email_otp.DEV_LOGIN_EMAIL,
            "code": wrong,
        },
    )
    assert rejected.status_code == 401, rejected.text


@pytest.mark.parametrize("environment", ["development", "test"])
def test_http_challenge_does_not_return_the_code_by_default(
    monkeypatch: pytest.MonkeyPatch, environment: str
) -> None:
    monkeypatch.delenv("EDGEMINT_OTP_SMTP_HOST", raising=False)
    monkeypatch.delenv("EDGEMINT_OTP_EXPOSE_DEV_CODE", raising=False)
    monkeypatch.setattr(api_gateway, "_try_send_otp", lambda recipient, code: False)
    monkeypatch.setattr(
        api_gateway,
        "settings",
        Settings(
            _env_file=None,
            environment=environment,
            jwt_signing_secret=TEST_SIGNING_SECRET,
            database_url=os.environ.get("EDGEMINT_DATABASE_URL"),
        ),
    )
    created = TestClient(api_gateway.app).post(
        "/auth/email-otp/challenges",
        json={"email": email_otp.DEV_LOGIN_EMAIL},
    )
    assert created.status_code == 200, created.text
    assert "devCode" not in created.json()
    assert created.json()["challengeId"]


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_dev_code_exposure_is_rejected_outside_local_environments(environment: str) -> None:
    with pytest.raises(ValueError, match="OTP_DEV_CODE_EXPOSURE_FORBIDDEN"):
        Settings(
            _env_file=None,
            environment=environment,
            jwt_signing_secret=TEST_SIGNING_SECRET,
            otp_expose_dev_code=True,
        )


def test_password_accepts_the_local_account_and_rejects_other_secrets() -> None:
    identity = email_otp.verify_email_password(
        email_otp.DEV_LOGIN_EMAIL,
        email_otp.DEV_LOGIN_PASSWORD,
    )
    assert identity.principal_id == DEV_PRINCIPAL_ID
    assert identity.workspace_id == DEV_WORKSPACE_PRIMARY
    assert identity.role == "customer"
    with pytest.raises(email_otp.EmailOtpError, match="incorrect"):
        email_otp.verify_email_password(email_otp.DEV_LOGIN_EMAIL, "wrong-password")
    with pytest.raises(email_otp.EmailOtpError, match="incorrect"):
        email_otp.verify_email_password("nobody@example.com", email_otp.DEV_LOGIN_PASSWORD)


def test_password_locks_after_repeated_failures() -> None:
    for _ in range(email_otp.PASSWORD_MAX_ATTEMPTS):
        with pytest.raises(email_otp.EmailOtpError, match="incorrect"):
            email_otp.verify_email_password(email_otp.DEV_LOGIN_EMAIL, "wrong-password")
    with pytest.raises(email_otp.EmailOtpError, match="incorrect"):
        email_otp.verify_email_password(email_otp.DEV_LOGIN_EMAIL, email_otp.DEV_LOGIN_PASSWORD)


def test_worker_and_portal_sign_in_last_thirty_days() -> None:
    worker_absolute, worker_idle = api_gateway.browser_session_ttl(
        "worker",
        settings_ttl_seconds=2_592_000,
    )
    portal_absolute, portal_idle = api_gateway.browser_session_ttl(
        None,
        settings_ttl_seconds=2_592_000,
    )
    assert worker_absolute == timedelta(days=30)
    assert worker_idle == timedelta(days=30)
    assert portal_absolute == timedelta(days=30)
    assert portal_idle == timedelta(days=30)


def test_http_wrong_password_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        api_gateway,
        "settings",
        Settings(
            _env_file=None,
            environment="test",
            jwt_signing_secret=TEST_SIGNING_SECRET,
            database_url=os.environ.get("EDGEMINT_DATABASE_URL"),
        ),
    )
    client = TestClient(api_gateway.app)
    rejected = client.post(
        "/auth/email-password",
        json={"email": email_otp.DEV_LOGIN_EMAIL, "password": "wrong-password"},
    )
    assert rejected.status_code == 401, rejected.text


def test_email_otp_is_unavailable_outside_local_bff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        api_gateway,
        "settings",
        Settings(
            _env_file=None,
            environment="production",
            jwt_signing_secret=TEST_SIGNING_SECRET,
            database_url=os.environ.get("EDGEMINT_DATABASE_URL"),
        ),
    )
    client = TestClient(api_gateway.app)
    response = client.post(
        "/auth/email-otp/challenges",
        json={"email": email_otp.DEV_LOGIN_EMAIL},
    )
    assert response.status_code == 503
    password = client.post(
        "/auth/email-password",
        json={"email": email_otp.DEV_LOGIN_EMAIL, "password": email_otp.DEV_LOGIN_PASSWORD},
    )
    assert password.status_code == 503
    signup = client.post(
        "/auth/email-signup",
        json={"email": "new-user@example.com", "password": "new-password"},
    )
    assert signup.status_code == 503
    reset = client.post(
        "/auth/email-password/reset",
        json={"email": email_otp.DEV_LOGIN_EMAIL},
    )
    assert reset.status_code == 503


def test_new_challenge_invalidates_the_previous_code() -> None:
    first = email_otp.request_email_otp(email_otp.DEV_LOGIN_EMAIL)
    second = email_otp.request_email_otp(email_otp.DEV_LOGIN_EMAIL)
    with pytest.raises(email_otp.EmailOtpError, match="invalid or expired"):
        email_otp.verify_email_otp(first.challenge_id, email_otp.DEV_LOGIN_EMAIL, first.code)
    email_otp.verify_email_otp(second.challenge_id, email_otp.DEV_LOGIN_EMAIL, second.code)


def test_signup_creates_a_password_account_that_can_receive_a_code() -> None:
    identity = email_otp.register_local_account("new-user@example.com", "new-password")
    assert identity.role == "customer"
    assert identity.principal_id != DEV_PRINCIPAL_ID
    assert identity.workspace_id != DEV_WORKSPACE_PRIMARY
    assert email_otp.is_registered_principal(identity.principal_id)
    assert email_otp.principal_can_access_workspace(identity.principal_id, identity.workspace_id)
    assert not email_otp.principal_can_access_workspace(identity.principal_id, DEV_WORKSPACE_PRIMARY)
    signed_in = email_otp.verify_email_password("new-user@example.com", "new-password")
    assert signed_in.principal_id == identity.principal_id
    assert signed_in.workspace_id == identity.workspace_id
    profile = email_otp.profile_for_principal(identity.principal_id)
    assert profile is not None
    assert profile["email"] == "new-user@example.com"
    issued = email_otp.request_email_otp("new-user@example.com")
    verified = email_otp.verify_email_otp(issued.challenge_id, "new-user@example.com", issued.code)
    assert verified.principal_id == identity.principal_id
    assert verified.workspace_id == identity.workspace_id


def test_signup_isolates_each_account_to_its_own_workspace() -> None:
    first = email_otp.register_local_account("first@example.com", "password-one")
    second = email_otp.register_local_account("second@example.com", "password-two")
    assert first.workspace_id != second.workspace_id
    assert first.principal_id != second.principal_id
    assert email_otp.workspaces_for_principal(first.principal_id)[0]["id"] == str(first.workspace_id)
    assert email_otp.workspaces_for_principal(second.principal_id)[0]["id"] == str(second.workspace_id)
    assert not email_otp.principal_can_access_workspace(first.principal_id, second.workspace_id)
    assert not email_otp.principal_can_access_workspace(second.principal_id, first.workspace_id)


def test_signup_rejects_a_duplicate_or_short_password() -> None:
    with pytest.raises(email_otp.EmailOtpError, match="already registered") as duplicate:
        email_otp.register_local_account(email_otp.DEV_LOGIN_EMAIL, "another-password")
    assert duplicate.value.status == 409
    with pytest.raises(email_otp.EmailOtpError, match="at least 8") as short:
        email_otp.register_local_account("short@example.com", "short")
    assert short.value.status == 422


def _signup_over_http(client: TestClient, email: str, password: str, headers: dict | None = None):
    pending = client.post("/auth/email-signup", json={"email": email}, headers=headers or {})
    if pending.status_code != 202:
        return pending
    body = pending.json()
    confirmed = client.post(
        "/auth/email-signup/verify",
        json={"challengeId": body["challengeId"], "email": email, "code": body["devCode"]},
        headers=headers or {},
    )
    assert confirmed.status_code == 200, confirmed.text
    return client.post(
        "/auth/email-signup/complete",
        json={"email": email, "signupToken": confirmed.json()["signupToken"], "password": password},
        headers=headers or {},
    )


def test_http_password_reset_signs_in_with_the_new_password_and_keeps_the_old_one_if_save_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    email_otp.register_local_account("reset-http@example.com", "old-password")
    monkeypatch.setattr(api_gateway, "_try_send_otp", lambda recipient, code, purpose="login": False)
    monkeypatch.setattr(
        api_gateway,
        "settings",
        Settings(
            _env_file=None,
            environment="test",
            jwt_signing_secret=TEST_SIGNING_SECRET,
            database_url=os.environ.get("EDGEMINT_DATABASE_URL"),
            otp_expose_dev_code=True,
        ),
    )

    async def hydrate() -> None:
        return None

    async def persist(email: str) -> None:
        assert email == "reset-http@example.com"

    async def issue(response, request, **kwargs):
        assert kwargs["details"]["method"] == "email_password_reset"
        return api_gateway.SessionResponse(
            sessionPublicId="ses_reset",
            workspaceId=kwargs["workspace_id"],
            authorizationGeneration=1,
            expiresAt=datetime(2026, 12, 31, tzinfo=UTC),
            role=kwargs["role"],
        )

    monkeypatch.setattr(email_otp, "hydrate_local_accounts", hydrate)
    monkeypatch.setattr(email_otp, "persist_local_password", persist)
    monkeypatch.setattr(api_gateway, "_issue_browser_session", issue)
    client = TestClient(api_gateway.app)
    pending = client.post("/auth/email-password/reset", json={"email": "reset-http@example.com"})
    assert pending.status_code == 202, pending.text
    body = pending.json()
    assert "edgemint-dev" not in pending.text
    confirmed = client.post(
        "/auth/email-password/reset/verify",
        json={"challengeId": body["challengeId"], "email": "reset-http@example.com", "code": body["devCode"]},
    )
    assert confirmed.status_code == 200, confirmed.text
    created = client.post(
        "/auth/email-password/reset/complete",
        json={
            "email": "reset-http@example.com",
            "resetToken": confirmed.json()["resetToken"],
            "password": "new-password",
        },
    )
    assert created.status_code == 200, created.text
    email_otp.verify_email_password("reset-http@example.com", "new-password")

    email_otp.register_local_account("reset-fail@example.com", "kept-password")

    async def fail(email: str) -> None:
        raise RuntimeError("database down")

    monkeypatch.setattr(email_otp, "persist_local_password", fail)
    pending = client.post("/auth/email-password/reset", json={"email": "reset-fail@example.com"})
    body = pending.json()
    confirmed = client.post(
        "/auth/email-password/reset/verify",
        json={"challengeId": body["challengeId"], "email": "reset-fail@example.com", "code": body["devCode"]},
    )
    failed = client.post(
        "/auth/email-password/reset/complete",
        json={
            "email": "reset-fail@example.com",
            "resetToken": confirmed.json()["resetToken"],
            "password": "lost-password",
        },
    )
    assert failed.status_code == 503, failed.text
    email_otp.verify_email_password("reset-fail@example.com", "kept-password")


def test_http_signup_opens_a_session_without_touching_the_database(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(api_gateway, "_try_send_otp", lambda recipient, code, purpose="login": False)
    monkeypatch.setattr(
        api_gateway,
        "settings",
        Settings(
            _env_file=None,
            environment="test",
            jwt_signing_secret=TEST_SIGNING_SECRET,
            database_url=os.environ.get("EDGEMINT_DATABASE_URL"),
            otp_expose_dev_code=True,
        ),
    )

    async def hydrate() -> None:
        return None

    async def persist(identity: email_otp.LoginIdentity, email: str) -> None:
        assert email == "new-user@example.com"
        assert identity.workspace_id != DEV_WORKSPACE_PRIMARY
        assert identity.principal_id != DEV_PRINCIPAL_ID

    async def issue(response, request, **kwargs):
        return api_gateway.SessionResponse(
            sessionPublicId="ses_signup",
            workspaceId=kwargs["workspace_id"],
            authorizationGeneration=1,
            expiresAt=datetime(2026, 12, 31, tzinfo=UTC),
            role=kwargs["role"],
        )

    monkeypatch.setattr(email_otp, "hydrate_local_accounts", hydrate)
    monkeypatch.setattr(email_otp, "persist_local_account", persist)
    monkeypatch.setattr(api_gateway, "_issue_browser_session", issue)
    client = TestClient(api_gateway.app)
    created = _signup_over_http(client, "new-user@example.com", "new-password")
    assert created.status_code == 201, created.text
    assert created.json()["role"] == "customer"
    rejected = client.post(
        "/auth/email-signup",
        json={"email": "new-user@example.com", "password": "new-password"},
    )
    assert rejected.status_code == 409, rejected.text


def test_app_and_portal_accounts_are_separate_per_email() -> None:
    app_identity = email_otp.register_local_account("phone@example.com", "phone-password", audience="app")
    assert app_identity.audience == "app"
    assert not email_otp.is_registered_principal(app_identity.principal_id)
    assert email_otp.audience_for_principal(app_identity.principal_id) == "app"
    with pytest.raises(email_otp.EmailOtpError) as other_app:
        email_otp.register_local_account("phone@example.com", "phone-password", audience="portal")
    assert other_app.value.status == 409
    assert other_app.value.code == "EMAIL_REGISTERED_FOR_OTHER_APP"
    with pytest.raises(email_otp.EmailOtpError, match="already registered"):
        email_otp.register_local_account("phone@example.com", "phone-password", audience="app")


def test_sign_in_rejects_an_account_from_the_other_app() -> None:
    email_otp.register_local_account("phone2@example.com", "phone-password", audience="app")
    signed_in = email_otp.verify_email_password("phone2@example.com", "phone-password", audience="app")
    assert signed_in.audience == "app"
    with pytest.raises(email_otp.EmailOtpError) as mismatch:
        email_otp.verify_email_password("phone2@example.com", "phone-password", audience="portal")
    assert mismatch.value.status == 403
    assert mismatch.value.code == "ACCOUNT_AUDIENCE_MISMATCH"
    with pytest.raises(email_otp.EmailOtpError) as wrong_password:
        email_otp.verify_email_password("phone2@example.com", "wrong-password", audience="portal")
    assert wrong_password.value.status == 401
    with pytest.raises(email_otp.EmailOtpError) as otp_mismatch:
        email_otp.request_email_otp(email_otp.DEV_LOGIN_EMAIL, audience="app")
    assert otp_mismatch.value.code == "ACCOUNT_AUDIENCE_MISMATCH"


def test_http_signup_and_sign_in_use_the_client_header_audience(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(api_gateway, "_try_send_otp", lambda recipient, code, purpose="login": False)
    monkeypatch.setattr(
        api_gateway,
        "settings",
        Settings(
            _env_file=None,
            environment="test",
            jwt_signing_secret=TEST_SIGNING_SECRET,
            database_url=os.environ.get("EDGEMINT_DATABASE_URL"),
            otp_expose_dev_code=True,
        ),
    )
    persisted: list[str] = []
    issued: list[str | None] = []

    async def hydrate() -> None:
        return None

    async def persist(identity: email_otp.LoginIdentity, email: str) -> None:
        persisted.append(identity.audience)

    async def issue(response, request, **kwargs):
        issued.append(kwargs.get("audience"))
        return api_gateway.SessionResponse(
            sessionPublicId="ses_audience",
            workspaceId=kwargs["workspace_id"],
            authorizationGeneration=1,
            expiresAt=datetime(2026, 12, 31, tzinfo=UTC),
            role=kwargs["role"],
        )

    monkeypatch.setattr(email_otp, "hydrate_local_accounts", hydrate)
    monkeypatch.setattr(email_otp, "persist_local_account", persist)
    monkeypatch.setattr(api_gateway, "_issue_browser_session", issue)
    client = TestClient(api_gateway.app)
    worker = {"X-Edgemint-Client": "worker"}
    created = _signup_over_http(client, "split@example.com", "split-password", headers=worker)
    assert created.status_code == 201, created.text
    assert persisted == ["app"]
    assert issued == ["app"]
    portal_signup = client.post(
        "/auth/email-signup", json={"email": "split@example.com", "password": "split-password"}
    )
    assert portal_signup.status_code == 409, portal_signup.text
    assert portal_signup.json()["detail"]["code"] == "EMAIL_REGISTERED_FOR_OTHER_APP"
    portal_login = client.post(
        "/auth/email-password", json={"email": "split@example.com", "password": "split-password"}
    )
    assert portal_login.status_code == 403, portal_login.text
    assert portal_login.json()["detail"]["code"] == "ACCOUNT_AUDIENCE_MISMATCH"
    app_login = client.post(
        "/auth/email-password",
        json={"email": "split@example.com", "password": "split-password"},
        headers=worker,
    )
    assert app_login.status_code == 200, app_login.text
    assert issued[-1] == "app"


def test_smtp_config_defaults_to_mailpit_only_in_development() -> None:
    config = email_otp.smtp_config_from_env({}, environment="development")
    assert config == email_otp.SmtpConfig(host="mailpit", port=1025)
    assert email_otp.smtp_config_from_env({}, environment="test") is None


def test_smtp_config_reads_a_real_mail_server() -> None:
    config = email_otp.smtp_config_from_env(
        {
            "EDGEMINT_OTP_SMTP_HOST": "smtp.example.com",
            "EDGEMINT_OTP_SMTP_SECURITY": "STARTTLS",
            "EDGEMINT_OTP_SMTP_USERNAME": "sender@example.com",
            "EDGEMINT_OTP_SMTP_PASSWORD": "app-password",
            "EDGEMINT_OTP_SMTP_FROM": "EdgeMint <sender@example.com>",
        },
        environment="test",
    )
    assert config is not None
    assert (config.host, config.port, config.security) == ("smtp.example.com", 587, "starttls")
    assert (config.username, config.password) == ("sender@example.com", "app-password")
    assert config.sender == "EdgeMint <sender@example.com>"
    ssl_config = email_otp.smtp_config_from_env(
        {"EDGEMINT_OTP_SMTP_HOST": "smtp.example.com", "EDGEMINT_OTP_SMTP_SECURITY": "ssl"},
        environment="test",
    )
    assert ssl_config is not None and ssl_config.port == 465


@pytest.mark.parametrize(
    ("environ", "message"),
    [
        ({"EDGEMINT_OTP_SMTP_SECURITY": "tls"}, "SECURITY"),
        ({"EDGEMINT_OTP_SMTP_PORT": "abc"}, "PORT"),
        ({"EDGEMINT_OTP_SMTP_PORT": "70000"}, "PORT"),
        (
            {"EDGEMINT_OTP_SMTP_USERNAME": "u@example.com", "EDGEMINT_OTP_SMTP_PASSWORD": "p"},
            "login requires",
        ),
        ({"EDGEMINT_OTP_SMTP_SECURITY": "ssl", "EDGEMINT_OTP_SMTP_PASSWORD": "p"}, "USERNAME"),
        ({"EDGEMINT_OTP_SMTP_FROM": "EdgeMint"}, "FROM"),
    ],
)
def test_smtp_config_rejects_unsafe_or_malformed_settings(environ: dict[str, str], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        email_otp.smtp_config_from_env(
            {"EDGEMINT_OTP_SMTP_HOST": "smtp.example.com", **environ},
            environment="test",
        )


class _FakeSmtp:
    instances: ClassVar[list[_FakeSmtp]] = []

    def __init__(self, host: str, port: int, *, timeout: float, context: object | None = None) -> None:
        self.calls: list[str] = [f"connect:{host}:{port}:{'ssl' if context else 'plain'}"]
        self.sent: list = []
        _FakeSmtp.instances.append(self)

    def __enter__(self) -> _FakeSmtp:
        return self

    def __exit__(self, *args: object) -> None:
        self.calls.append("quit")

    def starttls(self, *, context: object) -> None:
        assert context is not None
        self.calls.append("starttls")

    def login(self, username: str, password: str) -> None:
        self.calls.append(f"login:{username}")

    def send_message(self, message) -> None:
        self.calls.append("send")
        self.sent.append(message)


@pytest.mark.parametrize(
    ("security", "factory", "expected"),
    [
        ("none", "SMTP", ["connect:mailpit:1025:plain", "send", "quit"]),
        (
            "starttls",
            "SMTP",
            ["connect:smtp.example.com:587:plain", "starttls", "login:u@example.com", "send", "quit"],
        ),
        ("ssl", "SMTP_SSL", ["connect:smtp.example.com:465:ssl", "login:u@example.com", "send", "quit"]),
    ],
)
def test_deliver_otp_email_negotiates_tls_before_login(
    monkeypatch: pytest.MonkeyPatch, security: str, factory: str, expected: list[str]
) -> None:
    _FakeSmtp.instances.clear()
    monkeypatch.setattr(smtplib, factory, _FakeSmtp)
    if security == "none":
        config = email_otp.SmtpConfig(host="mailpit", port=1025)
    else:
        config = email_otp.SmtpConfig(
            host="smtp.example.com",
            port=465 if security == "ssl" else 587,
            security=security,
            username="u@example.com",
            password="secret",  # noqa: S106  fake SMTP server
            sender="EdgeMint <u@example.com>",
        )
    email_otp.deliver_otp_email("person@example.org", "123456", config=config)
    [smtp] = _FakeSmtp.instances
    assert smtp.calls == expected
    [message] = smtp.sent
    assert message["To"] == "person@example.org"
    assert message["From"] == config.sender
    assert message["Date"]
    assert message["Message-ID"].endswith(f"@{config.sender.rsplit('@', 1)[1].rstrip('>')}>")
    assert message.get_content_type() == "multipart/alternative"
    assert "123456" in _message_part(message, "plain")
    assert "123456" in _message_part(message, "html")


def test_try_send_otp_reports_failure_instead_of_raising(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        api_gateway,
        "settings",
        Settings(
            _env_file=None,
            environment="test",
            jwt_signing_secret=TEST_SIGNING_SECRET,
            database_url=os.environ.get("EDGEMINT_DATABASE_URL"),
        ),
    )
    monkeypatch.setenv("EDGEMINT_OTP_SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("EDGEMINT_OTP_SMTP_SECURITY", "starttls")
    monkeypatch.setenv("EDGEMINT_OTP_SMTP_USERNAME", "u@example.com")
    monkeypatch.setenv("EDGEMINT_OTP_SMTP_PASSWORD", "wrong")

    def reject(recipient: str, code: str, *, config: email_otp.SmtpConfig, purpose: str) -> None:
        raise smtplib.SMTPAuthenticationError(535, b"bad credentials")

    monkeypatch.setattr(email_otp, "deliver_otp_email", reject)
    assert api_gateway._try_send_otp("person@example.org", "123456") is False
    monkeypatch.setenv("EDGEMINT_OTP_SMTP_SECURITY", "none")
    assert api_gateway._try_send_otp("person@example.org", "123456") is False

    delivered: list[str] = []
    monkeypatch.setenv("EDGEMINT_OTP_SMTP_SECURITY", "starttls")
    monkeypatch.setattr(
        email_otp,
        "deliver_otp_email",
        lambda recipient, code, *, config, purpose: delivered.append(
            f"{config.host}:{config.port}:{purpose}"
        ),
    )
    assert api_gateway._try_send_otp("person@example.org", "123456") is True
    assert api_gateway._try_send_otp("person@example.org", "123456", "signup") is True
    assert delivered == ["smtp.example.com:587:login", "smtp.example.com:587:signup"]


def _confirm_signup(email: str, *, audience: str = "portal") -> email_otp.IssuedSignupGrant:
    issued = email_otp.request_signup_otp(email, audience=audience)
    return email_otp.verify_signup_otp(issued.challenge_id, email, issued.code, audience=audience)


def test_signup_asks_for_the_password_only_after_the_emailed_code() -> None:
    sent: list[tuple[str, str]] = []

    def send(recipient: str, code: str) -> bool:
        sent.append((recipient, code))
        return True

    issued = email_otp.request_signup_otp("Pending@Example.com", send=send)
    assert issued.email_dispatched is True
    assert sent == [("pending@example.com", issued.code)]
    with pytest.raises(email_otp.EmailOtpError, match="not registered"):
        email_otp.request_email_otp("pending@example.com")

    wrong = "000000" if issued.code != "000000" else "111111"
    with pytest.raises(email_otp.EmailOtpError, match="invalid or expired"):
        email_otp.verify_signup_otp(issued.challenge_id, "pending@example.com", wrong)

    grant = email_otp.verify_signup_otp(issued.challenge_id, "pending@example.com", issued.code)
    assert grant.expires_in_seconds == 15 * 60
    with pytest.raises(email_otp.EmailOtpError, match="not registered"):
        email_otp.request_email_otp("pending@example.com")
    with pytest.raises(email_otp.EmailOtpError, match="invalid or expired"):
        email_otp.verify_signup_otp(issued.challenge_id, "pending@example.com", issued.code)

    with pytest.raises(email_otp.EmailOtpError, match="at least 8") as short:
        email_otp.complete_signup("pending@example.com", grant.token, "short")
    assert short.value.status == 422
    identity = email_otp.complete_signup("pending@example.com", grant.token, "new-password")
    assert email_otp.is_registered_principal(identity.principal_id)
    signed_in = email_otp.verify_email_password("pending@example.com", "new-password")
    assert signed_in.principal_id == identity.principal_id
    with pytest.raises(email_otp.EmailOtpError, match="expired"):
        email_otp.complete_signup("pending@example.com", grant.token, "other-password")
    email_otp.verify_email_password("pending@example.com", "new-password")


def test_signup_grant_rejects_another_email_another_app_or_a_late_password() -> None:
    grant = _confirm_signup("owner@example.com")
    with pytest.raises(email_otp.EmailOtpError, match="expired"):
        email_otp.complete_signup("intruder@example.com", grant.token, "new-password")
    with pytest.raises(email_otp.EmailOtpError, match="expired"):
        email_otp.complete_signup("owner@example.com", grant.token, "new-password", audience="app")
    with pytest.raises(email_otp.EmailOtpError, match="expired"):
        email_otp.complete_signup("owner@example.com", "not-a-real-token-value", "new-password")
    with pytest.raises(email_otp.EmailOtpError, match="expired"):
        email_otp.complete_signup(
            "owner@example.com",
            grant.token,
            "new-password",
            now=datetime.now(tz=UTC) + email_otp.SIGNUP_GRANT_TTL + timedelta(seconds=1),
        )
    with pytest.raises(email_otp.EmailOtpError, match="expired"):
        email_otp.complete_signup("owner@example.com", grant.token, "new-password")
    with pytest.raises(email_otp.EmailOtpError, match="incorrect"):
        email_otp.verify_email_password("owner@example.com", "new-password")


def test_signup_and_sign_in_codes_are_not_interchangeable() -> None:
    signup = email_otp.request_signup_otp("swap@example.com")
    login = email_otp.request_email_otp(email_otp.DEV_LOGIN_EMAIL)
    with pytest.raises(email_otp.EmailOtpError, match="invalid or expired"):
        email_otp.verify_email_otp(signup.challenge_id, "swap@example.com", signup.code)
    with pytest.raises(email_otp.EmailOtpError, match="invalid or expired"):
        email_otp.verify_signup_otp(login.challenge_id, email_otp.DEV_LOGIN_EMAIL, login.code)
    email_otp.verify_signup_otp(signup.challenge_id, "swap@example.com", signup.code)
    email_otp.verify_email_otp(login.challenge_id, email_otp.DEV_LOGIN_EMAIL, login.code)


def test_signup_code_only_confirms_for_the_app_that_requested_it() -> None:
    issued = email_otp.request_signup_otp("phone3@example.com", audience="app")
    with pytest.raises(email_otp.EmailOtpError, match="invalid or expired"):
        email_otp.verify_signup_otp(issued.challenge_id, "phone3@example.com", issued.code, audience="portal")
    grant = email_otp.verify_signup_otp(
        issued.challenge_id, "phone3@example.com", issued.code, audience="app"
    )
    identity = email_otp.complete_signup("phone3@example.com", grant.token, "phone-password", audience="app")
    assert identity.audience == "app"


def test_signup_request_rejects_a_registered_email_before_sending() -> None:
    def send(recipient: str, code: str) -> bool:
        raise AssertionError("no code should be sent")

    with pytest.raises(email_otp.EmailOtpError, match="already registered"):
        email_otp.request_signup_otp(email_otp.DEV_LOGIN_EMAIL, send=send)


def test_password_reset_replaces_only_the_confirmed_accounts_password() -> None:
    identity = email_otp.register_local_account("reset@example.com", "old-password")
    sent: list[tuple[str, str]] = []

    def send(recipient: str, code: str) -> bool:
        sent.append((recipient, code))
        return True

    issued = email_otp.request_password_reset_otp("Reset@Example.com", send=send)
    assert sent == [("reset@example.com", issued.code)]
    grant = email_otp.verify_password_reset_otp(issued.challenge_id, "reset@example.com", issued.code)
    with pytest.raises(email_otp.EmailOtpError, match="at least 8") as short:
        email_otp.complete_password_reset("reset@example.com", grant.token, "short")
    assert short.value.status == 422
    replaced = email_otp.complete_password_reset("reset@example.com", grant.token, "new-password")
    assert replaced.principal_id == identity.principal_id
    assert replaced.workspace_id == identity.workspace_id
    with pytest.raises(email_otp.EmailOtpError, match="incorrect"):
        email_otp.verify_email_password("reset@example.com", "old-password")
    signed_in = email_otp.verify_email_password("reset@example.com", "new-password")
    assert signed_in.principal_id == identity.principal_id
    with pytest.raises(email_otp.EmailOtpError, match="expired"):
        email_otp.complete_password_reset("reset@example.com", grant.token, "another-password-1")


def test_password_reset_does_not_email_an_unknown_address() -> None:
    def send(recipient: str, code: str) -> bool:
        raise AssertionError("no code should be sent")

    with pytest.raises(email_otp.EmailOtpError, match="not registered"):
        email_otp.request_password_reset_otp("nobody@example.com", send=send)


def test_password_reset_code_cannot_sign_in_or_create_an_account() -> None:
    email_otp.register_local_account("owned@example.com", "old-password")
    issued = email_otp.request_password_reset_otp("owned@example.com")
    with pytest.raises(email_otp.EmailOtpError, match="invalid or expired"):
        email_otp.verify_email_otp(issued.challenge_id, "owned@example.com", issued.code)
    with pytest.raises(email_otp.EmailOtpError, match="invalid or expired"):
        email_otp.verify_signup_otp(issued.challenge_id, "owned@example.com", issued.code)
    email_otp.verify_email_password("owned@example.com", "old-password")


def test_password_reset_stays_on_the_app_that_owns_the_account() -> None:
    email_otp.register_local_account("phone-reset@example.com", "phone-password", audience="app")
    with pytest.raises(email_otp.EmailOtpError) as mismatch:
        email_otp.request_password_reset_otp("phone-reset@example.com", audience="portal")
    assert mismatch.value.status == 403
    issued = email_otp.request_password_reset_otp("phone-reset@example.com", audience="app")
    with pytest.raises(email_otp.EmailOtpError, match="invalid or expired"):
        email_otp.verify_password_reset_otp(
            issued.challenge_id, "phone-reset@example.com", issued.code, audience="portal"
        )


def test_signup_is_rejected_if_the_email_was_registered_meanwhile() -> None:
    grant = _confirm_signup("race@example.com")
    email_otp.register_local_account("race@example.com", "other-password")
    with pytest.raises(email_otp.EmailOtpError, match="already registered"):
        email_otp.complete_signup("race@example.com", grant.token, "first-password")
    email_otp.verify_email_password("race@example.com", "other-password")


def _message_part(message, preference: str) -> str:
    part = message.get_body(preferencelist=(preference,))
    assert part is not None
    return part.get_content()


def test_signup_email_says_it_confirms_the_address() -> None:
    message = email_otp.build_otp_message(
        "person@example.org", "654321", sender="FibonAi <noreply@fibonai.app>", purpose="signup"
    )
    plain = _message_part(message, "plain")
    html = _message_part(message, "html")
    assert message["Subject"] == "Confirm your FibonAi email"
    assert message.get_content_type() == "multipart/alternative"
    assert "Your FibonAi email confirmation code is 654321." in plain
    assert "If you did not create an account, ignore this email." in plain
    assert "654321" in html
    assert "Create account" in html
    assert "#cdae6f" in html
    assert "Your ideas. A connected world of intelligence." in html
    assert "EdgeMint" not in message.as_string()


def test_reset_email_says_it_resets_the_password() -> None:
    message = email_otp.build_otp_message(
        "person@example.org", "482913", sender="FibonAi <noreply@fibonai.app>", purpose="reset"
    )
    plain = _message_part(message, "plain")
    html = _message_part(message, "html")
    assert message["Subject"] == "Reset your FibonAi password"
    assert "Your FibonAi password reset code is 482913." in plain
    assert "If you did not ask to reset your password, ignore this email." in plain
    assert "Reset password" in html
    assert "someone asked to reset the password for this address" in html
    assert "EdgeMint" not in message.as_string()


def test_sign_in_email_names_fibonai_not_the_internal_codename() -> None:
    message = email_otp.build_otp_message(
        "person@example.org", "123456", sender="FibonAi <noreply@fibonai.app>"
    )
    plain = _message_part(message, "plain")
    html = _message_part(message, "html")
    assert message["Subject"] == "Your FibonAi sign-in code"
    assert "Your FibonAi sign-in code is 123456." in plain
    assert "If you did not try to sign in, ignore this email." in plain
    assert "Your FibonAi sign-in code is 123456." in html
    assert html.count(">1<") == 1
    assert ">2<" in html and ">6<" in html
    assert "#0b0c0f" in html
    assert "EdgeMint" not in message.as_string()


def test_otp_html_escapes_a_code_that_is_not_digits() -> None:
    message = email_otp.build_otp_message(
        "person@example.org", "<script>", sender="FibonAi <noreply@fibonai.app>"
    )
    html = _message_part(message, "html")
    assert "<script>" not in html
    assert "&lt;script&gt;" in html
    assert "Your FibonAi sign-in code is <script>." in _message_part(message, "plain")


def test_http_signup_sets_the_password_after_the_code_and_then_allows_password_sign_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[tuple[str, str, str]] = []
    monkeypatch.setattr(
        api_gateway,
        "_try_send_otp",
        lambda recipient, code, purpose="login": sent.append((recipient, code, purpose)) or True,
    )
    monkeypatch.setattr(
        api_gateway,
        "settings",
        Settings(
            _env_file=None,
            environment="test",
            jwt_signing_secret=TEST_SIGNING_SECRET,
            database_url=os.environ.get("EDGEMINT_DATABASE_URL"),
        ),
    )

    async def hydrate() -> None:
        return None

    persisted: list[str] = []

    async def persist(identity: email_otp.LoginIdentity, email: str) -> None:
        persisted.append(email)

    async def issue(response, request, **kwargs):
        return api_gateway.SessionResponse(
            sessionPublicId="ses_verified",
            workspaceId=kwargs["workspace_id"],
            authorizationGeneration=1,
            expiresAt=datetime(2026, 12, 31, tzinfo=UTC),
            role=kwargs["role"],
        )

    monkeypatch.setattr(email_otp, "hydrate_local_accounts", hydrate)
    monkeypatch.setattr(email_otp, "persist_local_account", persist)
    monkeypatch.setattr(api_gateway, "_issue_browser_session", issue)
    client = TestClient(api_gateway.app)
    email = "verify-me@example.com"
    pending = client.post("/auth/email-signup", json={"email": email})
    assert pending.status_code == 202, pending.text
    body = pending.json()
    assert body["emailDispatched"] is True
    assert "devCode" not in body
    [(recipient, code, purpose)] = sent
    assert (recipient, purpose) == (email, "signup")

    confirmed = client.post(
        "/auth/email-signup/verify",
        json={"challengeId": body["challengeId"], "email": email, "code": code},
    )
    assert confirmed.status_code == 200, confirmed.text
    grant = confirmed.json()
    assert grant["expiresInSeconds"] == 900
    assert "sessionPublicId" not in grant
    assert persisted == []
    early = client.post("/auth/email-password", json={"email": email, "password": "new-password"})
    assert early.status_code == 401, early.text

    short = client.post(
        "/auth/email-signup/complete",
        json={"email": email, "signupToken": grant["signupToken"], "password": "short"},
    )
    assert short.status_code == 422, short.text
    completed = client.post(
        "/auth/email-signup/complete",
        json={"email": email, "signupToken": grant["signupToken"], "password": "new-password"},
    )
    assert completed.status_code == 201, completed.text
    assert persisted == [email]
    signed_in = client.post("/auth/email-password", json={"email": email, "password": "new-password"})
    assert signed_in.status_code == 200, signed_in.text


