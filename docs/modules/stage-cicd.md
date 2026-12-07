# Stage CI/CD (master to stage to fibonai.app)

> **Status:** IMPLEMENTED_DEV_ONLY. Workflow and server agent are in the repository; the first promotion runs once the GitHub secrets below exist.
> **Owner files:** `.github/workflows/stage.yml`, `deploy/stage/edgemint-stage-agent.sh`, `deploy/stage/edgemint-stage-agent.service`, `deploy/stage/edgemint-stage-agent.timer`, `deploy/stage/stage-agent.env.example`.

## Flow

1. Open a pull request from `master` into `stage` on GitHub and merge it.
2. `stage-release` (`.github/workflows/stage.yml`) runs on the push to `stage`: worker `flutter analyze` and `flutter test`, then a signed release APK (`--build-number` = 40200 + run number), then a prerelease `stage-<12-char sha>` with `FibonAi-<name>-<code>.apk` and `stage-release.json`.
3. On the server, `edgemint-stage-agent.timer` runs the agent every 2 minutes. When the newest `stage-*` release has a commit that is not yet deployed, it fast-forwards `/opt/edgemint` to that commit, rebuilds and restarts the app services, waits for health, publishes the APK through `/worker/worker-app/release`, checks `NO_PROXY=*` on `worker-gateway`, and records the commit in `/var/lib/edgemint-stage/deployed`.

The APK is built on GitHub because the server has 2 GB RAM and `pub.dev` answers 403 there. The server only needs outbound access to `api.github.com` and release downloads.

## APK signing

Every APK must carry certificate SHA-256 `83da58af77fd8b08bc59ce6f49f3547c64921ae4aef2e3eedda91718277247c5`, or phones refuse the update. It is checked four times; any mismatch stops the run before a release exists or before the server publishes:

1. Workflow: the decoded keystore's file SHA-256 must equal `vars.FIBONAI_APP_KEYSTORE_SHA256`, and `keytool` must report the pinned certificate. Missing secrets fail the job; the runner's own debug keystore is never used.
2. Gradle: `verifyReleaseSigningCertificate` (`src/apps/worker/android/app/build.gradle.kts`).
3. Workflow: `apksigner verify --print-certs` on the built APK, exactly one signer.
4. Server agent: reads the signer certificate from the downloaded APK (v1 PKCS#7 or the v2/v3 signing block) and compares it with `EXPECTED_CERT_SHA256`.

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

Settings > Actions > General > Workflow permissions: read and write (the `release` job creates releases).

Settings > Branches: protect `stage` (require a pull request; require the `worker-tests`, `apk` and `release` checks of `stage-release` once they have run once).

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
- Database migrations are not applied by the agent; apply them before promoting a change that needs one.
