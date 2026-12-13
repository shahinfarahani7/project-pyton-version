#!/usr/bin/env python3
"""Choose a stage release: rebuild the worker APK, or reuse the previous one.

A push to stage rebuilds the signed APK when the worker app or this workflow
changed. Backend, portal, shared, DSL, and compose changes publish a new
stage prerelease that keeps the previous APK bytes and versionCode so the
server can fast-forward and rebuild services without a phone update.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

WORKER_PREFIXES = ("src/apps/worker/",)
WORKER_EXACT = {".github/workflows/stage.yml"}
SERVER_PREFIXES = (
    "src/backend/",
    "src/shared/",
    "src/apps/shared/",
    "src/apps/customer-portal/",
    "src/apps/operations-portal/",
    "dsl/",
    "generated/typescript/",
)
SERVER_EXACT = {
    "compose.yaml",
    "compose.backend.yaml",
    "compose.portals.yaml",
    "package.json",
    "package-lock.json",
}
STAGE_TAG = re.compile(r"^stage-[0-9a-fA-F]{12}$")
COMMIT_RE = re.compile(r"^[0-9a-fA-F]{40}$")
APK_NAME_RE = re.compile(r"^FibonAi-[0-9A-Za-z._-]+-[0-9]+\.apk$")
VERSION_RE = re.compile(r"^[0-9A-Za-z._+-]+$")
HEX64 = re.compile(r"^[0-9a-fA-F]{64}$")
MAX_VERSION_CODE = 2147483647


class StageReleaseError(Exception):
    """The stage release inputs cannot be published."""


def classify_paths(paths: list[str]) -> dict[str, bool]:
    worker = False
    server = False
    for raw in paths:
        path = raw.strip().replace("\\", "/")
        if not path:
            continue
        if path in WORKER_EXACT or path.startswith(WORKER_PREFIXES):
            worker = True
        if path in SERVER_EXACT or path.startswith(SERVER_PREFIXES):
            server = True
    return {"worker_app": worker, "server_stack": server}


def write_github_output(path: Path, flags: dict[str, bool]) -> None:
    lines = (
        f"worker_app={'true' if flags['worker_app'] else 'false'}\n"
        f"server_stack={'true' if flags['server_stack'] else 'false'}\n"
    )
    with path.open("a", encoding="utf-8") as handle:
        handle.write(lines)


def newest_stage_release(releases: list[object]) -> dict[str, object]:
    if not isinstance(releases, list):
        raise StageReleaseError("release list must be a JSON array")
    chosen: dict[str, object] | None = None
    chosen_stamp = ""
    for item in releases:
        if not isinstance(item, dict) or item.get("isPrerelease") is not True:
            continue
        tag = item.get("tagName")
        stamp = item.get("createdAt")
        if not isinstance(tag, str) or STAGE_TAG.fullmatch(tag) is None:
            continue
        if not isinstance(stamp, str):
            continue
        if chosen is None or stamp > chosen_stamp or (stamp == chosen_stamp and tag > str(chosen["tagName"])):
            chosen = item
            chosen_stamp = stamp
    if chosen is None:
        raise StageReleaseError(
            "No stage-* prerelease exists yet. A server update needs a previously published APK. "
            "Push a worker-app change or run stage-release manually to build one."
        )
    return chosen


def _hex64(value: object, field: str) -> str:
    if not isinstance(value, str) or HEX64.fullmatch(value) is None:
        raise StageReleaseError(f"{field} must be 64 hex characters")
    return value.lower()


def apk_filename(manifest: dict[str, object]) -> str:
    name = manifest.get("apkFile")
    if not isinstance(name, str) or APK_NAME_RE.fullmatch(name) is None:
        raise StageReleaseError("apkFile does not match FibonAi-<version>-<code>.apk")
    return name


def reuse_manifest(
    previous: dict[str, object],
    *,
    commit: str,
    run_id: str,
    source_tag: str,
    expected_cert: str,
) -> dict[str, object]:
    if COMMIT_RE.fullmatch(commit) is None:
        raise StageReleaseError("commit must be 40 hex characters")
    if not run_id.isdigit() or int(run_id) < 1:
        raise StageReleaseError("run id must be a positive integer string")
    if STAGE_TAG.fullmatch(source_tag) is None:
        raise StageReleaseError("source tag must be stage- plus 12 hex characters")
    expected = _hex64(expected_cert, "expected cert")
    version_name = previous.get("versionName")
    if (
        not isinstance(version_name, str)
        or not version_name
        or VERSION_RE.fullmatch(version_name) is None
        or len(version_name) > 32
    ):
        raise StageReleaseError("versionName is missing or unsafe")
    version_code = previous.get("versionCode")
    if type(version_code) is not int or not 0 < version_code <= MAX_VERSION_CODE:
        raise StageReleaseError("versionCode must be an int from 1 to 2147483647")
    apk_file = apk_filename(previous)
    apk_sha = _hex64(previous.get("apkSha256"), "apkSha256")
    cert = _hex64(previous.get("certSha256"), "certSha256")
    if cert != expected:
        raise StageReleaseError("previous APK certificate does not match the pinned stage certificate")
    apk_size = previous.get("apkSize")
    if type(apk_size) is not int or apk_size <= 0:
        raise StageReleaseError("apkSize must be a positive int")
    document: dict[str, object] = {
        "commit": commit.lower(),
        "versionName": version_name,
        "versionCode": version_code,
        "apkFile": apk_file,
        "apkSha256": apk_sha,
        "apkSize": apk_size,
        "certSha256": cert,
        "runId": run_id,
        "apkReused": True,
        "reusedFromTag": source_tag,
    }
    built_at = previous.get("builtAtUtc")
    if isinstance(built_at, str) and built_at:
        document["builtAtUtc"] = built_at
    return document


def assert_apk_matches(manifest: dict[str, object], apk_path: Path) -> None:
    if apk_path.name != manifest["apkFile"]:
        raise StageReleaseError("APK file name does not match apkFile")
    data = apk_path.read_bytes()
    if not data:
        raise StageReleaseError("APK is empty")
    if len(data) != manifest["apkSize"]:
        raise StageReleaseError(
            f"APK size {len(data)} does not match stage-release.json {manifest['apkSize']}"
        )
    digest = hashlib.sha256(data).hexdigest()
    if digest != manifest["apkSha256"]:
        raise StageReleaseError("APK sha256 does not match stage-release.json")


def assert_same_release(existing: dict[str, object], new_doc: dict[str, object]) -> None:
    existing_commit = existing.get("commit")
    if not isinstance(existing_commit, str) or existing_commit.lower() != new_doc["commit"]:
        raise StageReleaseError("existing stage-release.json commit does not match this commit")
    existing_sha = existing.get("apkSha256")
    if not isinstance(existing_sha, str) or existing_sha.lower() != new_doc["apkSha256"]:
        raise StageReleaseError("Refusing to replace the release: existing apkSha256 differs from this APK")


def _load_json(path: Path) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise StageReleaseError(f"{path.name} is not JSON: {exc}") from exc


def _require_object(value: object, label: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise StageReleaseError(f"{label} must be an object")
    return value


def _write_manifest(path: Path, document: dict[str, object]) -> None:
    path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")


def _fail(exc: StageReleaseError) -> int:
    print(str(exc), file=sys.stderr)
    return 1


def cmd_classify(args: argparse.Namespace) -> int:
    paths = [line.rstrip("\n") for line in sys.stdin]
    flags = classify_paths(paths)
    if args.github_output:
        write_github_output(Path(args.github_output), flags)
    worker = "true" if flags["worker_app"] else "false"
    server = "true" if flags["server_stack"] else "false"
    print(f"changed {len([path for path in paths if path.strip()])} paths; worker_app={worker} server_stack={server}")
    shown = [path.strip() for path in paths if path.strip()]
    if shown:
        print("\n".join(shown[:40]))
    return 0


def cmd_select_release(args: argparse.Namespace) -> int:
    try:
        payload = _load_json(Path(args.releases))
        if not isinstance(payload, list):
            raise StageReleaseError("release list must be a JSON array")
        chosen = newest_stage_release(payload)
    except StageReleaseError as exc:
        return _fail(exc)
    print(chosen["tagName"])
    return 0


def cmd_apk_name(args: argparse.Namespace) -> int:
    try:
        manifest = _require_object(_load_json(Path(args.manifest)), "stage-release.json")
        print(apk_filename(manifest))
    except StageReleaseError as exc:
        return _fail(exc)
    return 0


def cmd_reuse_manifest(args: argparse.Namespace) -> int:
    try:
        previous = _require_object(_load_json(Path(args.previous)), "stage-release.json")
        document = reuse_manifest(
            previous,
            commit=args.commit,
            run_id=args.run_id,
            source_tag=args.source_tag,
            expected_cert=args.expected_cert,
        )
        assert_apk_matches(document, Path(args.apk))
        _write_manifest(Path(args.output), document)
    except StageReleaseError as exc:
        return _fail(exc)
    return 0


def cmd_same_release(args: argparse.Namespace) -> int:
    try:
        existing = _require_object(_load_json(Path(args.existing)), "existing stage-release.json")
        new_doc = _require_object(_load_json(Path(args.new)), "new stage-release.json")
        assert_same_release(existing, new_doc)
    except StageReleaseError as exc:
        return _fail(exc)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Plan a stage prerelease from changed paths")
    commands = parser.add_subparsers(dest="command", required=True)

    classify = commands.add_parser("classify")
    classify.add_argument("--github-output")
    classify.set_defaults(func=cmd_classify)

    select = commands.add_parser("select-release")
    select.add_argument("--releases", required=True)
    select.set_defaults(func=cmd_select_release)

    apk_name = commands.add_parser("apk-name")
    apk_name.add_argument("--manifest", required=True)
    apk_name.set_defaults(func=cmd_apk_name)

    reuse = commands.add_parser("reuse-manifest")
    reuse.add_argument("--previous", required=True)
    reuse.add_argument("--apk", required=True)
    reuse.add_argument("--commit", required=True)
    reuse.add_argument("--run-id", required=True)
    reuse.add_argument("--source-tag", required=True)
    reuse.add_argument("--expected-cert", required=True)
    reuse.add_argument("--output", required=True)
    reuse.set_defaults(func=cmd_reuse_manifest)

    same = commands.add_parser("same-release")
    same.add_argument("--existing", required=True)
    same.add_argument("--new", required=True)
    same.set_defaults(func=cmd_same_release)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
