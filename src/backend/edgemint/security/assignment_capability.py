"""Assignment-scoped capability tokens for worker result uploads.

worker-registry mints a token when an authenticated device claims an assignment
and embeds it in ``outputUploadUrl``. api-gateway verifies it on upload. The
token binds assignment, task and the server-resolved device, so identity and
reward attribution never come from client-reported fields.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from edgemint.building_blocks.settings import get_settings

QUERY_PARAMETER = "assignmentToken"
_DERIVATION_LABEL = b"edgemint-assignment-capability-v1"
_VERSION = 1


class CapabilityError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class AssignmentCapability:
    assignment_id: str
    task_id: str
    device_public_id: str
    expires_at: datetime
    nonce: str


def _secret() -> bytes | None:
    settings = get_settings()
    if settings.assignment_capability_secret:
        return settings.assignment_capability_secret.encode("utf-8")
    shared = settings.jwt_signing_secret
    if shared:
        return hmac.new(shared.encode("utf-8"), _DERIVATION_LABEL, hashlib.sha256).digest()
    return None


def capability_available() -> bool:
    return _secret() is not None


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def mint(
    *,
    assignment_id: str,
    task_id: str,
    device_public_id: str,
    ttl: timedelta,
    now: datetime | None = None,
) -> str:
    secret = _secret()
    if secret is None:
        raise CapabilityError("ASSIGNMENT_CAPABILITY_SECRET_MISSING")
    if not assignment_id or not task_id or not device_public_id:
        raise CapabilityError("ASSIGNMENT_CAPABILITY_BINDING_INCOMPLETE")
    issued = now or datetime.now(tz=UTC)
    body = {
        "v": _VERSION,
        "a": assignment_id,
        "t": task_id,
        "d": device_public_id,
        "e": int((issued + ttl).timestamp()),
        "n": secrets.token_urlsafe(12),
    }
    payload = _b64(json.dumps(body, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    signature = _b64(hmac.new(secret, payload.encode("ascii"), hashlib.sha256).digest())
    return f"{payload}.{signature}"


def verify(token: str, *, assignment_id: str, now: datetime | None = None) -> AssignmentCapability:
    secret = _secret()
    if secret is None:
        raise CapabilityError("ASSIGNMENT_CAPABILITY_SECRET_MISSING")
    if not isinstance(token, str) or token.count(".") != 1 or len(token) > 1024:
        raise CapabilityError("ASSIGNMENT_CAPABILITY_INVALID")
    payload, signature = token.split(".")
    expected = _b64(hmac.new(secret, payload.encode("ascii"), hashlib.sha256).digest())
    if not hmac.compare_digest(expected, signature):
        raise CapabilityError("ASSIGNMENT_CAPABILITY_INVALID")
    try:
        body = json.loads(_unb64(payload))
    except (ValueError, UnicodeDecodeError) as exc:
        raise CapabilityError("ASSIGNMENT_CAPABILITY_INVALID") from exc
    if not isinstance(body, dict) or body.get("v") != _VERSION:
        raise CapabilityError("ASSIGNMENT_CAPABILITY_INVALID")
    if body.get("a") != assignment_id:
        raise CapabilityError("ASSIGNMENT_CAPABILITY_SCOPE_MISMATCH")
    expires = datetime.fromtimestamp(int(body.get("e", 0)), tz=UTC)
    if (now or datetime.now(tz=UTC)) >= expires:
        raise CapabilityError("ASSIGNMENT_CAPABILITY_EXPIRED")
    device = body.get("d")
    task = body.get("t")
    if not isinstance(device, str) or not device or not isinstance(task, str) or not task:
        raise CapabilityError("ASSIGNMENT_CAPABILITY_INVALID")
    return AssignmentCapability(assignment_id, task, device, expires, str(body.get("n", "")))


def with_token(url: str, token: str) -> str:
    parts = urlsplit(url)
    query = [(key, value) for key, value in parse_qsl(parts.query) if key != QUERY_PARAMETER]
    query.append((QUERY_PARAMETER, token))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))
