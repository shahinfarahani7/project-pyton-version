from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta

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


def test_http_signup_opens_a_session_without_touching_the_database(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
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
    created = client.post(
        "/auth/email-signup",
        json={"email": "new-user@example.com", "password": "new-password"},
    )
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
    created = client.post(
        "/auth/email-signup",
        json={"email": "split@example.com", "password": "split-password"},
        headers=worker,
    )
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
