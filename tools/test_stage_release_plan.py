#!/usr/bin/env python3
"""Regression checks for stage path classification and APK reuse."""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import stage_release_plan as plan

SCRIPT = Path(__file__).with_name("stage_release_plan.py")
CERT = "83da58af77fd8b08bc59ce6f49f3547c64921ae4aef2e3eedda91718277247c5"
COMMIT = "a" * 40


def previous_manifest(**overrides: object) -> dict[str, object]:
    document: dict[str, object] = {
        "commit": "b" * 40,
        "versionName": "5.0.16",
        "versionCode": 40210,
        "apkFile": "FibonAi-5.0.16-40210.apk",
        "apkSha256": "c" * 64,
        "apkSize": 4,
        "certSha256": CERT,
        "runId": "10",
        "builtAtUtc": "2026-12-01T00:00:00Z",
    }
    document.update(overrides)
    return document


class ClassifyPathsTest(unittest.TestCase):
    def test_nested_worker_path_builds_apk(self) -> None:
        flags = plan.classify_paths(["src/apps/worker/lib/main.dart"])
        self.assertEqual(flags, {"worker_app": True, "server_stack": False})

    def test_workflow_change_builds_apk(self) -> None:
        flags = plan.classify_paths([".github/workflows/stage.yml"])
        self.assertTrue(flags["worker_app"])
        self.assertFalse(flags["server_stack"])

    def test_server_image_inputs_reuse_apk(self) -> None:
        paths = [
            "src/backend/edgemint/services/api_gateway.py",
            "src/shared/task-types/catalog.json",
            "src/apps/shared/format.ts",
            "src/apps/customer-portal/src/App.tsx",
            "src/apps/operations-portal/src/main.tsx",
            "dsl/workflows/task-lifecycle.yaml",
            "generated/typescript/index.ts",
            "compose.backend.yaml",
            "compose.portals.yaml",
            "compose.yaml",
            "package.json",
            "package-lock.json",
        ]
        flags = plan.classify_paths(paths)
        self.assertFalse(flags["worker_app"])
        self.assertTrue(flags["server_stack"])

    def test_docs_only_publish_nothing(self) -> None:
        flags = plan.classify_paths(["docs/modules/stage-cicd.md", "README.md"])
        self.assertEqual(flags, {"worker_app": False, "server_stack": False})

    def test_worker_and_backend_together_build_apk(self) -> None:
        flags = plan.classify_paths(
            ["src/apps/worker/android/app/build.gradle.kts", "src/backend/requirements-backend.lock"]
        )
        self.assertTrue(flags["worker_app"])
        self.assertTrue(flags["server_stack"])

    def test_similar_prefix_is_not_the_worker_app(self) -> None:
        flags = plan.classify_paths(["src/apps/workerish/lib/main.dart"])
        self.assertFalse(flags["worker_app"])
        self.assertFalse(flags["server_stack"])

    def test_cli_writes_github_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "github-output.txt"
            proc = subprocess.run(
                [sys.executable, str(SCRIPT), "classify", "--github-output", str(output)],
                input="src/backend/edgemint/app.py\nsrc/apps/worker/lib/main.dart\n",
                text=True,
                check=False,
                capture_output=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            text = output.read_text(encoding="utf-8")
            self.assertIn("worker_app=true\n", text)
            self.assertIn("server_stack=true\n", text)


class ReuseReleaseTest(unittest.TestCase):
    def test_newest_prerelease_wins(self) -> None:
        releases = [
            {"tagName": "stage-" + "a" * 12, "isPrerelease": True, "createdAt": "2026-12-01T00:00:00Z"},
            {"tagName": "stage-" + "b" * 12, "isPrerelease": True, "createdAt": "2026-12-02T00:00:00Z"},
            {"tagName": "v1.0.0", "isPrerelease": False, "createdAt": "2026-12-03T00:00:00Z"},
            {"tagName": "stage-not-a-sha", "isPrerelease": True, "createdAt": "2026-12-04T00:00:00Z"},
        ]
        chosen = plan.newest_stage_release(releases)
        self.assertEqual(chosen["tagName"], "stage-" + "b" * 12)

    def test_missing_stage_release_fails_closed(self) -> None:
        with self.assertRaises(plan.StageReleaseError):
            plan.newest_stage_release([])

    def test_reuse_keeps_version_and_records_new_commit(self) -> None:
        document = plan.reuse_manifest(
            previous_manifest(),
            commit=COMMIT,
            run_id="99",
            source_tag="stage-" + "b" * 12,
            expected_cert=CERT,
        )
        self.assertEqual(document["commit"], COMMIT)
        self.assertEqual(document["versionName"], "5.0.16")
        self.assertEqual(document["versionCode"], 40210)
        self.assertEqual(document["apkSha256"], "c" * 64)
        self.assertTrue(document["apkReused"])
        self.assertEqual(document["reusedFromTag"], "stage-" + "b" * 12)
        self.assertEqual(document["builtAtUtc"], "2026-12-01T00:00:00Z")

    def test_wrong_certificate_is_rejected(self) -> None:
        with self.assertRaises(plan.StageReleaseError):
            plan.reuse_manifest(
                previous_manifest(certSha256="d" * 64),
                commit=COMMIT,
                run_id="99",
                source_tag="stage-" + "b" * 12,
                expected_cert=CERT,
            )

    def test_apk_bytes_must_match_the_manifest(self) -> None:
        payload = b"apk!"
        digest = hashlib.sha256(payload).hexdigest()
        manifest = previous_manifest(apkSha256=digest, apkSize=len(payload))
        document = plan.reuse_manifest(
            manifest,
            commit=COMMIT,
            run_id="99",
            source_tag="stage-" + "b" * 12,
            expected_cert=CERT,
        )
        with tempfile.TemporaryDirectory() as tmp:
            apk = Path(tmp) / str(document["apkFile"])
            apk.write_bytes(payload)
            plan.assert_apk_matches(document, apk)
            apk.write_bytes(b"nope")
            with self.assertRaises(plan.StageReleaseError):
                plan.assert_apk_matches(document, apk)

    def test_same_release_rejects_a_different_apk(self) -> None:
        new_doc = plan.reuse_manifest(
            previous_manifest(),
            commit=COMMIT,
            run_id="99",
            source_tag="stage-" + "b" * 12,
            expected_cert=CERT,
        )
        plan.assert_same_release({**new_doc, "apkReused": False}, new_doc)
        with self.assertRaises(plan.StageReleaseError):
            plan.assert_same_release({**new_doc, "apkSha256": "e" * 64}, new_doc)


if __name__ == "__main__":
    unittest.main()
