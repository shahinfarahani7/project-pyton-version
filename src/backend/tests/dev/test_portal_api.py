from __future__ import annotations

import asyncio
import os
import threading
import time
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from edgemint.building_blocks.settings import Settings
from edgemint.dev import fixtures
from edgemint.services import api_gateway
from fastapi.testclient import TestClient

pytestmark = pytest.mark.filterwarnings("ignore::jwt.InsecureKeyLengthWarning")
TEST_SIGNING_SECRET = "x" * 32


def _postgres_available() -> bool:
    return bool(os.environ.get("EDGEMINT_DATABASE_URL"))


requires_postgres = pytest.mark.skipif(not _postgres_available(), reason="PostgreSQL not available")


@pytest.fixture
def gateway_client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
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
    from edgemint.dev import portal_api

    # These session tests must not block on a phone result.
    monkeypatch.setattr(portal_api, "_api_key_task_wait_seconds", lambda: 0.0)
    return TestClient(api_gateway.app)


def test_api_key_prompt_body_creates_a_direct_task(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from edgemint.dev import dev_worker_api, portal_api

    settings = SimpleNamespace(database_url=None, environment="test")
    monkeypatch.setattr(portal_api, "get_settings", lambda: settings)
    monkeypatch.setattr(dev_worker_api, "get_settings", lambda: settings)
    created = fixtures.issue_dev_api_key(fixtures.DEV_WORKSPACE_PRIMARY, name="Prompt partner")
    secret = created["secret"]
    client = TestClient(api_gateway.app)
    path = f"/v1/workspaces/{fixtures.DEV_WORKSPACE_PRIMARY}/tasks"
    try:
        submitted = client.post(
            path,
            headers={"X-EdgeMint-Key": secret},
            json={"prompt": "hi what is your name"},
        )
        assert submitted.status_code == 201, submitted.text
        body = submitted.json()
        assert body["taskType"] == "text.direct"
        assert body["inputText"] == "hi what is your name"
        assert "instructions" not in body

        manifest = client.get(f"/v1/dev/worker/tasks/{body['id']}/input")
        assert manifest.status_code == 200, manifest.text
        assert manifest.json()["prompt"] == "hi what is your name"

        blank = client.post(
            path,
            headers={"X-EdgeMint-Key": secret},
            json={"prompt": "   "},
        )
        assert blank.status_code == 422
        assert blank.json()["detail"] == "PROMPT_REQUIRED"
    finally:
        fixtures.revoke_dev_api_key(fixtures.DEV_WORKSPACE_PRIMARY, created["id"])


def test_api_key_submits_task_without_database(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from edgemint.dev import portal_api

    monkeypatch.setattr(
        portal_api,
        "get_settings",
        lambda: SimpleNamespace(database_url=None, environment="test"),
    )
    created = fixtures.issue_dev_api_key(fixtures.DEV_WORKSPACE_PRIMARY, name="Offline partner")
    secret = created["secret"]
    client = TestClient(api_gateway.app)
    try:
        submitted = client.post(
            f"/v1/workspaces/{fixtures.DEV_WORKSPACE_PRIMARY}/tasks",
            headers={"X-EdgeMint-Key": secret},
            json={"taskType": "text.summarize", "inputText": "Submitted with an API key."},
        )
        assert submitted.status_code == 201, submitted.text
        task_id = submitted.json()["id"]

        fetched = client.get(
            f"/v1/workspaces/{fixtures.DEV_WORKSPACE_PRIMARY}/tasks/{task_id}",
            headers={"X-EdgeMint-Key": secret},
        )
        assert fetched.status_code == 200
        assert fetched.json()["taskType"] == "text.summarize"

        wrong_workspace = client.post(
            f"/v1/workspaces/{fixtures.DEV_WORKSPACE_STAGING}/tasks",
            headers={"X-EdgeMint-Key": secret},
            json={"taskType": "text.summarize", "inputText": "Wrong workspace."},
        )
        assert wrong_workspace.status_code == 403

        rejected = client.post(
            f"/v1/workspaces/{fixtures.DEV_WORKSPACE_PRIMARY}/tasks",
            headers={"X-EdgeMint-Key": f"{secret}x"},
            json={"taskType": "text.summarize", "inputText": "Rejected key."},
        )
        assert rejected.status_code == 401

        from edgemint.security.api_key_usage import usage

        summary = usage.summary(fixtures.DEV_WORKSPACE_PRIMARY, "day")
        [item] = [row for row in summary["items"] if row["keyId"] == created["id"]]
        assert item["rangeTasks"] == 1
        assert item["rangeRequests"] == 3
        assert item["rangeErrors"] == 1
    finally:
        revoked = fixtures.revoke_dev_api_key(fixtures.DEV_WORKSPACE_PRIMARY, created["id"])
        assert revoked is not None and revoked["status"] == "revoked"
        after = client.post(
            f"/v1/workspaces/{fixtures.DEV_WORKSPACE_PRIMARY}/tasks",
            headers={"X-EdgeMint-Key": secret},
            json={"taskType": "text.summarize", "inputText": "Revoked key."},
        )
        assert after.status_code == 401


def test_api_key_rate_limit_blocks_the_next_request(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from edgemint.billing import customer_fibon_store, platform_settings
    from edgemint.dev import portal_api
    from edgemint.security.api_key_rate_limit import limiter as api_key_rate_limiter
    from edgemint.security.api_key_usage import usage

    monkeypatch.setattr(
        portal_api,
        "get_settings",
        lambda: SimpleNamespace(
            database_url=None,
            environment="test",
            api_key_rate_limit=2,
            api_key_rate_window_seconds=60,
        ),
    )
    # Task creation prices from platform settings. Keep that lookup in memory so this
    # test does not depend on a reachable PostgreSQL server.
    monkeypatch.setattr(platform_settings, "sync_database_configured", lambda: False)
    monkeypatch.setattr(customer_fibon_store, "sync_database_configured", lambda: False)
    platform_settings.invalidate_settings_cache()
    primary = fixtures.issue_dev_api_key(fixtures.DEV_WORKSPACE_PRIMARY, name="Rate limited partner")
    other = fixtures.issue_dev_api_key(fixtures.DEV_WORKSPACE_PRIMARY, name="Rate limited other")
    client = TestClient(api_gateway.app)
    payload = {"taskType": "text.summarize", "inputText": "Counted against the key."}
    path = f"/v1/workspaces/{fixtures.DEV_WORKSPACE_PRIMARY}/tasks"
    try:
        first = client.post(path, headers={"X-EdgeMint-Key": primary["secret"]}, json=payload)
        assert first.status_code == 201, first.text
        assert first.headers["X-RateLimit-Limit"] == "2"
        assert first.headers["X-RateLimit-Remaining"] == "1"
        assert "retry-after" not in first.headers

        second = client.post(path, headers={"X-EdgeMint-Key": primary["secret"]}, json=payload)
        assert second.status_code == 201, second.text
        assert second.headers["X-RateLimit-Remaining"] == "0"

        blocked = client.post(path, headers={"X-EdgeMint-Key": primary["secret"]}, json=payload)
        assert blocked.status_code == 429
        assert blocked.json()["detail"] == "API_KEY_RATE_LIMITED"
        assert blocked.headers["X-RateLimit-Remaining"] == "0"
        assert int(blocked.headers["Retry-After"]) >= 1

        still_blocked = client.post(path, headers={"X-EdgeMint-Key": primary["secret"]}, json=payload)
        assert still_blocked.status_code == 429

        unknown = client.post(path, headers={"X-EdgeMint-Key": f"{primary['secret']}x"}, json=payload)
        assert unknown.status_code == 401

        independent = client.post(path, headers={"X-EdgeMint-Key": other["secret"]}, json=payload)
        assert independent.status_code == 201, independent.text
        assert independent.headers["X-RateLimit-Remaining"] == "1"

        summary = usage.summary(fixtures.DEV_WORKSPACE_PRIMARY, "day")
        [primary_usage] = [row for row in summary["items"] if row["keyId"] == primary["id"]]
        assert primary_usage["rangeTasks"] == 2
        assert primary_usage["rangeErrors"] == 2
    finally:
        platform_settings.invalidate_settings_cache()
        api_key_rate_limiter.forget(primary["id"])
        api_key_rate_limiter.forget(other["id"])
        fixtures.revoke_dev_api_key(fixtures.DEV_WORKSPACE_PRIMARY, primary["id"])
        fixtures.revoke_dev_api_key(fixtures.DEV_WORKSPACE_PRIMARY, other["id"])


def _offline_portal_settings(monkeypatch: pytest.MonkeyPatch, *, wait_seconds: float) -> None:
    from types import SimpleNamespace

    from edgemint.billing import customer_fibon_store, platform_settings
    from edgemint.dev import assignment_bridge, portal_api

    monkeypatch.setattr(
        portal_api,
        "get_settings",
        lambda: SimpleNamespace(
            database_url=None,
            environment="test",
            api_key_task_wait_seconds=wait_seconds,
        ),
    )
    monkeypatch.setattr(platform_settings, "sync_database_configured", lambda: False)
    monkeypatch.setattr(customer_fibon_store, "sync_database_configured", lambda: False)
    monkeypatch.setattr(assignment_bridge, "enqueue_assignment_for_worker", lambda **_kwargs: {"queued": True})
    platform_settings.invalidate_settings_cache()


def _deliver_when_queued(prompt: str, **execution: str) -> threading.Thread:
    def deliver() -> None:
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            tasks = fixtures.dev_tasks(fixtures.DEV_WORKSPACE_PRIMARY)["items"]
            match = next((task for task in tasks if task.get("inputText") == prompt), None)
            if match is not None and match.get("lifecycleStatus") == "queued":
                fixtures.update_dev_task_execution(match["id"], **execution)
                return
            time.sleep(0.02)

    worker = threading.Thread(target=deliver)
    worker.start()
    return worker


def test_api_key_submission_returns_the_task_result(monkeypatch: pytest.MonkeyPatch) -> None:
    from edgemint.billing import platform_settings

    _offline_portal_settings(monkeypatch, wait_seconds=3)
    created = fixtures.issue_dev_api_key(fixtures.DEV_WORKSPACE_PRIMARY, name="Waiting partner")
    prompt = "api-key-wait-result-7f3a"
    client = TestClient(api_gateway.app)
    worker = _deliver_when_queued(
        prompt,
        lifecycle_status="succeeded",
        execution_status="completed",
        result_text="hello from the phone",
    )
    try:
        submitted = client.post(
            f"/v1/workspaces/{fixtures.DEV_WORKSPACE_PRIMARY}/tasks",
            headers={"X-EdgeMint-Key": created["secret"]},
            json={"prompt": prompt},
        )
        assert submitted.status_code == 201, submitted.text
        body = submitted.json()
        assert body["lifecycleStatus"] == "succeeded"
        assert body["resultText"] == "hello from the phone"
        assert body["inputText"] == prompt
    finally:
        worker.join(timeout=3)
        platform_settings.invalidate_settings_cache()
        fixtures.revoke_dev_api_key(fixtures.DEV_WORKSPACE_PRIMARY, created["id"])


def test_api_key_submission_returns_a_failed_task(monkeypatch: pytest.MonkeyPatch) -> None:
    from edgemint.billing import platform_settings

    _offline_portal_settings(monkeypatch, wait_seconds=3)
    created = fixtures.issue_dev_api_key(fixtures.DEV_WORKSPACE_PRIMARY, name="Failing partner")
    prompt = "api-key-wait-failure-7f3a"
    client = TestClient(api_gateway.app)
    worker = _deliver_when_queued(
        prompt,
        lifecycle_status="failed",
        execution_status="failed",
        failure_reason_code="MODEL_ERROR",
        failure_reason="phone stopped",
    )
    try:
        submitted = client.post(
            f"/v1/workspaces/{fixtures.DEV_WORKSPACE_PRIMARY}/tasks",
            headers={"X-EdgeMint-Key": created["secret"]},
            json={"prompt": prompt},
        )
        assert submitted.status_code == 201, submitted.text
        body = submitted.json()
        assert body["lifecycleStatus"] == "failed"
        assert body["failureReason"] == "phone stopped"
        assert "resultText" not in body
    finally:
        worker.join(timeout=3)
        platform_settings.invalidate_settings_cache()
        fixtures.revoke_dev_api_key(fixtures.DEV_WORKSPACE_PRIMARY, created["id"])


def test_api_key_submission_times_out_without_a_result(monkeypatch: pytest.MonkeyPatch) -> None:
    from edgemint.billing import platform_settings

    _offline_portal_settings(monkeypatch, wait_seconds=0.4)
    created = fixtures.issue_dev_api_key(fixtures.DEV_WORKSPACE_PRIMARY, name="Slow partner")
    prompt = "api-key-wait-timeout-7f3a"
    client = TestClient(api_gateway.app)
    try:
        submitted = client.post(
            f"/v1/workspaces/{fixtures.DEV_WORKSPACE_PRIMARY}/tasks",
            headers={"X-EdgeMint-Key": created["secret"]},
            json={"prompt": prompt},
        )
        assert submitted.status_code == 504, submitted.text
        assert submitted.json()["detail"] == "TASK_RESULT_TIMEOUT"
        task_id = submitted.headers["X-EdgeMint-Task-Id"]
        fetched = client.get(
            f"/v1/workspaces/{fixtures.DEV_WORKSPACE_PRIMARY}/tasks/{task_id}",
            headers={"X-EdgeMint-Key": created["secret"]},
        )
        assert fetched.status_code == 200, fetched.text
        assert fetched.json()["lifecycleStatus"] == "queued"
        assert "resultText" not in fetched.json()
    finally:
        platform_settings.invalidate_settings_cache()
        fixtures.revoke_dev_api_key(fixtures.DEV_WORKSPACE_PRIMARY, created["id"])


def test_browser_session_submission_does_not_wait_for_a_result(monkeypatch: pytest.MonkeyPatch) -> None:
    from edgemint.billing import platform_settings
    from edgemint.dev import portal_api
    from edgemint.security.tokens import BrowserSessionRecord

    _offline_portal_settings(monkeypatch, wait_seconds=5)

    async def session_without_a_key(_request, _response):
        now = datetime.now(UTC)
        return BrowserSessionRecord(
            session_id=UUID(int=9),
            public_id="ses_api_key_wait",
            principal_id=fixtures.DEV_PRINCIPAL_ID,
            workspace_id=fixtures.DEV_WORKSPACE_PRIMARY,
            authorization_generation=1,
            risk_state="clear",
            revoked=False,
            absolute_expires_at=now + timedelta(hours=1),
            idle_expires_at=now + timedelta(hours=1),
        )

    monkeypatch.setattr(portal_api, "require_dev_portal_session", session_without_a_key)
    client = TestClient(api_gateway.app)
    try:
        submitted = client.post(
            f"/v1/workspaces/{fixtures.DEV_WORKSPACE_PRIMARY}/tasks",
            json={"prompt": "browser-session-does-not-wait-7f3a"},
        )
        assert submitted.status_code == 201, submitted.text
        body = submitted.json()
        assert body["lifecycleStatus"] == "queued"
        assert "resultText" not in body
    finally:
        platform_settings.invalidate_settings_cache()


def test_current_session_rejects_a_missing_cookie(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from edgemint.dev import email_otp, portal_api

    async def skip_hydrate() -> None:
        return None

    monkeypatch.setattr(email_otp, "hydrate_local_accounts", skip_hydrate)
    monkeypatch.setattr(
        portal_api,
        "get_settings",
        lambda: SimpleNamespace(environment="test", worker_session_ttl_seconds=3600),
    )
    response = TestClient(api_gateway.app).get("/auth/sessions/current")
    assert response.status_code == 401


def test_current_session_returns_the_cookie_record(monkeypatch: pytest.MonkeyPatch) -> None:
    from datetime import UTC, datetime, timedelta

    from edgemint.dev import portal_api
    from edgemint.security.tokens import BrowserSessionRecord

    record = BrowserSessionRecord(
        session_id=UUID(int=1),
        public_id="ses_current",
        principal_id=fixtures.DEV_PRINCIPAL_ID,
        workspace_id=fixtures.DEV_WORKSPACE_PRIMARY,
        authorization_generation=3,
        risk_state="clear",
        revoked=False,
        absolute_expires_at=datetime.now(UTC) + timedelta(hours=1),
        idle_expires_at=datetime.now(UTC) + timedelta(minutes=30),
    )

    async def fake_require(_request: object, _response: object) -> BrowserSessionRecord:
        return record

    async def not_an_admin(_email: str | None) -> None:
        return None

    monkeypatch.setattr(portal_api, "require_dev_portal_session", fake_require)
    monkeypatch.setattr(api_gateway, "_operations_admin_role", not_an_admin)
    response = TestClient(api_gateway.app).get("/auth/sessions/current")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["sessionPublicId"] == "ses_current"
    assert body["workspaceId"] == str(fixtures.DEV_WORKSPACE_PRIMARY)
    assert body["authorizationGeneration"] == 3
    assert body["role"] == "customer"
    assert body["operationsAdmin"] is False


@requires_postgres
def test_dev_portal_routes_require_session(gateway_client: TestClient) -> None:
    response = gateway_client.get("/v1/workspaces")
    assert response.status_code == 401


@requires_postgres
def test_dev_portal_lists_workspace_data(gateway_client: TestClient) -> None:
    login = gateway_client.post(
        "/auth/sessions",
        json={
            "principalId": str(fixtures.DEV_PRINCIPAL_ID),
            "workspaceId": str(fixtures.DEV_WORKSPACE_PRIMARY),
            "permissions": ["customer.tasks:read", "customer.billing:read"],
        },
    )
    assert login.status_code == 200, login.text
    current = gateway_client.get("/auth/sessions/current")
    assert current.status_code == 200, current.text
    assert current.json()["sessionPublicId"] == login.json()["sessionPublicId"]
    assert current.json()["workspaceId"] == login.json()["workspaceId"]

    workspaces = gateway_client.get("/v1/workspaces")
    assert workspaces.status_code == 200
    assert len(workspaces.json()["items"]) == 2

    tasks = gateway_client.get(f"/v1/workspaces/{fixtures.DEV_WORKSPACE_PRIMARY}/tasks")
    assert tasks.status_code == 200, tasks.text
    assert len(tasks.json()["items"]) >= 3
    assert "edgemint-session=" in tasks.headers.get("set-cookie", "")
    detail = gateway_client.get(
        f"/v1/workspaces/{fixtures.DEV_WORKSPACE_PRIMARY}/tasks/{tasks.json()['items'][0]['id']}"
    )
    assert detail.status_code == 200, detail.text
    assert "edgemint-session=" in detail.headers.get("set-cookie", "")

    billing = gateway_client.get(f"/v1/workspaces/{fixtures.DEV_WORKSPACE_PRIMARY}/credit-balance")
    assert billing.status_code == 200
    assert billing.json()["status"] == "ready"

    wrong_workspace = gateway_client.get(f"/v1/workspaces/{fixtures.DEV_WORKSPACE_STAGING}/tasks")
    assert wrong_workspace.status_code == 403


@requires_postgres
async def test_dev_portal_parallel_task_reads_slide_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The portal polls several task routes at once. Each one slides the same session row."""
    import httpx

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
    transport = httpx.ASGITransport(app=api_gateway.app)
    path = f"/v1/workspaces/{fixtures.DEV_WORKSPACE_PRIMARY}/tasks"
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        login = await client.post(
            "/auth/sessions",
            json={
                "principalId": str(fixtures.DEV_PRINCIPAL_ID),
                "workspaceId": str(fixtures.DEV_WORKSPACE_PRIMARY),
                "permissions": ["customer.tasks:read"],
            },
        )
        assert login.status_code == 200, login.text
        responses = await asyncio.gather(*(client.get(path) for _ in range(8)))
    assert [response.status_code for response in responses] == [200] * 8


@requires_postgres
async def test_dev_portal_parallel_task_reads_slide_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The portal polls several task routes at once. Each one slides the same session row."""
    import httpx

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
    transport = httpx.ASGITransport(app=api_gateway.app)
    path = f"/v1/workspaces/{fixtures.DEV_WORKSPACE_PRIMARY}/tasks"
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        login = await client.post(
            "/auth/sessions",
            json={
                "principalId": str(fixtures.DEV_PRINCIPAL_ID),
                "workspaceId": str(fixtures.DEV_WORKSPACE_PRIMARY),
                "permissions": ["customer.tasks:read"],
            },
        )
        assert login.status_code == 200, login.text
        responses = await asyncio.gather(*(client.get(path) for _ in range(8)))
    assert [response.status_code for response in responses] == [200] * 8


@requires_postgres
def test_dev_portal_creates_task_with_custom_text(gateway_client: TestClient) -> None:
    login = gateway_client.post(
        "/auth/sessions",
        json={
            "principalId": str(fixtures.DEV_PRINCIPAL_ID),
            "workspaceId": str(fixtures.DEV_WORKSPACE_PRIMARY),
            "permissions": ["customer.tasks:read", "customer.tasks:write"],
        },
    )
    assert login.status_code == 200, login.text

    created = gateway_client.post(
        f"/v1/workspaces/{fixtures.DEV_WORKSPACE_PRIMARY}/tasks",
        json={
            "taskType": "text.summarize",
            "inputText": "Customer paragraph about EdgeMint testing.",
            "instructions": "Return distinct points and one practical improvement.",
        },
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["taskType"] == "text.summarize"
    assert body["inputLabel"] == "Pasted text"

    manifest = gateway_client.get(f"/v1/dev/worker/tasks/{body['id']}/input")
    assert manifest.status_code == 200, manifest.text
    manifest_body = manifest.json()
    assert manifest_body["customInput"] is True
    assert "Customer paragraph about EdgeMint testing." in manifest_body["prompt"]
    assert (
        manifest_body["instructions"]
        == "Return distinct points and one practical improvement."
    )


@requires_postgres
def test_dev_portal_creates_task(gateway_client: TestClient) -> None:
    login = gateway_client.post(
        "/auth/sessions",
        json={
            "principalId": str(fixtures.DEV_PRINCIPAL_ID),
            "workspaceId": str(fixtures.DEV_WORKSPACE_PRIMARY),
            "permissions": ["customer.tasks:read", "customer.tasks:write"],
        },
    )
    assert login.status_code == 200, login.text

    before = gateway_client.get(f"/v1/workspaces/{fixtures.DEV_WORKSPACE_PRIMARY}/tasks")
    assert before.status_code == 200
    initial_count = len(before.json()["items"])

    created = gateway_client.post(
        f"/v1/workspaces/{fixtures.DEV_WORKSPACE_PRIMARY}/tasks",
        json={"taskType": "document.ocr"},
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["taskType"] == "document.ocr"
    assert body["lifecycleStatus"] == "queued"
    assert body["executionStatus"] == "pending"
    assert body["assignmentId"] == body["id"]
    assert body["createdAt"]
    assert body["updatedAt"]

    after = gateway_client.get(f"/v1/workspaces/{fixtures.DEV_WORKSPACE_PRIMARY}/tasks")
    assert after.status_code == 200
    assert len(after.json()["items"]) == initial_count + 1


@requires_postgres
def test_dev_portal_cancels_task_and_removes_worker_delivery(
    gateway_client: TestClient,
) -> None:
    from edgemint.dev import worker_assignments

    login = gateway_client.post(
        "/auth/sessions",
        json={
            "principalId": str(fixtures.DEV_PRINCIPAL_ID),
            "workspaceId": str(fixtures.DEV_WORKSPACE_PRIMARY),
            "permissions": ["customer.tasks:read", "customer.tasks:write"],
        },
    )
    assert login.status_code == 200, login.text

    created = gateway_client.post(
        f"/v1/workspaces/{fixtures.DEV_WORKSPACE_PRIMARY}/tasks",
        json={
            "taskType": "text.summarize",
            "inputText": "Cancel this queued task before worker execution.",
        },
    )
    assert created.status_code == 201, created.text
    task_id = created.json()["id"]

    cancelled = gateway_client.post(
        f"/v1/workspaces/{fixtures.DEV_WORKSPACE_PRIMARY}/tasks/{task_id}:cancel"
    )
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["lifecycleStatus"] == "cancelled"
    assert cancelled.json()["executionStatus"] == "cancelled"
    assert all(
        assignment["assignmentId"] != task_id
        for assignment in worker_assignments.list_pending_assignments()
    )

    listed = gateway_client.get(
        f"/v1/workspaces/{fixtures.DEV_WORKSPACE_PRIMARY}/tasks"
    )
    matched = next(item for item in listed.json()["items"] if item["id"] == task_id)
    assert matched["lifecycleStatus"] == "cancelled"


@requires_postgres
def test_dev_portal_lists_task_types(gateway_client: TestClient) -> None:
    login = gateway_client.post(
        "/auth/sessions",
        json={
            "principalId": str(fixtures.DEV_PRINCIPAL_ID),
            "workspaceId": str(fixtures.DEV_WORKSPACE_PRIMARY),
            "permissions": ["customer.tasks:read"],
        },
    )
    assert login.status_code == 200, login.text

    catalog = gateway_client.get("/v1/task-types")
    assert catalog.status_code == 200
    body = catalog.json()
    assert body["total"] >= 50
    assert any(item["value"] == "ocr.receipt" for item in body["items"])

    filtered = gateway_client.get("/v1/task-types", params={"q": "nsfw"})
    assert filtered.status_code == 200
    assert filtered.json()["total"] >= 1


@requires_postgres
def test_dev_portal_rejects_unknown_task_type(gateway_client: TestClient) -> None:
    login = gateway_client.post(
        "/auth/sessions",
        json={
            "principalId": str(fixtures.DEV_PRINCIPAL_ID),
            "workspaceId": str(fixtures.DEV_WORKSPACE_PRIMARY),
            "permissions": ["customer.tasks:write"],
        },
    )
    assert login.status_code == 200, login.text

    created = gateway_client.post(
        f"/v1/workspaces/{fixtures.DEV_WORKSPACE_PRIMARY}/tasks",
        json={"taskType": "unknown.task"},
    )
    assert created.status_code == 422
    assert created.json()["detail"] == "UNSUPPORTED_TASK_TYPE"


@requires_postgres
def test_dev_portal_task_responses_include_task_type_meta(gateway_client: TestClient) -> None:
    login = gateway_client.post(
        "/auth/sessions",
        json={
            "principalId": str(fixtures.DEV_PRINCIPAL_ID),
            "workspaceId": str(fixtures.DEV_WORKSPACE_PRIMARY),
            "permissions": ["customer.tasks:read", "customer.tasks:write"],
        },
    )
    assert login.status_code == 200, login.text

    created = gateway_client.post(
        f"/v1/workspaces/{fixtures.DEV_WORKSPACE_PRIMARY}/tasks",
        json={"taskType": "ocr.receipt"},
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["taskType"] == "ocr.receipt"
    assert body["taskTypeLabel"] == "OCR receipt"
    assert body["taskTypeMeta"]["pipelineFamily"] == "document.ocr"

    listed = gateway_client.get(f"/v1/workspaces/{fixtures.DEV_WORKSPACE_PRIMARY}/tasks")
    assert listed.status_code == 200
    matched = next(item for item in listed.json()["items"] if item["id"] == body["id"])
    assert matched["taskTypeLabel"] == "OCR receipt"
    assert matched["taskTypeMeta"]["value"] == "ocr.receipt"


@requires_postgres
def test_dev_api_key_submits_task_without_browser_session(gateway_client: TestClient) -> None:
    login = gateway_client.post(
        "/auth/sessions",
        json={
            "principalId": str(fixtures.DEV_PRINCIPAL_ID),
            "workspaceId": str(fixtures.DEV_WORKSPACE_PRIMARY),
            "permissions": ["customer.tasks:read", "customer.tasks:write", "customer.apikeys:read"],
        },
    )
    assert login.status_code == 200, login.text

    created_key = gateway_client.post(
        "/v1/api-keys",
        headers={"Idempotency-Key": "partner-task-key-0001"},
        json={
            "name": "Partner task key",
            "scopes": ["customer.tasks:read", "customer.tasks:write"],
        },
    )
    assert created_key.status_code == 201, created_key.text
    key_body = created_key.json()
    secret = key_body["secret"]
    assert secret.startswith("emk_")
    key_id = key_body["id"]

    try:
        listed = gateway_client.get("/v1/api-keys")
        assert listed.status_code == 200
        published = next(item for item in listed.json()["items"] if item["id"] == key_id)
        assert "secret" not in published
        assert published["prefix"] == secret[:11]

        anonymous = TestClient(api_gateway.app)
        denied = anonymous.get("/v1/api-keys", headers={"X-EdgeMint-Key": secret})
        assert denied.status_code == 401

        submitted = anonymous.post(
            f"/v1/workspaces/{fixtures.DEV_WORKSPACE_PRIMARY}/tasks",
            headers={"X-EdgeMint-Key": secret},
            json={
                "taskType": "text.summarize",
                "inputText": "Submitted with an API key.",
            },
        )
        assert submitted.status_code == 201, submitted.text
        task_id = submitted.json()["id"]

        fetched = anonymous.get(
            f"/v1/workspaces/{fixtures.DEV_WORKSPACE_PRIMARY}/tasks/{task_id}",
            headers={"X-EdgeMint-Key": secret},
        )
        assert fetched.status_code == 200
        assert fetched.json()["id"] == task_id

        wrong_workspace = anonymous.post(
            f"/v1/workspaces/{fixtures.DEV_WORKSPACE_STAGING}/tasks",
            headers={"X-EdgeMint-Key": secret},
            json={"taskType": "text.summarize", "inputText": "Wrong workspace."},
        )
        assert wrong_workspace.status_code == 403

        rejected = anonymous.post(
            f"/v1/workspaces/{fixtures.DEV_WORKSPACE_PRIMARY}/tasks",
            headers={"X-EdgeMint-Key": f"{secret}x"},
            json={"taskType": "text.summarize", "inputText": "Rejected key."},
        )
        assert rejected.status_code == 401
    finally:
        revoked = gateway_client.post(
            f"/v1/api-keys/{key_id}:revoke",
            headers={"Idempotency-Key": "partner-task-key-revoke"},
        )
        assert revoked.status_code == 200, revoked.text
        assert revoked.json()["status"] == "revoked"

    anonymous = TestClient(api_gateway.app)
    after_revoke = anonymous.post(
        f"/v1/workspaces/{fixtures.DEV_WORKSPACE_PRIMARY}/tasks",
        headers={"X-EdgeMint-Key": secret},
        json={"taskType": "text.summarize", "inputText": "Revoked key."},
    )
    assert after_revoke.status_code == 401
