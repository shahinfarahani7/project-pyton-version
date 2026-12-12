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
import ssl
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from email.utils import formatdate, make_msgid, parseaddr
from html import escape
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
OTP_TTL = timedelta(minutes=2)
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


LOGIN_PURPOSE = "login"
SIGNUP_PURPOSE = "signup"
RESET_PURPOSE = "reset"


@dataclass(slots=True)
class _Challenge:
    email: str
    code_hash: str
    expires_at: datetime
    attempts: int = 0
    consumed: bool = False
    purpose: str = LOGIN_PURPOSE
    audience: str | None = None


@dataclass(frozen=True, slots=True)
class IssuedChallenge:
    challenge_id: str
    code: str
    expires_in_seconds: int
    email_dispatched: bool


SIGNUP_GRANT_TTL = timedelta(minutes=15)


@dataclass(frozen=True, slots=True)
class _SignupGrant:
    email: str
    audience: str
    expires_at: datetime
    purpose: str = SIGNUP_PURPOSE


@dataclass(frozen=True, slots=True)
class IssuedSignupGrant:
    token: str
    expires_in_seconds: int


def _hash_grant(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


_challenges: dict[str, _Challenge] = {}
_signup_grants: dict[str, _SignupGrant] = {}
_password_failures: dict[str, int] = {}
_registered_principals: set[UUID] = set()
_principal_workspaces: dict[UUID, UUID] = {}
_accounts_hydrated = False


def reset_email_otp_challenges() -> None:
    global _accounts_hydrated
    for workspace_id in list(_principal_workspaces.values()):
        fixtures.forget_private_workspace(workspace_id)
    _challenges.clear()
    _signup_grants.clear()
    _password_failures.clear()
    _registered_principals.clear()
    _principal_workspaces.clear()
    _accounts_hydrated = False
    for email in [item for item in _ACCOUNTS if item != DEV_LOGIN_EMAIL]:
        del _ACCOUNTS[email]
    _ACCOUNTS[DEV_LOGIN_EMAIL] = LocalAccount(
        DEV_PRINCIPAL_ID,
        DEV_WORKSPACE_PRIMARY,
        "customer",
        _password_hash(DEV_LOGIN_PASSWORD),
        PORTAL_AUDIENCE,
    )


def is_email_address(value: str) -> bool:
    return bool(value) and len(value) <= 254 and _EMAIL_RE.fullmatch(value) is not None


def normalize_email(value: str) -> str:
    email = value.strip().lower()
    if not is_email_address(email):
        raise EmailOtpError("Enter a valid email address.", status=422)
    return email


def _hash_code(challenge_id: str, code: str) -> str:
    return hmac.new(challenge_id.encode(), code.encode(), hashlib.sha256).hexdigest()


OTP_PRODUCT_NAME = "FibonAi"
DEFAULT_OTP_SENDER = "EdgeMint <noreply@edgemint.local>"
SMTP_SECURITY_MODES = ("none", "starttls", "ssl")
_DEFAULT_SMTP_PORTS = {"none": 1025, "starttls": 587, "ssl": 465}


@dataclass(frozen=True, slots=True)
class SmtpConfig:
    host: str
    port: int
    security: str = "none"
    username: str = ""
    password: str = ""
    sender: str = DEFAULT_OTP_SENDER
    timeout_seconds: float = 10.0


def smtp_config_from_env(environ: Mapping[str, str], *, environment: str) -> SmtpConfig | None:
    """Read ``EDGEMINT_OTP_SMTP_*``. ``None`` means no mail server is configured.

    Raises ``ValueError`` for a configuration that cannot be used safely.
    """
    host = environ.get("EDGEMINT_OTP_SMTP_HOST", "").strip()
    if not host and environment == "development":
        host = "mailpit"
    if not host:
        return None
    security = environ.get("EDGEMINT_OTP_SMTP_SECURITY", "").strip().lower() or "none"
    if security not in SMTP_SECURITY_MODES:
        raise ValueError("EDGEMINT_OTP_SMTP_SECURITY must be one of: none, starttls, ssl")
    port_text = environ.get("EDGEMINT_OTP_SMTP_PORT", "").strip()
    try:
        port = int(port_text) if port_text else _DEFAULT_SMTP_PORTS[security]
    except ValueError:
        raise ValueError("EDGEMINT_OTP_SMTP_PORT must be a number") from None
    if not 1 <= port <= 65535:
        raise ValueError("EDGEMINT_OTP_SMTP_PORT must be between 1 and 65535")
    username = environ.get("EDGEMINT_OTP_SMTP_USERNAME", "").strip()
    password = environ.get("EDGEMINT_OTP_SMTP_PASSWORD", "")
    if password and not username:
        raise ValueError("EDGEMINT_OTP_SMTP_PASSWORD requires EDGEMINT_OTP_SMTP_USERNAME")
    if username and security == "none":
        raise ValueError("SMTP login requires EDGEMINT_OTP_SMTP_SECURITY=starttls or ssl")
    sender = environ.get("EDGEMINT_OTP_SMTP_FROM", "").strip() or DEFAULT_OTP_SENDER
    if not is_email_address(parseaddr(sender)[1]):
        raise ValueError("EDGEMINT_OTP_SMTP_FROM must contain an email address")
    return SmtpConfig(
        host=host,
        port=port,
        security=security,
        username=username,
        password=password,
        sender=sender,
    )


def _otp_email_copy(code: str, *, purpose: str) -> tuple[str, str, str, str]:
    """Subject, plain body, short kicker, and the sentence shown above the code."""
    expires = f"{int(OTP_TTL.total_seconds() // 60)} minutes"
    product = OTP_PRODUCT_NAME
    if purpose == SIGNUP_PURPOSE:
        lead = f"Your {product} email confirmation code is {code}."
        dismissal = "If you did not create an account, ignore this email."
        subject = f"Confirm your {product} email"
        kicker = "Create account"
    elif purpose == RESET_PURPOSE:
        lead = f"Your {product} password reset code is {code}."
        dismissal = "If you did not ask to reset your password, ignore this email."
        subject = f"Reset your {product} password"
        kicker = "Reset password"
    else:
        lead = f"Your {product} sign-in code is {code}."
        dismissal = "If you did not try to sign in, ignore this email."
        subject = f"Your {product} sign-in code"
        kicker = "Sign in"
    plain = f"{lead}\nIt expires in {expires}.\n{dismissal}\n"
    return subject, plain, kicker, lead


def _otp_code_table(code: str) -> str:
    """Dark digit cells for a numeric code; one cell when the code is not all digits."""
    glyphs = tuple(code) if code.isdigit() else (code,)
    cells: list[str] = []
    for index, glyph in enumerate(glyphs):
        if index:
            cells.append('<td style="width:8px;font-size:0;line-height:0;">&nbsp;</td>')
        cells.append(
            '<td align="center" valign="middle" '
            'style="width:46px;height:54px;background-color:#0b0c0f;color:#f1e6cf;'
            "font-family:Consolas,'Courier New',Courier,monospace;font-size:24px;"
            'font-weight:700;text-align:center;">'
            f"{escape(glyph)}</td>"
        )
    return (
        '<table role="presentation" cellpadding="0" cellspacing="0" style="border-collapse:separate;">'
        f"<tr>{''.join(cells)}</tr></table>"
    )


def _otp_html(code: str, *, purpose: str, subject: str, kicker: str, lead: str) -> str:
    """Transactional HTML that uses the FibonAi portal palette. No remote images."""
    expires = f"{int(OTP_TTL.total_seconds() // 60)} minutes"
    product = OTP_PRODUCT_NAME
    if purpose == SIGNUP_PURPOSE:
        dismissal = "If you did not create an account, ignore this email."
        preheader = f"Your {product} confirmation code expires in {expires}."
        reason = "someone started creating an account with this address"
    elif purpose == RESET_PURPOSE:
        dismissal = "If you did not ask to reset your password, ignore this email."
        preheader = f"Your {product} password reset code expires in {expires}."
        reason = "someone asked to reset the password for this address"
    else:
        dismissal = "If you did not try to sign in, ignore this email."
        preheader = f"Your {product} sign-in code expires in {expires}."
        reason = "someone tried to sign in with this address"
    serif = "font-family:Georgia,'Times New Roman',serif;"
    card = (
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
        'style="max-width:560px;background-color:#ffffff;border:1px solid #e4dfd4;">'
    )
    wordmark = (
        f'<div style="{serif}font-size:22px;line-height:1.2;letter-spacing:0.04em;'
        f'color:#cdae6f;font-weight:700;">{product}</div>'
    )
    tagline = (
        f'<div style="{serif}font-size:13px;line-height:1.45;color:#f1e6cf;padding-top:8px;">'
        "Your ideas. A connected world of intelligence.</div>"
    )
    kicker_html = (
        f'<p style="margin:0 0 8px;{serif}font-size:12px;line-height:1.4;letter-spacing:0.14em;'
        f'text-transform:uppercase;color:#c0a064;">{escape(kicker)}</p>'
    )
    headline = (
        f'<h1 style="margin:0 0 16px;{serif}font-size:24px;line-height:1.25;font-weight:600;'
        f'color:#0b0c0f;">{escape(subject)}</h1>'
    )
    intro = (
        f'<p style="margin:0 0 24px;{serif}font-size:16px;line-height:1.55;color:#262f38;">'
        f"{escape(lead)} It expires in {escape(expires)}.</p>"
    )
    note = (
        f'<p style="margin:24px 0 0;{serif}font-size:14px;line-height:1.55;color:#5c6370;">'
        f"{escape(dismissal)} Nobody at {product} will ask you for this code.</p>"
    )
    footer = (
        f'<tr><td style="padding:16px 32px 28px;border-top:1px solid #ece8df;{serif}'
        'font-size:12px;line-height:1.5;color:#7a7c86;">'
        f"{product} sent this message because {escape(reason)}. "
        f"The code works once and expires in {escape(expires)}.</td></tr>"
    )
    return (
        "<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{escape(subject)}</title></head>"
        '<body style="margin:0;padding:0;background-color:#ece8df;">'
        '<div style="display:none;max-height:0;overflow:hidden;mso-hide:all;">'
        f"{escape(preheader)}</div>"
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
        'style="background-color:#ece8df;"><tr><td align="center" style="padding:32px 16px;">'
        f"{card}<tr><td style=\"background-color:#0b0c0f;padding:28px 32px;\">"
        f"{wordmark}{tagline}</td></tr>"
        f'<tr><td style="padding:32px;{serif}color:#0b0c0f;">'
        f"{kicker_html}{headline}{intro}{_otp_code_table(code)}{note}</td></tr>"
        f"{footer}</table></td></tr></table></body></html>"
    )


def build_otp_message(
    recipient: str, code: str, *, sender: str, purpose: str = LOGIN_PURPOSE
) -> EmailMessage:
    subject, plain, kicker, lead = _otp_email_copy(code, purpose=purpose)
    message = EmailMessage()
    message["From"] = sender
    message["To"] = recipient
    message["Date"] = formatdate(localtime=False, usegmt=True)
    message["Message-ID"] = make_msgid(domain=parseaddr(sender)[1].rsplit("@", 1)[-1])
    message["Auto-Submitted"] = "auto-generated"
    message["Subject"] = subject
    message.set_content(plain)
    html = _otp_html(code, purpose=purpose, subject=subject, kicker=kicker, lead=lead)
    message.add_alternative(html, subtype="html")
    return message


def send_smtp_message(message: EmailMessage, *, config: SmtpConfig) -> None:
    """Send one message with the same connection rules as sign-in codes."""
    smtp: smtplib.SMTP
    if config.security == "ssl":
        smtp = smtplib.SMTP_SSL(
            config.host,
            config.port,
            timeout=config.timeout_seconds,
            context=ssl.create_default_context(),
        )
    else:
        smtp = smtplib.SMTP(config.host, config.port, timeout=config.timeout_seconds)
    with smtp:
        if config.security == "starttls":
            smtp.starttls(context=ssl.create_default_context())
        if config.username:
            smtp.login(config.username, config.password)
        smtp.send_message(message)


def deliver_otp_email(
    recipient: str, code: str, *, config: SmtpConfig, purpose: str = LOGIN_PURPOSE
) -> None:
    message = build_otp_message(recipient, code, sender=config.sender, purpose=purpose)
    send_smtp_message(message, config=config)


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
    return _issue_challenge(_Challenge(email=normalized, code_hash="", expires_at=_expiry(now)), send)


def _expiry(now: datetime | None) -> datetime:
    return (now or datetime.now(tz=UTC)) + OTP_TTL


def _issue_challenge(row: _Challenge, send: Callable[[str, str], bool] | None) -> IssuedChallenge:
    stale = [
        challenge_id
        for challenge_id, existing in _challenges.items()
        if existing.email == row.email and existing.purpose == row.purpose
    ]
    for challenge_id in stale:
        del _challenges[challenge_id]
    code = f"{secrets.randbelow(1_000_000):06d}"
    challenge_id = public_id("otp")
    row.code_hash = _hash_code(challenge_id, code)
    _challenges[challenge_id] = row
    dispatched = bool(send(row.email, code)) if send is not None else False
    return IssuedChallenge(
        challenge_id=challenge_id,
        code=code,
        expires_in_seconds=int(OTP_TTL.total_seconds()),
        email_dispatched=dispatched,
    )


def _identity_for(email: str) -> LoginIdentity:
    account = _ACCOUNTS[email]
    return LoginIdentity(account.principal_id, account.workspace_id, account.role, account.audience)


def _consume_challenge(
    challenge_id: str,
    normalized: str,
    code: str,
    *,
    purpose: str,
    now: datetime | None,
) -> _Challenge:
    submitted = code.strip()
    invalid = EmailOtpError("The code is invalid or expired.")
    if _CODE_RE.fullmatch(submitted) is None:
        raise invalid
    row = _challenges.get(challenge_id)
    current = now or datetime.now(tz=UTC)
    if (
        row is None
        or row.consumed
        or row.email != normalized
        or row.purpose != purpose
        or current >= row.expires_at
    ):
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
    return row


def verify_email_otp(
    challenge_id: str,
    email: str,
    code: str,
    *,
    now: datetime | None = None,
    audience: str | None = None,
) -> LoginIdentity:
    normalized = normalize_email(email)
    _consume_challenge(challenge_id, normalized, code, purpose=LOGIN_PURPOSE, now=now)
    _require_audience(_ACCOUNTS[normalized], audience)
    return _identity_for(normalized)


def _require_email_available(normalized: str, audience: str) -> None:
    if audience not in AUDIENCES:
        raise ValueError("UNKNOWN_AUDIENCE")
    existing = _ACCOUNTS.get(normalized)
    if existing is not None:
        if existing.audience != audience:
            raise _other_app_error()
        raise EmailOtpError("This email is already registered.", status=409)


def _require_valid_password(password: str) -> None:
    if not MIN_PASSWORD_LENGTH <= len(password) <= 128:
        raise EmailOtpError("Use a password of at least 8 characters.", status=422)


def _check_new_account(normalized: str, password: str, audience: str) -> None:
    _require_email_available(normalized, audience)
    _require_valid_password(password)


def request_signup_otp(
    email: str,
    *,
    audience: str = PORTAL_AUDIENCE,
    now: datetime | None = None,
    send: Callable[[str, str], bool] | None = None,
) -> IssuedChallenge:
    """Step one of sign-up: email a code. No account exists yet."""
    normalized = normalize_email(email)
    _require_email_available(normalized, audience)
    row = _Challenge(
        email=normalized,
        code_hash="",
        expires_at=_expiry(now),
        purpose=SIGNUP_PURPOSE,
        audience=audience,
    )
    return _issue_challenge(row, send)


def verify_signup_otp(
    challenge_id: str,
    email: str,
    code: str,
    *,
    audience: str = PORTAL_AUDIENCE,
    now: datetime | None = None,
) -> IssuedSignupGrant:
    """Step two: the emailed code proves the address and earns a one-time grant to set a password."""
    normalized = normalize_email(email)
    row = _challenges.get(challenge_id)
    if row is not None and row.purpose == SIGNUP_PURPOSE and row.audience != audience:
        raise EmailOtpError("The code is invalid or expired.")
    _consume_challenge(challenge_id, normalized, code, purpose=SIGNUP_PURPOSE, now=now)
    _require_email_available(normalized, audience)
    current = now or datetime.now(tz=UTC)
    for token_hash in [key for key, grant in _signup_grants.items() if grant.email == normalized]:
        del _signup_grants[token_hash]
    token = secrets.token_urlsafe(32)
    _signup_grants[_hash_grant(token)] = _SignupGrant(
        email=normalized,
        audience=audience,
        expires_at=current + SIGNUP_GRANT_TTL,
    )
    return IssuedSignupGrant(token=token, expires_in_seconds=int(SIGNUP_GRANT_TTL.total_seconds()))


def complete_signup(
    email: str,
    signup_token: str,
    password: str,
    *,
    audience: str = PORTAL_AUDIENCE,
    now: datetime | None = None,
) -> LoginIdentity:
    """Step three: the verified email sets its password and the account is created."""
    normalized = normalize_email(email)
    key = _hash_grant(signup_token)
    grant = _signup_grants.get(key)
    current = now or datetime.now(tz=UTC)
    if (
        grant is None
        or grant.email != normalized
        or grant.audience != audience
        or grant.purpose != SIGNUP_PURPOSE
    ):
        raise EmailOtpError("Email confirmation expired. Request a new code.")
    if current >= grant.expires_at:
        del _signup_grants[key]
        raise EmailOtpError("Email confirmation expired. Request a new code.")
    _require_valid_password(password)
    del _signup_grants[key]
    _require_email_available(normalized, audience)
    return _create_account(normalized, _password_hash(password), audience)


def request_password_reset_otp(
    email: str,
    *,
    audience: str = PORTAL_AUDIENCE,
    now: datetime | None = None,
    send: Callable[[str, str], bool] | None = None,
) -> IssuedChallenge:
    """Email a code that can set a new password. No account is changed until the code is confirmed."""
    normalized = normalize_email(email)
    account = _ACCOUNTS.get(normalized)
    if account is None:
        raise EmailOtpError("This email is not registered.")
    _require_audience(account, audience)
    row = _Challenge(
        email=normalized,
        code_hash="",
        expires_at=_expiry(now),
        purpose=RESET_PURPOSE,
        audience=audience,
    )
    return _issue_challenge(row, send)


def verify_password_reset_otp(
    challenge_id: str,
    email: str,
    code: str,
    *,
    audience: str = PORTAL_AUDIENCE,
    now: datetime | None = None,
) -> IssuedSignupGrant:
    """The emailed code earns a one-time grant to replace the password."""
    normalized = normalize_email(email)
    row = _challenges.get(challenge_id)
    if row is not None and row.purpose == RESET_PURPOSE and row.audience != audience:
        raise EmailOtpError("The code is invalid or expired.")
    _consume_challenge(challenge_id, normalized, code, purpose=RESET_PURPOSE, now=now)
    account = _ACCOUNTS.get(normalized)
    if account is None:
        raise EmailOtpError("This email is not registered.")
    _require_audience(account, audience)
    current = now or datetime.now(tz=UTC)
    for token_hash in [key for key, grant in _signup_grants.items() if grant.email == normalized]:
        del _signup_grants[token_hash]
    token = secrets.token_urlsafe(32)
    _signup_grants[_hash_grant(token)] = _SignupGrant(
        email=normalized,
        audience=audience,
        expires_at=current + SIGNUP_GRANT_TTL,
        purpose=RESET_PURPOSE,
    )
    return IssuedSignupGrant(token=token, expires_in_seconds=int(SIGNUP_GRANT_TTL.total_seconds()))


def complete_password_reset(
    email: str,
    reset_token: str,
    password: str,
    *,
    audience: str = PORTAL_AUDIENCE,
    now: datetime | None = None,
) -> LoginIdentity:
    """Replace the password for an account that proved it owns the email."""
    normalized = normalize_email(email)
    key = _hash_grant(reset_token)
    grant = _signup_grants.get(key)
    current = now or datetime.now(tz=UTC)
    if (
        grant is None
        or grant.email != normalized
        or grant.audience != audience
        or grant.purpose != RESET_PURPOSE
    ):
        raise EmailOtpError("Email confirmation expired. Request a new code.")
    if current >= grant.expires_at:
        del _signup_grants[key]
        raise EmailOtpError("Email confirmation expired. Request a new code.")
    account = _ACCOUNTS.get(normalized)
    if account is None:
        del _signup_grants[key]
        raise EmailOtpError("This email is not registered.")
    _require_audience(account, audience)
    _require_valid_password(password)
    del _signup_grants[key]
    return _store_password(normalized, _password_hash(password))


def password_hash_of(email: str) -> bytes | None:
    account = _ACCOUNTS.get(normalize_email(email))
    if account is None:
        return None
    return account.password_hash


def revert_local_password(email: str, password_hash: bytes) -> None:
    """Put back the previous hash when the database write after a reset fails."""
    normalized = normalize_email(email)
    account = _ACCOUNTS[normalized]
    _ACCOUNTS[normalized] = LocalAccount(
        account.principal_id,
        account.workspace_id,
        account.role,
        password_hash,
        account.audience,
    )


def _store_password(normalized: str, password_hash: bytes) -> LoginIdentity:
    account = _ACCOUNTS[normalized]
    _ACCOUNTS[normalized] = LocalAccount(
        account.principal_id,
        account.workspace_id,
        account.role,
        password_hash,
        account.audience,
    )
    _password_failures.pop(normalized, None)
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


def role_for_principal(principal_id: UUID) -> str:
    for account in _ACCOUNTS.values():
        if account.principal_id == principal_id:
            return account.role
    return "customer"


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
    normalized = normalize_email(email)
    _check_new_account(normalized, password, audience)
    return _create_account(normalized, _password_hash(password), audience)


def _create_account(normalized: str, password_hash: bytes, audience: str) -> LoginIdentity:
    principal_id = uuid4()
    workspace_id = uuid4()
    _ACCOUNTS[normalized] = LocalAccount(
        principal_id,
        workspace_id,
        "customer",
        password_hash,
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


async def persist_local_password(email: str) -> None:
    """Write the in-memory hash. A missing row is fine for the seeded development account."""
    from sqlalchemy import text

    from edgemint.building_blocks.database import transaction

    account = _ACCOUNTS[email]
    async with transaction() as connection:
        await connection.execute(
            text(
                """
                UPDATE public.dev_local_accounts
                SET password_hash = :password_hash
                WHERE email = :email
                """
            ),
            {"email": email, "password_hash": account.password_hash},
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
