from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

import pytest
from edgemint.building_blocks.settings import Settings, get_settings
from edgemint.operations.portal_admin import (
    admin_roles,
    list_admin_entries,
    normalize_admin_email,
)
from edgemint.services import operations as operations_module
from edgemint.services.operations import app
from fastapi.testclient import TestClient


def test_normalize_admin_email() -> None:
    assert normalize_admin_email("  Boss@Example.COM ") == "boss@example.com"
    with pytest.raises(ValueError):
        normalize_admin_email("not-an-email")


@pytest.mark.asyncio
async def test_list_admin_entries_merges_env_and_managed() -> None:
    settings = Settings(
        environment="test",
        operations_admin_emails="seed@example.com=operator.readonly,envonly@example.com=operator.standard",
    )
    managed = [
        {
            "email": "seed@example.com",
            "role": "operator.break_glass",
            "created_by": "boss@example.com",
            "updated_at_utc": datetime(2026, 11, 28, tzinfo=UTC),
        },
        {
            "email": "added@example.com",
            "role": "operator.approver",
            "created_by": "boss@example.com",
            "updated_at_utc": datetime(2026, 11, 28, tzinfo=UTC),
        },
    ]

    class _Conn:
        pass

    async def fake_rows(_conn: object) -> list[dict[str, Any]]:
        return managed

    async def no_revocations(_conn: object) -> set[str]:
        return set()

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(
        "edgemint.operations.portal_admin._load_managed_rows",
        fake_rows,
    )
    monkeypatch.setattr(
        "edgemint.operations.portal_admin.load_revoked_admin_emails",
        no_revocations,
    )
    try:
        items = await list_admin_entries(_Conn(), settings)
    finally:
        monkeypatch.undo()

    by_email = {item["email"]: item for item in items}
    assert by_email["seed@example.com"]["source"] == "managed"
    assert by_email["seed@example.com"]["role"] == "operator.break_glass"
    assert by_email["seed@example.com"]["overridesEnvironment"] is True
    assert by_email["added@example.com"]["editable"] is True
    assert by_email["envonly@example.com"]["source"] == "environment"
    assert by_email["envonly@example.com"]["editable"] is True
    assert admin_roles(settings)["seed@example.com"] == "operator.readonly"


@pytest.fixture
def admin_api(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    state: dict[str, Any] = {
        "rows": {},
        "revoked": set(),
    }
    monkeypatch.setenv("EDGEMINT_ENVIRONMENT", "test")
    monkeypatch.setenv(
        "EDGEMINT_OPERATIONS_ADMIN_EMAILS",
        "boss@example.com=operator.approver,other@example.com=operator.readonly",
    )
    get_settings.cache_clear()

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def fake_transaction(**_: Any):
        yield object()

    async def fake_list(_conn: object, settings: Settings) -> list[dict[str, Any]]:
        items = []
        for email, role in admin_roles(settings).items():
            if email in state["revoked"]:
                continue
            managed = state["rows"].get(email)
            if managed:
                items.append({**managed, "overridesEnvironment": True})
            else:
                items.append(
                    {
                        "email": email,
                        "role": role,
                        "source": "environment",
                        "editable": False,
                        "overridesEnvironment": False,
                        "createdBy": None,
                        "updatedAt": None,
                    }
                )
        for email, row in state["rows"].items():
            if email in admin_roles(settings) or email in state["revoked"]:
                continue
            items.append({**row, "overridesEnvironment": False})
        return sorted(items, key=lambda item: item["email"])

    async def fake_upsert(
        _conn: object, *, email: str, role: str, created_by: str
    ) -> dict[str, Any]:
        from edgemint.operations.policy import ROLE_PERMISSIONS
        from edgemint.operations.portal_admin import normalize_admin_email

        if role not in ROLE_PERMISSIONS:
            raise ValueError("UNKNOWN_ROLE")
        normalized = normalize_admin_email(email)
        state["revoked"].discard(normalized)
        row = {
            "email": normalized,
            "role": role,
            "source": "managed",
            "editable": True,
            "createdBy": created_by,
            "updatedAt": "2026-11-28T00:00:00+00:00",
        }
        state["rows"][normalized] = row
        return row

    async def fake_delete(
        _conn: object, *, email: str, actor_id: str, settings: Settings | None = None
    ) -> bool:
        from edgemint.operations.portal_admin import normalize_admin_email

        normalized = normalize_admin_email(email)
        if normalized == actor_id.strip().lower():
            raise ValueError("CANNOT_REMOVE_SELF")
        if normalized in state["revoked"]:
            return False
        cfg = settings or get_settings()
        in_env = normalized in admin_roles(cfg)
        had_row = state["rows"].pop(normalized, None) is not None
        if not had_row and not in_env:
            return False
        if in_env:
            state["revoked"].add(normalized)
        return True

    async def fake_resolve(_conn: object, settings: Settings, email: str | None) -> str | None:
        if not email:
            return None
        if email in state["revoked"]:
            return None
        row = state["rows"].get(email)
        if row is not None:
            return str(row["role"])
        return admin_roles(settings).get(email)

    monkeypatch.setattr(operations_module, "transaction", fake_transaction)
    monkeypatch.setattr(operations_module, "resolve_admin_role", fake_resolve)
    monkeypatch.setattr(operations_module, "list_admin_entries", fake_list)
    monkeypatch.setattr(operations_module, "upsert_admin_email", fake_upsert)
    monkeypatch.setattr(operations_module, "delete_admin_email", fake_delete)
    yield state
    get_settings.cache_clear()


def _login(client: TestClient) -> str:
    response = client.post(
        "/internal/operations/session:dev-login",
        json={"operatorId": "boss@example.com", "role": "operator.approver"},
    )
    assert response.status_code == 201
    return response.headers["X-CSRF-Token"]


def test_admin_email_crud(admin_api: dict[str, Any]) -> None:
    client = TestClient(app)
    csrf = _login(client)

    listed = client.get("/internal/operations/admins")
    assert listed.status_code == 200
    assert any(item["email"] == "boss@example.com" for item in listed.json()["items"])

    created = client.post(
        "/internal/operations/admins",
        headers={"X-CSRF-Token": csrf},
        json={"email": "New.Admin@Example.com", "role": "operator.readonly"},
    )
    assert created.status_code == 201
    assert created.json()["email"] == "new.admin@example.com"
    assert "new.admin@example.com" in admin_api["rows"]

    removed = client.delete(
        f"/internal/operations/admins/{quote('new.admin@example.com')}",
        headers={"X-CSRF-Token": csrf},
    )
    assert removed.status_code == 200
    assert "new.admin@example.com" not in admin_api["rows"]


def test_environment_admin_can_be_revoked_and_granted_again(admin_api: dict[str, Any]) -> None:
    client = TestClient(app)
    csrf = _login(client)

    removed = client.delete(
        "/internal/operations/admins/other@example.com",
        headers={"X-CSRF-Token": csrf},
    )
    assert removed.status_code == 200
    assert "other@example.com" in admin_api["revoked"]
    listed = client.get("/internal/operations/admins")
    assert listed.status_code == 200
    assert all(item["email"] != "other@example.com" for item in listed.json()["items"])

    restored = client.post(
        "/internal/operations/admins",
        headers={"X-CSRF-Token": csrf},
        json={"email": "other@example.com", "role": "operator.readonly"},
    )
    assert restored.status_code == 201
    assert "other@example.com" not in admin_api["revoked"]
    assert "other@example.com" in admin_api["rows"]


def test_cannot_remove_own_admin_email(admin_api: dict[str, Any]) -> None:
    client = TestClient(app)
    csrf = _login(client)
    admin_api["rows"]["boss@example.com"] = {
        "email": "boss@example.com",
        "role": "operator.approver",
        "source": "managed",
        "editable": True,
        "createdBy": "boss@example.com",
        "updatedAt": "2026-11-28T00:00:00+00:00",
    }
    response = client.delete(
        "/internal/operations/admins/boss@example.com",
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 409
    assert response.json()["code"] == "ADMIN_SELF_REMOVE_DENIED"


def test_readonly_cannot_add_admin(admin_api: dict[str, Any]) -> None:
    client = TestClient(app)
    login = client.post(
        "/internal/operations/session:dev-login",
        json={"operatorId": "reader@example.com", "role": "operator.readonly"},
    )
    assert login.status_code == 201
    csrf = login.headers["X-CSRF-Token"]
    response = client.post(
        "/internal/operations/admins",
        headers={"X-CSRF-Token": csrf},
        json={"email": "x@example.com", "role": "operator.approver"},
    )
    assert response.status_code == 403


def _managed_row(email: str, role: str) -> dict[str, Any]:
    return {
        "email": email,
        "role": role,
        "source": "managed",
        "editable": True,
        "createdBy": "root@example.com",
        "updatedAt": "2026-11-28T00:00:00+00:00",
    }


def test_approver_cannot_grant_role_above_own(admin_api: dict[str, Any]) -> None:
    client = TestClient(app)
    csrf = _login(client)
    response = client.post(
        "/internal/operations/admins",
        headers={"X-CSRF-Token": csrf},
        json={"email": "escalate@example.com", "role": "operator.break_glass"},
    )
    assert response.status_code == 403
    assert response.json()["code"] == "AUTH_SCOPE_REQUIRED"
    assert "escalate@example.com" not in admin_api["rows"]


def test_approver_cannot_downgrade_or_remove_higher_admin(admin_api: dict[str, Any]) -> None:
    client = TestClient(app)
    csrf = _login(client)
    admin_api["rows"]["root@example.com"] = _managed_row("root@example.com", "operator.break_glass")

    downgraded = client.post(
        "/internal/operations/admins",
        headers={"X-CSRF-Token": csrf},
        json={"email": "root@example.com", "role": "operator.readonly"},
    )
    assert downgraded.status_code == 403
    removed = client.delete(
        "/internal/operations/admins/root@example.com",
        headers={"X-CSRF-Token": csrf},
    )
    assert removed.status_code == 403
    assert admin_api["rows"]["root@example.com"]["role"] == "operator.break_glass"


def test_admin_changes_are_audited(admin_api: dict[str, Any]) -> None:
    client = TestClient(app)
    csrf = _login(client)
    before = len(operations_module.operations_service.audit_log)
    client.post(
        "/internal/operations/admins",
        headers={"X-CSRF-Token": csrf},
        json={"email": "audited@example.com", "role": "operator.readonly"},
    )
    client.delete(
        "/internal/operations/admins/audited@example.com",
        headers={"X-CSRF-Token": csrf},
    )
    records = operations_module.operations_service.audit_log[before:]
    assert [(r.action, r.resource_id, r.operator_id) for r in records] == [
        ("admin.grant:operator.readonly", "audited@example.com", "boss@example.com"),
        ("admin.revoke", "audited@example.com", "boss@example.com"),
    ]
    log = client.get("/internal/operations/audit-log").json()["items"]
    assert any(item["action"] == "admin.revoke" for item in log)


def test_removed_admin_session_is_revoked(
    admin_api: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from edgemint.operations import auth as auth_module
    from edgemint.operations.auth import cookie_name, issue_operator_session

    current: dict[str, str | None] = {"role": "operator.approver"}

    async def fake_current_role(_email: str) -> str | None:
        return current["role"]

    monkeypatch.setattr(auth_module, "current_admin_role", fake_current_role)
    token, _ = issue_operator_session(
        operator_id="bound@example.com",
        role="operator.approver",
        mfa_verified=True,
        admin_bound=True,
    )
    client = TestClient(app)
    client.cookies.set(cookie_name(get_settings()), token)
    assert client.get("/internal/operations/session").status_code == 200

    current["role"] = None
    revoked = client.get("/internal/operations/session")
    assert revoked.status_code == 401
    assert revoked.json()["code"] == "ADMIN_ACCESS_REVOKED"

    current["role"] = "operator.readonly"
    assert client.get("/internal/operations/session").status_code == 401


class _AdminMappings:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def __iter__(self) -> Any:
        return iter(self._rows)

    def one(self) -> dict[str, Any]:
        return self._rows[0]


class _AdminRows:
    def __init__(self, rows: list[dict[str, Any]], *, rowcount: int = 0) -> None:
        self._rows = rows
        self.rowcount = rowcount

    def mappings(self) -> _AdminMappings:
        return _AdminMappings(self._rows)

    def __iter__(self) -> Any:
        from types import SimpleNamespace

        return iter(SimpleNamespace(**row) for row in self._rows)


class _MemoryAdmins:
    """Enough of an async connection to exercise admin grant and revoke SQL."""

    def __init__(self) -> None:
        self.managed: dict[str, dict[str, Any]] = {}
        self.revoked: set[str] = set()

    async def execute(self, statement: object, params: dict[str, Any] | None = None) -> _AdminRows:
        sql = " ".join(str(statement).split())
        bound = params or {}
        if sql.startswith("SELECT email, role FROM public.operations_admin_emails"):
            rows = [
                {"email": email, "role": row["role"]}
                for email, row in sorted(self.managed.items())
            ]
            return _AdminRows(rows)
        if sql.startswith("SELECT email FROM public.operations_admin_revocations"):
            return _AdminRows([{"email": email} for email in sorted(self.revoked)])
        if sql.startswith("SELECT email, role, created_by"):
            if "WHERE email" in sql:
                return _AdminRows([self.managed[str(bound["email"])]])
            return _AdminRows([row for _, row in sorted(self.managed.items())])
        if sql.startswith("DELETE FROM public.operations_admin_emails"):
            existed = self.managed.pop(str(bound["email"]), None) is not None
            return _AdminRows([], rowcount=int(existed))
        if sql.startswith("DELETE FROM public.operations_admin_revocations"):
            email = str(bound["email"])
            existed = email in self.revoked
            self.revoked.discard(email)
            return _AdminRows([], rowcount=int(existed))
        if sql.startswith("INSERT INTO public.operations_admin_revocations"):
            self.revoked.add(str(bound["email"]))
            return _AdminRows([], rowcount=1)
        if sql.startswith("INSERT INTO public.operations_admin_emails"):
            email = str(bound["email"])
            self.managed[email] = {
                "email": email,
                "role": bound["role"],
                "created_by": bound["created_by"],
                "updated_at_utc": None,
            }
            return _AdminRows([], rowcount=1)
        raise AssertionError(sql)


async def test_revoking_bootstrap_admin_removes_access_until_regrant() -> None:
    from edgemint.operations import portal_admin

    settings = Settings(
        environment="test",
        operations_admin_emails=(
            "seed@example.com=operator.readonly,kept@example.com=operator.standard"
        ),
    )
    db = _MemoryAdmins()
    db.managed["seed@example.com"] = {
        "email": "seed@example.com",
        "role": "operator.break_glass",
        "created_by": "boss@example.com",
        "updated_at_utc": None,
    }
    assert (
        await portal_admin.resolve_admin_role(db, settings, "seed@example.com")
        == "operator.break_glass"
    )

    removed = await portal_admin.delete_admin_email(
        db, email="Seed@Example.com", actor_id="boss@example.com", settings=settings
    )
    assert removed is True
    assert db.revoked == {"seed@example.com"}
    assert "seed@example.com" not in db.managed
    assert await portal_admin.resolve_admin_role(db, settings, "seed@example.com") is None
    listed = {item["email"] for item in await portal_admin.list_admin_entries(db, settings)}
    assert listed == {"kept@example.com"}

    db.managed["added@example.com"] = {
        "email": "added@example.com",
        "role": "operator.readonly",
        "created_by": "boss@example.com",
        "updated_at_utc": None,
    }
    assert await portal_admin.delete_admin_email(
        db, email="added@example.com", actor_id="boss@example.com", settings=settings
    )
    assert "added@example.com" not in db.revoked
    assert (
        await portal_admin.delete_admin_email(
            db, email="missing@example.com", actor_id="boss@example.com", settings=settings
        )
        is False
    )
    with pytest.raises(ValueError, match="CANNOT_REMOVE_SELF"):
        await portal_admin.delete_admin_email(
            db, email="kept@example.com", actor_id="kept@example.com", settings=settings
        )

    await portal_admin.upsert_admin_email(
        db,
        email="seed@example.com",
        role="operator.readonly",
        created_by="boss@example.com",
    )
    assert "seed@example.com" not in db.revoked
    assert (
        await portal_admin.resolve_admin_role(db, settings, "seed@example.com")
        == "operator.readonly"
    )


@pytest.mark.asyncio
async def test_current_admin_role_uses_environment_when_the_admin_tables_fail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from edgemint.building_blocks import database
    from edgemint.operations.auth import current_admin_role

    monkeypatch.setenv("EDGEMINT_ENVIRONMENT", "development")
    monkeypatch.setenv(
        "EDGEMINT_OPERATIONS_ADMIN_EMAILS",
        "dev-user@edgemint.local=operator.approver",
    )
    get_settings.cache_clear()

    def broken_transaction(**_kwargs: object) -> object:
        raise RuntimeError("undefined table public.operations_admin_revocations")

    monkeypatch.setattr(database, "transaction", broken_transaction)
    try:
        assert await current_admin_role("dev-user@edgemint.local") == "operator.approver"
    finally:
        get_settings.cache_clear()
