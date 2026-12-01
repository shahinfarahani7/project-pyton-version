# Portals, domains and reverse proxy

> **Status:** IMPLEMENTED_DEV_ONLY. Docker Compose with nginx containers. The GA1 target (AWS EKS, Helm) is described in `deploy/` and is not what serves these domains today.
> **Owner files:** `src/apps/customer-portal/nginx.conf`, `src/apps/operations-portal/nginx.conf`, `src/apps/marketing-site/src/config/env.js`, `src/apps/marketing-site/.env.example`, `compose.portals.yaml`, `compose.backend.yaml`.

## Public URLs

| Surface | URL | Source |
| --- | --- | --- |
| Customer portal | `https://app.fibonai.app` | marketing `VITE_PORTAL_URL` default since `92f0c50` (was `http://171.22.26.64:3000`) |
| Worker gateway (APK download, `/worker-app/release`) | `https://fibonai.app/worker` | marketing `VITE_WORKER_GATEWAY_URL` |
| Operations portal | own domain, served by the operations-portal nginx | `src/apps/operations-portal/nginx.conf` |

## Proxy rules

| nginx | Path | Upstream |
| --- | --- | --- |
| customer-portal | `/auth/`, `/v1/` | `api-gateway:8080` |
| operations-portal | `/internal/` | `operations:8080` |
| operations-portal | `/auth/` | `api-gateway:8080` (admin sign-in uses the same `/auth` endpoints; CSP allows same origin only) |

Both configs use `resolver 127.0.0.11 valid=10s` with a variable upstream, so a recreated backend container is found at its new IP without restarting nginx.

## Invariants

- Portals call the backend through their own origin only (same-origin cookies and CSP).
- Do not hard-code raw IP addresses in public links.
- Worker download rules (`Content-Length`, `FibonAi.apk`, `NO_PROXY=*`) are in [.cursor/rules/worker-app-update.mdc](../../.cursor/rules/worker-app-update.mdc).

## Known conflicts

C-01: the backend behind these public domains runs with `EDGEMINT_ENVIRONMENT=development` (hard-coded in `compose.backend.yaml`). See [CONFLICTS.md](CONFLICTS.md).

## Sync log

| Date | Commit | Change | Checks |
| --- | --- | --- | --- |
| 2026-12-01 | `92f0c50` | Page created from code | Documentation only; no checks needed. |
