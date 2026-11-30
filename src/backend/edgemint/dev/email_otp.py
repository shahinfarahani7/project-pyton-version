"""Development email one-time-code challenges for the customer portal BFF.

Production customer sign-in remains Cognito OIDC. These challenges exist only so
local and test sessions can be opened after an email code check.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import smtplib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from uuid import UUID, uuid4

from edgemint.building_blocks.ids import public_id
from edgemint.dev import fixtures
from edgemint.dev.fixtures import DEV_PRINCIPAL_ID, DEV_WORKSPACE_PRIMARY
from edgemint.security.account_audience import (
    ACCOUNT_AUDIENCE_MISMATCH,
    APP_AUDIENCE,
    AUDIENCES,
    EMAIL_REGISTERED_FOR_OTHER_APP,
    PORTAL_AUDIENCE,
)

DEV_LOGIN_EMAIL = "dev-user@edgemint.local"
DEV_LOGIN_PASSWORD = "edgemint-dev"  # noqa: S105  local fixture only; production uses OIDC
OTP_TTL = timedelta(minutes=5)
MAX_ATTEMPTS = 5
PASSWORD_MAX_ATTEMPTS = 5
MIN_PASSWORD_LENGTH = 8
_PASSWORD_SALT = b"edgemint-local-login"

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_CODE_RE = re.compile(r"^\d{6}$")


def _password_hash(password: str) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), _PASSWORD_SALT, 100_000)


@dataclass(frozen=True, slots=True)
class LocalAccount:
    principal_id: UUID
    workspace_id: UUID
    role: str
    password_hash: bytes
    audience: str = PORTAL_AUDIENCE


@dataclass(frozen=True, slots=True)
class LoginIdentity:
    principal_id: UUID
    workspace_id: UUID
    role: str
    audience: str = PORTAL_AUDIENCE


_ACCOUNTS: dict[str, LocalAccount] = {
    DEV_LOGIN_EMAIL: LocalAccount(
        DEV_PRINCIPAL_ID,
        DEV_WORKSPACE_PRIMARY,
        "customer",
        _password_hash(DEV_LOGIN_PASSWORD),
        PORTAL_AUDIENCE,
    ),
}


def _other_app_error() -> EmailOtpError:
    return EmailOtpError(
        "This email is registered for the other FibonAi app.",
        status=409,
        code=EMAIL_REGISTERED_FOR_OTHER_APP,
    )


def _audience_mismatch_error(account_audience: str) -> EmailOtpError:
    where = "the FibonAi phone app" if account_audience == APP_AUDIENCE else "the FibonAi portal"
    return EmailOtpError(
        f"This account belongs to {where}. Sign in there instead.",
        status=403,
        code=ACCOUNT_AUDIENCE_MISMATCH,
    )


def _require_audience(account: LocalAccount, audience: str | None) -> None:
    if audience is not None and account.audience != audience:
        raise _audience_mismatch_error(account.audience)


class EmailOtpError(Exception):
    def __init__(self, detail: str, *, status: int = 401, code: str = "AUTH_INVALID_CREDENTIAL") -> None:
        super().__init__(detail)
        self.detail = detail
        self.status = status
        self.code = code


@dataclass(slots=True)
class _Challenge:
    email: str
    code_hash: str
    expires_at: datetime
    attempts: int = 0
    consumed: bool = False


@dataclass(frozen=True, slots=True)
class IssuedChallenge:
    challenge_id: str
    code: str
    expires_in_seconds: int
    email_dispatched: bool


_challenges: dict[str, _Challenge] = {}
_password_failures: dict[str, int] = {}
_registered_principals: set[UUID] = set()
_principal_workspaces: dict[UUID, UUID] = {}
_accounts_hydrated = False


def reset_email_otp_challenges() -> None:
    global _accounts_hydrated
    for workspace_id in list(_principal_workspaces.values()):
        fixtures.forget_private_workspace(workspace_id)
    _challenges.clear()
    _password_failures.clear()
    _registered_principals.clear()
    _principal_workspaces.clear()
    _accounts_hydrated = False
    for email in [item for item in _ACCOUNTS if item != DEV_LOGIN_EMAIL]:
        del _ACCOUNTS[email]


def normalize_email(value: str) -> str:
    email = value.strip().lower()
    if not email or len(email) > 254 or _EMAIL_RE.fullmatch(email) is None:
        raise EmailOtpError("Enter a valid email address.", status=422)
    return email


def _hash_code(challenge_id: str, code: str) -> str:
    return hmac.new(challenge_id.encode(), code.encode(), hashlib.sha256).hexdigest()


def deliver_otp_email(recipient: str, code: str, *, host: str, port: int) -> None:
    message = EmailMessage()
    message["From"] = "EdgeMint <noreply@edgemint.local>"
    message["To"] = recipient
    message["Subject"] = "Your EdgeMint sign-in code"
    message.set_content(
        f"Your EdgeMint sign-in code is {code}.\nIt expires in 5 minutes.\n"
    )
    with smtplib.SMTP(host, port, timeout=3) as smtp:
        smtp.send_message(message)


def request_email_otp(
    email: str,
    *,
    now: datetime | None = None,
    send: Callable[[str, str], bool] | None = None,
    audience: str | None = None,
) -> IssuedChallenge:
    normalized = normalize_email(email)
    if normalized not in _ACCOUNTS:
        raise EmailOtpError("This email is not registered.")
    _require_audience(_ACCOUNTS[normalized], audience)
    current = now or datetime.now(tz=UTC)
    stale = [challenge_id for challenge_id, row in _challenges.items() if row.email == normalized]
    for challenge_id in stale:
        del _challenges[challenge_id]
    code = f"{secrets.randbelow(1_000_000):06d}"
    challenge_id = public_id("otp")
    _challenges[challenge_id] = _Challenge(
        email=normalized,
        code_hash=_hash_code(challenge_id, code),
        expires_at=current + OTP_TTL,
    )
    dispatched = bool(send(normalized, code)) if send is not None else False
    return IssuedChallenge(
        challenge_id=challenge_id,
        code=code,
        expires_in_seconds=int(OTP_TTL.total_seconds()),
        email_dispatched=dispatched,
    )


def _identity_for(email: str) -> LoginIdentity:
    account = _ACCOUNTS[email]
    return LoginIdentity(account.principal_id, account.workspace_id, account.role, account.audience)


def verify_email_otp(
    challenge_id: str,
    email: str,
    code: str,
    *,
    now: datetime | None = None,
    audience: str | None = None,
) -> LoginIdentity:
    normalized = normalize_email(email)
    submitted = code.strip()
    invalid = EmailOtpError("The code is invalid or expired.")
    if _CODE_RE.fullmatch(submitted) is None:
        raise invalid
    row = _challenges.get(challenge_id)
    current = now or datetime.now(tz=UTC)
    if row is None or row.consumed or row.email != normalized or current >= row.expires_at:
        if row is not None and current >= row.expires_at:
            row.consumed = True
        raise invalid
    if row.attempts >= MAX_ATTEMPTS:
        row.consumed = True
        raise invalid
    row.attempts += 1
    if not hmac.compare_digest(_hash_code(challenge_id, submitted), row.code_hash):
        if row.attempts >= MAX_ATTEMPTS:
            row.consumed = True
        raise invalid
    row.consumed = True
    _require_audience(_ACCOUNTS[normalized], audience)
    return _identity_for(normalized)


def is_registered_principal(principal_id: UUID) -> bool:
    """True for portal accounts created by sign-up. App accounts are never portal principals."""
    return principal_id in _registered_principals


def audience_for_principal(principal_id: UUID) -> str | None:
    if fixtures.is_dev_principal(principal_id):
        return PORTAL_AUDIENCE
    for account in _ACCOUNTS.values():
        if account.principal_id == principal_id:
            return account.audience
    return None


def principal_can_access_workspace(principal_id: UUID, workspace_id: UUID) -> bool:
    if fixtures.is_dev_principal(principal_id):
        return workspace_id in fixtures.DEV_WORKSPACE_IDS
    return _principal_workspaces.get(principal_id) == workspace_id


def workspaces_for_principal(principal_id: UUID) -> list[dict]:
    if fixtures.is_dev_principal(principal_id):
        return fixtures.dev_workspaces()
    workspace_id = _principal_workspaces.get(principal_id)
    if workspace_id is None:
        return []
    return [
        {
            "id": str(workspace_id),
            "name": "My workspace",
            "environment": "production",
            "status": "active",
            "version": 1,
        }
    ]


def email_for_principal(principal_id: UUID) -> str | None:
    for email, account in _ACCOUNTS.items():
        if account.principal_id == principal_id:
            return email
    return None


def profile_for_principal(principal_id: UUID) -> dict[str, str] | None:
    for email, account in _ACCOUNTS.items():
        if account.principal_id != principal_id or email == DEV_LOGIN_EMAIL:
            continue
        display_name = email.split("@", 1)[0][:200] or "Portal User"
        return {
            "id": str(principal_id),
            "displayName": display_name,
            "email": email,
            "subject": email,
        }
    return None


def _bind_private_workspace(principal_id: UUID, workspace_id: UUID) -> None:
    previous = _principal_workspaces.get(principal_id)
    if previous is not None and previous != workspace_id:
        fixtures.forget_private_workspace(previous)
    _principal_workspaces[principal_id] = workspace_id
    fixtures.register_private_workspace(workspace_id)


def register_local_account(email: str, password: str, *, audience: str = PORTAL_AUDIENCE) -> LoginIdentity:
    """Create a portal account (own workspace, admin membership) or an app account.

    An app account gets a session-only workspace row (``browser_sessions.workspace_id`` is a
    required foreign key) but no membership, no wallet and no FIBON.
    """
    if audience not in AUDIENCES:
        raise ValueError("UNKNOWN_AUDIENCE")
    normalized = normalize_email(email)
    existing = _ACCOUNTS.get(normalized)
    if existing is not None:
        if existing.audience != audience:
            raise _other_app_error()
        raise EmailOtpError("This email is already registered.", status=409)
    if not MIN_PASSWORD_LENGTH <= len(password) <= 128:
        raise EmailOtpError("Use a password of at least 8 characters.", status=422)
    principal_id = uuid4()
    workspace_id = uuid4()
    _ACCOUNTS[normalized] = LocalAccount(
        principal_id,
        workspace_id,
        "customer",
        _password_hash(password),
        audience,
    )
    if audience == PORTAL_AUDIENCE:
        _registered_principals.add(principal_id)
        _bind_private_workspace(principal_id, workspace_id)
    _password_failures.pop(normalized, None)
    return _identity_for(normalized)


def forget_local_account(email: str) -> None:
    normalized = email.strip().lower()
    if normalized == DEV_LOGIN_EMAIL:
        return
    account = _ACCOUNTS.pop(normalized, None)
    if account is not None:
        _registered_principals.discard(account.principal_id)
        workspace_id = _principal_workspaces.pop(account.principal_id, None)
        if workspace_id is not None:
            fixtures.forget_private_workspace(workspace_id)


async def hydrate_local_accounts() -> None:
    global _accounts_hydrated
    if _accounts_hydrated:
        return
    try:
        from sqlalchemy import text

        from edgemint.building_blocks.database import transaction

        async with transaction() as connection:
            rows = await connection.execute(
                text(
                    """
                    SELECT email, principal_id, workspace_id, password_hash, audience
                    FROM public.dev_local_accounts
                    """
                )
            )
            for row in rows.mappings():
                email = str(row["email"])
                if email in _ACCOUNTS:
                    continue
                principal_id = row["principal_id"]
                if not isinstance(principal_id, UUID):
                    principal_id = UUID(str(principal_id))
                workspace_id = row["workspace_id"]
                if not isinstance(workspace_id, UUID):
                    workspace_id = UUID(str(workspace_id))
                audience = str(row["audience"])
                _ACCOUNTS[email] = LocalAccount(
                    principal_id,
                    workspace_id,
                    "customer",
                    bytes(row["password_hash"]),
                    audience,
                )
                if audience != PORTAL_AUDIENCE:
                    continue
                _registered_principals.add(principal_id)
                if workspace_id not in fixtures.DEV_WORKSPACE_IDS:
                    _bind_private_workspace(principal_id, workspace_id)
                else:
                    # Legacy shared demo workspace — keep membership so sessions still work,
                    # but do not expose seeded demo tasks as "owned" private content.
                    _principal_workspaces[principal_id] = workspace_id
    except Exception:
        return
    _accounts_hydrated = True


async def persist_local_account(identity: LoginIdentity, email: str) -> None:
    from sqlalchemy import text

    from edgemint.building_blocks.database import transaction

    account = _ACCOUNTS[email]
    display_name = email.split("@", 1)[0][:200] or "Portal User"
    organization_id = uuid4()
    async with transaction(workspace_id=identity.workspace_id) as connection:
        await connection.execute(
            text(
                """
                INSERT INTO public.organizations (id, public_id, name, status)
                VALUES (:id, :public_id, :name, 'active')
                """
            ),
            {
                "id": organization_id,
                "public_id": public_id("org"),
                "name": f"{display_name} org",
            },
        )
        await connection.execute(
            text(
                """
                INSERT INTO public.workspaces (
                  id, organization_id, public_id, name, status, data_region
                )
                VALUES (
                  :id, :organization_id, :public_id, :name, 'active', 'eu-west-1'
                )
                """
            ),
            {
                "id": identity.workspace_id,
                "organization_id": organization_id,
                "public_id": public_id("ws"),
                "name": "My workspace" if account.audience == PORTAL_AUDIENCE else "App account",
            },
        )
        await connection.execute(
            text(
                """
                INSERT INTO public.principals (id, subject, principal_type, display_name)
                VALUES (:id, :subject, 'user', :display_name)
                """
            ),
            {
                "id": identity.principal_id,
                "subject": email,
                "display_name": display_name,
            },
        )
        if account.audience == PORTAL_AUDIENCE:
            await connection.execute(
                text(
                    """
                    INSERT INTO public.workspace_members (id, workspace_id, principal_id, role_code)
                    VALUES (:id, :workspace_id, :principal_id, 'workspace_admin')
                    """
                ),
                {
                    "id": uuid4(),
                    "workspace_id": identity.workspace_id,
                    "principal_id": identity.principal_id,
                },
            )
        await connection.execute(
            text(
                """
                INSERT INTO public.dev_local_accounts (
                  email, principal_id, workspace_id, password_hash, audience
                )
                VALUES (:email, :principal_id, :workspace_id, :password_hash, :audience)
                """
            ),
            {
                "email": email,
                "principal_id": identity.principal_id,
                "workspace_id": identity.workspace_id,
                "password_hash": account.password_hash,
                "audience": account.audience,
            },
        )


def verify_email_password(email: str, password: str, *, audience: str | None = None) -> LoginIdentity:
    normalized = normalize_email(email)
    invalid = EmailOtpError("The email or password is incorrect.")
    failures = _password_failures.get(normalized, 0)
    candidate = _password_hash(password)
    account = _ACCOUNTS.get(normalized)
    matches = account is not None and hmac.compare_digest(candidate, account.password_hash)
    if account is None or failures >= PASSWORD_MAX_ATTEMPTS or not matches:
        if account is not None:
            _password_failures[normalized] = failures + 1
        raise invalid
    _password_failures[normalized] = 0
    # Checked only after the password matched, so a wrong guess learns nothing about the account.
    _require_audience(account, audience)
    return _identity_for(normalized)
