"""App and portal accounts are separate: each email belongs to exactly one client."""

from __future__ import annotations

APP_AUDIENCE = "app"
PORTAL_AUDIENCE = "portal"
AUDIENCES = frozenset({APP_AUDIENCE, PORTAL_AUDIENCE})

CLIENT_HEADER = "X-Edgemint-Client"
WORKER_CLIENT = "worker"

EMAIL_REGISTERED_FOR_OTHER_APP = "EMAIL_REGISTERED_FOR_OTHER_APP"
ACCOUNT_AUDIENCE_MISMATCH = "ACCOUNT_AUDIENCE_MISMATCH"


def audience_from_client_header(value: str | None) -> str:
    """The worker app sends ``X-Edgemint-Client: worker``; every other caller is the portal."""
    return APP_AUDIENCE if (value or "").strip().lower() == WORKER_CLIENT else PORTAL_AUDIENCE


def effective_session_audience(session_audience: str | None, account_audience: str | None) -> str | None:
    """The account's audience is authoritative; sessions issued before audiences existed carry NULL."""
    if account_audience in AUDIENCES:
        return account_audience
    if session_audience in AUDIENCES:
        return session_audience
    return None
