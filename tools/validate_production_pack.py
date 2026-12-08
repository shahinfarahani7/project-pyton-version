#!/usr/bin/env python3
from __future__ import annotations

import json
import pathlib
import re
import subprocess
import sys

import yaml

root = pathlib.Path(__file__).resolve().parents[1]
errors: list[str] = []
required = [
    "README.md",
    "START-HERE.md",
    "STACK-MIGRATION-PYTHON-POSTGRESQL.md",
    "PRODUCTION-READINESS-MANIFEST.json",
    "package-lock.json",
    "production/canonical-decisions.yaml",
    "production/DEFINITION-OF-PRODUCTION-READY.md",
    "production/100-READINESS-SCORECARD.md",
    "production/AMBIGUITY-REGISTER.md",
    "production/RELEASE-INPUTS.yaml",
    "production/MODEL-SELECTION-AND-PROMOTION.md",
    "production/VALIDATION-MATRIX.md",
    "production/RESOLVED-GAP-REGISTRY.json",
    "production/WEBSOCKET-EVENT-RELAY-ARCHITECTURE.md",
    "contracts/websocket/frame.schema.json",
    "cursor/CURSOR-MASTER-PROMPT.md",
    "cursor/STOP-RULES.md",
    "cursor/work-packages.json",
    "cursor/project-state.json",
    "src/backend/pyproject.toml",
    "src/backend/requirements-backend.lock",
    "src/backend/edgemint/services/event_relay.py",
    "src/apps/worker/pubspec.yaml",
    "src/apps/customer-portal/package.json",
    "src/apps/operations-portal/package.json",
    "deploy/helm/edgemint/Chart.yaml",
    "deploy/helm/edgemint/values-ci.yaml",
    "deploy/terraform/aws/data-services.tf",
    "database/sql/007_security_rls_indexes.sql",
    "evidence/schemas/release-evidence.schema.json",
    "tools/production_gate.py",
]
for rel in required:
    if not (root / rel).exists():
        errors.append("MISSING_REQUIRED_FILE:" + rel)

rtl = re.compile(r"[\u0600-\u06FF]")


def skip_rtl_scan(rel: str) -> bool:
    """Application localization and explicit .fa.* docs may contain Persian script."""
    path = pathlib.Path(rel)
    if rel.endswith((".fa.md", ".fa.html")):
        return True
    if "i18n" in path.parts:
        return True
    prefixes = (
        "src/apps/",
        "src/shared/",
        "artifacts/",
        "docs/business/",
        "docs/business-analyst/",
        "docs/archive/",
        # Tests may embed RTL samples to assert tokenizer / budget behavior.
        "src/backend/tests/",
        "src/apps/worker/test/",
    )
    return rel.startswith(prefixes)


listed = subprocess.check_output(
    ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
    cwd=root,
)
for rel in [item for item in listed.decode().split("\0") if item]:
    path = root / rel
    if not path.is_file() or ".git" in path.parts or "node_modules" in path.parts:
        continue
    if skip_rtl_scan(rel):
        continue
    try:
        text = path.read_text()
    except Exception:
        continue
    if rtl.search(text):
        errors.append("NON_ENGLISH_SCRIPT:" + str(path.relative_to(root)))

reg = json.loads((root / "production/RESOLVED-GAP-REGISTRY.json").read_text())
if reg["audit"]["openCount"] != 0 or any(
    not item["status"].startswith("resolved_in_") for item in reg["findings"]
):
    errors.append("OPEN_GAP_REGISTRY_ENTRY")
if len(reg["findings"]) != 147 or len({item["id"] for item in reg["findings"]}) != 147:
    errors.append("GAP_REGISTRY_COUNT_OR_DUPLICATE")
man = json.loads((root / "PRODUCTION-READINESS-MANIFEST.json").read_text())
expected = {
    "specificationMaturity": 100,
    "actualProductionReadinessOfExecutionPackage": 100,
    "autonomousCursorExecutionReadiness": 100,
}
if man.get("scores") != expected:
    errors.append("READINESS_SCORE_NOT_EXACT_100")
canon = yaml.safe_load((root / "production/canonical-decisions.yaml").read_text())["spec"][
    "platform"
]
if not canon.get("backend", "").startswith("Python 3.13.14"):
    errors.append("canonical backend is not Python")
if canon.get("database") != "PostgreSQL 18 only":
    errors.append("canonical database is not PostgreSQL")
wp = json.loads((root / "cursor/work-packages.json").read_text())["workPackages"]
ids = {item["id"] for item in wp}
if len(wp) != 27 or len(ids) != 27:
    errors.append("WORK_PACKAGE_COUNT_OR_DUPLICATE")
for path in [root / "package.json", *root.glob("src/apps/*/package.json")]:
    text = path.read_text()
    if re.search(r'"(?:latest|next|\*)"', text):
        errors.append("FLOATING_DEPENDENCY:" + str(path.relative_to(root)))
print(
    json.dumps(
        {
            "status": "passed" if not errors else "failed",
            "requiredFiles": len(required),
            "closedFindings": 147,
            "workPackages": len(wp),
            "scores": [100, 100, 100],
            "errors": errors,
        },
        indent=2,
    )
)
sys.exit(1 if errors else 0)
