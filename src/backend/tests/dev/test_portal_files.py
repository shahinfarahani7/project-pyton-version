from __future__ import annotations

from types import SimpleNamespace

from edgemint.dev import fixtures, portal_files, worker_task_inputs
from edgemint.services import api_gateway
from fastapi.testclient import TestClient

_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 24


def test_portal_lists_and_deletes_uploaded_files(monkeypatch) -> None:
    from edgemint.dev import portal_api

    monkeypatch.setattr(
        portal_api,
        "get_settings",
        lambda: SimpleNamespace(database_url=None, environment="test"),
    )
    created = fixtures.issue_dev_api_key(fixtures.DEV_WORKSPACE_PRIMARY, name="File library")
    secret = created["secret"]
    client = TestClient(api_gateway.app)
    headers = {"X-EdgeMint-Key": secret}
    task_id = None
    try:
        submitted = client.post(
            f"/v1/workspaces/{fixtures.DEV_WORKSPACE_PRIMARY}/tasks",
            headers=headers,
            data={"taskType": "image.classify", "instructions": "Classify this receipt."},
            files={"inputFile": ("receipt.png", _PNG, "image/png")},
        )
        assert submitted.status_code == 201, submitted.text
        task_id = submitted.json()["id"]

        listed = client.get(
            f"/v1/workspaces/{fixtures.DEV_WORKSPACE_PRIMARY}/files",
            headers=headers,
        )
        assert listed.status_code == 200, listed.text
        items = listed.json()["items"]
        match = next(item for item in items if item["taskId"] == task_id and item["role"] == "input")
        assert match["name"] == "receipt.png"
        assert match["sizeBytes"] == len(_PNG)
        assert match["status"] == "ready"
        assert "invoice-batch-q3.pdf" not in {item["name"] for item in items}
        assert worker_task_inputs.input_content(task_id) is not None

        removed = client.delete(
            f"/v1/workspaces/{fixtures.DEV_WORKSPACE_PRIMARY}/files/{match['id']}",
            headers=headers,
        )
        assert removed.status_code == 200, removed.text
        assert removed.json()["status"] == "deleted"
        assert worker_task_inputs.input_content(task_id) is None

        worker_task_inputs.record_output(
            task_id=task_id,
            result_text="label",
            result_file_bytes=b"result-bytes",
            result_file_name="mask.png",
            result_mime_type="image/png",
        )
        with_result = client.get(
            f"/v1/workspaces/{fixtures.DEV_WORKSPACE_PRIMARY}/files",
            headers=headers,
        )
        result = next(
            item
            for item in with_result.json()["items"]
            if item["taskId"] == task_id and item["role"] == "result"
        )
        assert result["name"] == "mask.png"
        assert result["sizeBytes"] == len(b"result-bytes")
        assert worker_task_inputs.result_content(task_id) is not None
        input_ids = [
            item["id"]
            for item in with_result.json()["items"]
            if item["taskId"] == task_id and item["role"] == "input"
        ]
        assert input_ids == []

        hidden = client.get(
            f"/v1/workspaces/{fixtures.DEV_WORKSPACE_STAGING}/files",
            headers=headers,
        )
        assert hidden.status_code == 403

        removed_result = client.delete(
            f"/v1/workspaces/{fixtures.DEV_WORKSPACE_PRIMARY}/files/{result['id']}",
            headers=headers,
        )
        assert removed_result.status_code == 200
        assert worker_task_inputs.result_content(task_id) is None
        task = fixtures.dev_task(fixtures.DEV_WORKSPACE_PRIMARY, task_id)
        assert task is not None
        assert "resultArtifactUrl" not in task

        after = client.get(
            f"/v1/workspaces/{fixtures.DEV_WORKSPACE_PRIMARY}/files",
            headers=headers,
        )
        remaining = [item["id"] for item in after.json()["items"]]
        assert match["id"] not in remaining
        assert result["id"] not in remaining

        missing = client.delete(
            f"/v1/workspaces/{fixtures.DEV_WORKSPACE_PRIMARY}/files/{match['id']}",
            headers=headers,
        )
        assert missing.status_code == 404
    finally:
        if task_id is not None:
            portal_files.delete_file(fixtures.DEV_WORKSPACE_PRIMARY, f"fil_input_{task_id}")
            portal_files.delete_file(fixtures.DEV_WORKSPACE_PRIMARY, f"fil_result_{task_id}")
        fixtures.revoke_dev_api_key(fixtures.DEV_WORKSPACE_PRIMARY, created["id"])


def test_workspace_storage_ceiling_is_500_mib(monkeypatch) -> None:
    from edgemint.dev import portal_api

    monkeypatch.setattr(
        portal_api,
        "get_settings",
        lambda: SimpleNamespace(database_url=None, environment="test"),
    )
    created = fixtures.issue_dev_api_key(fixtures.DEV_WORKSPACE_PRIMARY, name="Storage ceiling")
    client = TestClient(api_gateway.app)
    headers = {"X-EdgeMint-Key": created["secret"]}
    filler_id = "fil_input_tsk_storage_fill"
    task_id = None
    try:
        task = fixtures.create_dev_task(
            fixtures.DEV_WORKSPACE_PRIMARY,
            task_type="text.summarize",
            input_text="storage ceiling",
        )
        task_id = task["id"]
        used_before = portal_files.used_bytes(fixtures.DEV_WORKSPACE_PRIMARY)
        filler_bytes = portal_files.STORAGE_LIMIT_BYTES - used_before
        assert filler_bytes > len(_PNG)
        portal_files.remember_file(
            fixtures.DEV_WORKSPACE_PRIMARY,
            task_id="tsk_storage_fill",
            role="input",
            name="fill.bin",
            size_bytes=filler_bytes,
            content_type="application/octet-stream",
            created_at="2026-07-28T16:00:00+00:00",
        )
        listed = client.get(
            f"/v1/workspaces/{fixtures.DEV_WORKSPACE_PRIMARY}/files",
            headers=headers,
        )
        assert listed.status_code == 200, listed.text
        storage = listed.json()["storage"]
        assert storage["limitBytes"] == portal_files.STORAGE_LIMIT_BYTES
        assert storage["usedBytes"] == portal_files.STORAGE_LIMIT_BYTES

        rejected = client.post(
            f"/v1/workspaces/{fixtures.DEV_WORKSPACE_PRIMARY}/tasks",
            headers=headers,
            data={"taskType": "image.classify", "instructions": "One more byte."},
            files={"inputFile": ("extra.png", _PNG, "image/png")},
        )
        assert rejected.status_code == 413, rejected.text
        assert rejected.json()["detail"] == "STORAGE_LIMIT_EXCEEDED"

        rejected_result = None
        try:
            worker_task_inputs.record_output(
                task_id=task_id,
                result_text="done",
                result_file_bytes=b"x",
                result_file_name="out.bin",
                result_mime_type="application/octet-stream",
            )
        except ValueError as exc:
            rejected_result = str(exc)
        assert rejected_result == "STORAGE_LIMIT_EXCEEDED"
        assert worker_task_inputs.result_content(task_id) is None
        assert fixtures.dev_task(fixtures.DEV_WORKSPACE_PRIMARY, task_id)["lifecycleStatus"] == "queued"

        portal_files.delete_file(fixtures.DEV_WORKSPACE_PRIMARY, filler_id)
        worker_task_inputs.record_output(
            task_id=task_id,
            result_text="done",
            result_file_bytes=b"x",
            result_file_name="out.bin",
            result_mime_type="application/octet-stream",
        )
        assert worker_task_inputs.result_content(task_id) is not None
        assert portal_files.used_bytes(fixtures.DEV_WORKSPACE_PRIMARY) == used_before + 1
    finally:
        portal_files.delete_file(fixtures.DEV_WORKSPACE_PRIMARY, filler_id)
        if task_id is not None:
            portal_files.delete_file(fixtures.DEV_WORKSPACE_PRIMARY, f"fil_result_{task_id}")
            worker_task_inputs.release_task_result(task_id)
        fixtures.revoke_dev_api_key(fixtures.DEV_WORKSPACE_PRIMARY, created["id"])
