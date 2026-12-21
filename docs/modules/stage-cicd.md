# Stage CI/CD (master to stage to fibonai.app)

> **Status:** IMPLEMENTED_PRODUCTION path for stage deploys. Workflow and server agent are in the repository.
> **Owner files:** `.github/workflows/stage.yml`, `deploy/stage/edgemint-stage-agent.sh`, `deploy/stage/edgemint-stage-agent.service`, `deploy/stage/edgemint-stage-agent.timer`, `deploy/stage/stage-agent.env.example`.

## Flow

1. Open a pull request from `master` into `stage` on GitHub and merge it (or push to `stage`).
2. `stage-release` (`.github/workflows/stage.yml`) always runs a `changes` job. Nested files under `src/apps/worker/` and edits to `.github/workflows/stage.yml` build a new signed APK. **Run workflow** (`workflow_dispatch`) also builds a new APK.
3. Changes under `src/backend/`, `src/shared/`, `src/apps/shared/`, `src/apps/customer-portal/`, `src/apps/operations-portal/`, `dsl/`, `generated/typescript/`, the root `package.json` / `package-lock.json`, or `compose.yaml` / `compose.backend.yaml` / `compose.portals.yaml` do not rebuild the APK. They publish a prerelease `stage-<12-char sha>` that reuses the previous APK bytes, `versionName`, and `versionCode`, and records the new commit. The server then fast-forwards and rebuilds services. Phones do not see a new app version.
4. Docs and other paths publish nothing. The server stays on the last release. If no `stage-*` APK exists yet, the reuse job fails until a worker build or a manual run publishes one.
5. When an APK build runs: worker `flutter analyze` / `flutter test`, then a signed release APK, then a prerelease `stage-<12-char sha>` with `FibonAi-<name>-<code>.apk` and `stage-release.json`.
6. On the server, `edgemint-stage-agent.timer` runs the agent every 2 minutes. It takes the newest acceptable `stage-*` prerelease (see the signing checks below). When that commit is not yet deployed, it fast-forwards `/opt/edgemint` to that commit, rebuilds and restarts the app services, waits for health, publishes the APK through `/worker/worker-app/release` only when `versionCode` is higher, checks `NO_PROXY=*` on `worker-gateway`, and records the commit in `/var/lib/edgemint-stage/deployed`.

The APK is built on GitHub because the server has 2 GB RAM and `pub.dev` answers 403 there. The server only needs outbound access to `api.github.com` and release downloads.

`build-artifacts.yml`, `gitops-promote.yml`, `integration-ephemeral.yml`, `release.yml`, and `supply-chain.yml` stay in the repository with `# status: disabled` and `if: false`. They are not part of this path.

## Versioning

Deployed identity is the stage prerelease / `stage-release.json`, not `src/apps/worker/pubspec.yaml` (`version: …+…` there is a local fallback only and is not auto-committed by CI).

On every APK build:

- `versionName`: patch of the newest `stage-*` prerelease’s `versionName`, or of the pubspec name if none exists (`5.0.15` → `5.0.16`). Must be `X.Y.Z`.
- `versionCode`: `40200 + GITHUB_RUN_NUMBER`. The job fails if that code is not greater than the last stage release’s `versionCode`.

Both are passed to `flutter build apk --build-name` / `--build-number` and written into `stage-release.json`. Phones update only when `versionCode` increases.

A server-stack release that reuses the APK copies those same `versionName` and `versionCode` values. It does not bump them.

## APK signing

Every APK must carry certificate SHA-256 `83da58af77fd8b08bc59ce6f49f3547c64921ae4aef2e3eedda91718277247c5`, or phones refuse the update. These checks stop the run before a release exists or before the server publishes:

1. Workflow: the decoded keystore's file SHA-256 must equal `vars.FIBONAI_APP_KEYSTORE_SHA256`, and `keytool` must report the pinned certificate. Missing secrets fail the job; the runner's own debug keystore is never used.
2. Gradle: `verifyReleaseSigningCertificate` (`src/apps/worker/android/app/build.gradle.kts`).
3. Workflow: `apksigner verify --print-certs` on the built APK (exactly one signer), then `aapt2` checks package `io.edgemint.edgemint_worker` and `versionCode`.
4. Workflow release job: if `stage-<12-char sha>` already exists, download its `stage-release.json` with `gh` and compare `apkSha256`. A different hash fails the job. The same hash succeeds and uploads nothing. The job does not pass `--clobber`.
5. Server agent, before any checkout or compose change:
   - Only a prerelease whose `author.login` is `EXPECTED_RELEASE_AUTHOR` (default `github-actions[bot]`) is eligible. The tag's 12-character prefix must match `commit` in `stage-release.json`, and that commit must be an ancestor of `origin/stage` after `git fetch` (`git merge-base --is-ancestor`). Other `stage-*` releases are logged and skipped. The newest release that passes is used.
   - The signer certificate is read from the APK. A v2 or v3 signing block must contain exactly one signer, and that signer's first certificate must be `EXPECTED_CERT_SHA256` (checked for every present v2/v3 block). v1 PKCS#7 is used only when no v2/v3 block exists.
   - Binary `AndroidManifest.xml` must report package `EXPECTED_PACKAGE_NAME` (default `io.edgemint.edgemint_worker`, the `applicationId` in `app/build.gradle.kts`) and the same `versionCode` and `versionName` as `stage-release.json`. The JSON `versionCode` alone is not published.

The server has no JVM, so it does not cryptographically verify the APK signature. It checks the embedded certificate bytes, the manifest, and that GitHub attributes the release to the workflow bot for a commit on `stage`. CI `apksigner` is what verifies the signature. Residual risk: a `stage-*` prerelease created by `github-actions[bot]` for a commit reachable from `origin/stage` can still carry an APK whose signing block embeds the pinned certificate without a valid signature, and the server would publish it.

If that commit is already recorded in `/var/lib/edgemint-stage/deployed` and the APK has the same `versionCode` as the published one but a different sha256, the agent logs a warning and exits without publishing the APK or deploying again.

The keystore is never committed (the repository is public), never printed, and is deleted at the end of the job.

## One-time GitHub setup

Settings > Secrets and variables > Actions:

| Kind | Name | Value |
| --- | --- | --- |
| Secret | `FIBONAI_APP_KEYSTORE_B64` | `base64 -w0 ~/.local/share/fibonai-signing/fibonai-app.keystore` |
| Secret | `FIBONAI_APP_STORE_PASSWORD` | keystore password |
| Secret | `FIBONAI_APP_KEY_ALIAS` | `androiddebugkey` |
| Secret | `FIBONAI_APP_KEY_PASSWORD` | key password |
| Variable | `FIBONAI_APP_KEYSTORE_SHA256` | `d8f313fd23247bb85f996459dc8f0d48e741ca04c17f8ae3f97d8a7be9d0cfaf` |

Settings > Actions > General > Workflow permissions: read and write (the `release` and `reuse-release` jobs create releases).

Settings > Branches: protect `stage` and require a pull request. Leave `worker-tests`, `apk`, `release`, and `reuse-release` off the required-check list. Those jobs are skipped when that path did not change, and GitHub treats a skipped required check as not successful.

## Server

Installed files: `/opt/edgemint-deploy/edgemint-stage-agent.sh`, `/etc/systemd/system/edgemint-stage-agent.{service,timer}`, optional `/etc/edgemint/stage-agent.env` (see `stage-agent.env.example`; set `GITHUB_TOKEN` to a read-only token if the 60 requests/hour anonymous limit is reached).

```bash
systemctl list-timers edgemint-stage-agent.timer
journalctl -u edgemint-stage-agent.service -n 100
/opt/edgemint-deploy/edgemint-stage-agent.sh --dry-run   # resolve and verify, change nothing
/opt/edgemint-deploy/edgemint-stage-agent.sh --force     # redeploy the newest stage release
cat /var/lib/edgemint-stage/deployed /var/lib/edgemint-stage/history.log
```

The checkout only moves by `git merge --ff-only`; local edits in `/opt/edgemint` stay. `edge`, `mailer`, `mailpit`, `minio`, `postgresql*` and `webmail` are never rebuilt or restarted by the agent.

## Rollback

- Backend: the image IDs before each deploy are in `/var/lib/edgemint-stage/previous-images-<UTC>.txt`; retag and `compose up -d --no-build --no-deps <service>` by hand.
- APK: `server.env.before-stage-<sha>` next to `server.env` holds the previous release settings; copy it back and recreate `worker-registry`. Phones never downgrade, so prefer publishing a fixed build through `stage`.
- A failed run writes no deployed commit, so the next timer run retries the same release.

## Rules

- Publish APKs only through `stage`. A hand-built APK with a higher `versionCode` would stop CI builds from updating phones.
- The agent applies pending files in `database/sql` with `tools/run_postgresql_migrations.sh` after the checkout is at the release commit and before the new services start. After that it checks every SQL file is recorded in `schema_migrations`. A migration failure or a missing ledger row stops the deploy and does not record the commit as deployed. An already-deployed commit still applies any migration that is missing from `schema_migrations`. The installed copy is `/opt/edgemint-deploy/edgemint-stage-agent.sh`; a deploy of the app checkout does not replace that installed file by itself.
