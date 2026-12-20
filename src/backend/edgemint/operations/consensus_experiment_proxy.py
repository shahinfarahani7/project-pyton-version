"""Operations service client for the consensus experiment that runs inside api-gateway.

The runner needs the portal task state and FIBON store of the api-gateway process, so the admin
endpoints forward to it. An error from the runner keeps its code and status.
"""

from __future__ import annotations

import os
from typing import Any

import httpx

from edgemint.operations.errors import OperationsServiceError

_API_GATEWAY = os.environ.get("EDGEMINT_API_GATEWAY_URL", "http://api-gateway:8080").rstrip("/")
_BASE = "/internal/dev/consensus-experiment"
_TIMEOUT = httpx.Timeout(30.0, connect=5.0)  # start can grant credit and create the first tasks


async def call_experiment(
    method: str, path: str, *, json: dict[str, Any] | None = None, params: dict[str, Any] | None = None
) -> dict[str, Any]:
    url = f"{_API_GATEWAY}{_BASE}{path}"
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT, trust_env=False) as client:
            response = await client.request(method, url, json=json, params=params)
    except httpx.HTTPError as exc:
        raise OperationsServiceError(
            code="UPSTREAM_UNAVAILABLE", status=503, title="Upstream service unavailable", detail="api-gateway"
        ) from exc
    if response.status_code >= 400:
        code, detail = "EXPERIMENT_REQUEST_FAILED", None
        try:
            body = response.json()
        except ValueError:
            body = {}
        problem = body.get("detail") if isinstance(body, dict) else None
        if isinstance(problem, dict):
            code = str(problem.get("code") or code)
            detail = str(problem.get("detail") or "") or None
        elif isinstance(problem, str):
            code = problem
        raise OperationsServiceError(
            code=code, status=response.status_code, title="Consensus experiment request rejected", detail=detail
        )
    try:
        body = response.json()
    except ValueError as exc:
        raise OperationsServiceError(
            code="UPSTREAM_UNAVAILABLE", status=503, title="Upstream service unavailable", detail="api-gateway"
        ) from exc
    if not isinstance(body, dict):
        raise OperationsServiceError(
            code="UPSTREAM_UNAVAILABLE", status=503, title="Upstream service unavailable", detail="api-gateway"
        )
    return body
