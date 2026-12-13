#!/usr/bin/env python3
"""Validate CI/CD policy bindings for master checks and the stage deploy."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DISABLED_WORKFLOWS = (
    ".github/workflows/build-artifacts.yml",
    ".github/workflows/gitops-promote.yml",
    ".github/workflows/integration-ephemeral.yml",
    ".github/workflows/release.yml",
    ".github/workflows/supply-chain.yml",
)


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _on_block(text: str) -> str:
    lines = text.splitlines()
    start = next((index for index, line in enumerate(lines) if line.startswith("on:")), None)
    if start is None:
        return ""
    end = start + 1
    while end < len(lines) and not lines[end].startswith(("jobs:", "permissions:")):
        end += 1
    return "\n".join(lines[start:end])


def main() -> int:
    errors: list[str] = []
    policy = json.loads((ROOT / ".github/branch-protection-policy.json").read_text(encoding="utf-8"))
    ci = read(ROOT / ".github/workflows/ci.yml")
    stage = read(ROOT / ".github/workflows/stage.yml")
    integration = read(ROOT / ".github/workflows/integration.yml")

    branch = policy["protectedBranches"][0]
    if branch.get("pattern") != "master":
        errors.append("protected branch pattern must be master")
    for check in branch["requiredStatusChecks"]:
        if f"  {check}:" not in ci:
            errors.append(f"ci.yml missing required status check job: {check}")

    stage_deploy = policy.get("stageDeploy")
    if not isinstance(stage_deploy, dict):
        errors.append("branch policy missing stageDeploy")
    elif stage_deploy.get("branch") != "stage" or stage_deploy.get("workflow") != ".github/workflows/stage.yml":
        errors.append("stageDeploy must target branch stage and .github/workflows/stage.yml")
    if "productionPromotion" in policy:
        errors.append("productionPromotion is not the stage deploy path")

    for token in [
        "branches: [master]",
        "pip install --require-hashes -r tools/requirements.lock",
        "validate_ci_policy.py",
        "tools/test_stage_release_plan.py",
        "git diff --exit-code",
    ]:
        if token not in ci:
            errors.append(f"ci.yml missing control: {token}")
    for relative in DISABLED_WORKFLOWS:
        path = ROOT / relative
        if not path.is_file():
            errors.append(f"disabled workflow missing: {relative}")
            continue
        if Path(relative).name in ci:
            errors.append(f"ci.yml still calls disabled workflow {relative}")
        text = read(path)
        if "# status: disabled" not in text or "if: false" not in text:
            errors.append(f"disabled workflow is not switched off: {relative}")
        on_block = _on_block(text)
        for trigger in ("pull_request:", "workflow_call:", "push:"):
            if trigger in on_block:
                errors.append(f"disabled workflow still triggers on {trigger} {relative}")

    for token in [
        "branches: [stage]",
        "tools/stage_release_plan.py",
        "server_stack",
        "reuse-manifest",
        "FIBONAI_CERT_SHA256",
        "flutter build apk --release",
        "--prerelease",
    ]:
        if token not in stage:
            errors.append(f"stage workflow missing control: {token}")

    for token in ["compose", "stripe_reconciliation", "privacy_deletion"]:
        if token not in integration:
            errors.append(f"integration workflow missing check: {token}")

    if not (ROOT / "deploy/gitops/promotion/canary-stages.yaml").is_file():
        errors.append("missing GitOps canary stage definition")
    if not (ROOT / "deploy/gitops/rollback/previous-release.json").is_file():
        errors.append("missing GitOps rollback manifest")

    for dockerfile in (ROOT / "src/backend/services").glob("*/Dockerfile"):
        if ":latest" in dockerfile.read_text(encoding="utf-8"):
            errors.append(f"mutable latest tag in {dockerfile.relative_to(ROOT)}")

    if "/.github/" not in read(ROOT / ".github/CODEOWNERS"):
        errors.append("CODEOWNERS must cover .github/")

    if ":latest" in ci or ":latest" in stage:
        errors.append("workflow uses mutable latest image tag")

    result = {
        "status": "passed" if not errors else "failed",
        "requiredChecks": branch["requiredStatusChecks"],
        "errors": errors,
    }
    print(json.dumps(result, indent=2))
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
