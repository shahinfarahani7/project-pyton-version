# Signed chunked model package delivery (Gemma 4 E4B)

> **Status:** IMPLEMENTED_DEV_ONLY (P9-PKG-A to P9-PKG-I). Deterministic Dart and JVM tests pass, the full 55-chunk reference package is rebuilt byte-exact on a Linux host with the app's own decoder, and debug and release APKs build with a 16 KB-aligned decoder. Disabled unless the build sets the two defines. The production key is compiled in, the v1 package is published at `https://fibonai.app/model-packages/gemma-4-e4b-it/v1/` and worker app 5.0.15 (40115) is built with it; no phone has installed the model from the package yet (P9-PKG-H).
> **Owner files:** worker `src/apps/worker/lib/models/model_package_manifest.dart`, `lib/config/model_package_config.dart`, `lib/runtime/model_package_signature.dart`, `lib/runtime/model_package_state.dart`, `lib/runtime/model_package_checkpoint.dart`, `lib/runtime/model_package_installer.dart`, `lib/runtime/resumable_model_download.dart` (`ResumableTransferPolicy.packageChunk`), `lib/runtime/worker_model_installer.dart` (`installFromPackage`), `lib/platform/model_package_native.dart`, `lib/worker_app_controller.dart` (`downloadGemmaModel`, `_installFromPackage`), `lib/ui/tabs/worker_models_tab.dart`; Android `src/apps/worker/android/app/src/main/kotlin/io/edgemint/edgemint_worker/ModelPackagePlugin.kt`, `ZstdChunkDecoder.kt`, `NativeZstd.kt`, `DurableFiles.kt`, `src/apps/worker/android/app/src/main/cpp/`.

## What it does

Delivers the same model the catalog already pins (`gemma-4-E4B-it.litertlm`, 3,659,530,240 bytes, SHA-256 `0b2a8980…52e0`) as 55 independent zstd frames (level 22, 64 MiB chunks, window 16 MiB, 3,076,471,470 bytes compressed) from a static HTTPS origin. It saves about 583 MB per install and never needs the compressed package and the extracted model on disk at the same time.

## Flow

1. `downloadGemmaModel` resolves `ModelPackageConfig.fromEnvironment()`. Disabled: the single-file download runs exactly as before. Enabled but misconfigured: a configuration failure, never a fallback. A task never starts a package install (`triggeredByTask`; architecture §53).
2. `WorkerModelInstaller.installFromPackage` runs inside `ArtifactInstallCoordinator`, starts the existing `model.download` foreground service and hands off to `ModelPackageInstaller`.
3. If an activation was interrupted, it is completed from the durable activation record (no network).
4. If the active model file is the catalog model (recorded full hash with unchanged size and modification time, or one fresh hash), it is registered and nothing is downloaded. A file that is not the catalog model is removed only while the runtime does not hold it.
5. `manifest.json` (at most 512 KiB) and `manifest.sig` (exactly 64 bytes) are fetched over https without redirects. Ed25519 is verified over the exact bytes with a compiled key list; then strict parsing (duplicate member names rejected), catalog identity binding and the version policy.
6. Per chunk: download with Range/ETag resume and an incremental hash, check size and SHA-256, truncate the temporary model to the committed offset, decode natively into it at the chunk offset (fixed 128 KiB / 1 MiB direct buffers, window limit 24, exact frame end, no trailing or extra frames, exact size, incremental SHA-256, `fsync`), write the checkpoint durably, then delete the compressed chunk. Free space is checked before each chunk.
7. Full-file SHA-256 against the catalog. If it fails, every chunk region is checked and damaged ones are reinstalled once; a second failure deletes the temporary files and blocks activation.
8. Activation: refuse while the runtime holds a model, write `activating`, atomic rename into `app_flutter/gemma-4-E4B-it.litertlm` with both directories synced, register through the existing FlutterGemma path, raise the anti-rollback floor, write `activated` with size and modification time, delete the package directory. Readiness then follows the existing `_verifyAndMarkModelReady`; the runtime still loads lazily at the first assignment.

## Files on the phone

| Path | Content | Backup |
| --- | --- | --- |
| `app_flutter/gemma-4-E4B-it.litertlm` | active model (unchanged location) | excluded |
| `app_flutter/model-packages/gemma-4-e4b-it/v<N>/` | `model.installing`, `checkpoint.json`, at most one chunk in `chunks/` | excluded |
| `files/model-package-state/gemma-4-e4b-it.versions.json` | anti-rollback floor and version→manifest bindings | excluded |
| `files/model-package-state/gemma-4-e4b-it.activation.json` | activation transaction and verified-model record | excluded |

Rules in `android/app/src/main/res/xml/data_extraction_rules.xml` and `backup_rules.xml` exclude only these paths (and the legacy `app_flutter/resumable-models/`); other app data keeps the default behaviour.

## Invariants

- The catalog is the only identity authority. A package version is a delivery revision: a higher version cannot authorize different bytes.
- A package version is immutable. The first authenticated manifest of a version is bound to it before any download; a different manifest under that version is rejected. Only an activation raises the floor, so failed installs can always be retried with the same package.
- Security, integrity, storage and activation failures are typed (`ModelPackageException`) and never fall back to the single-file or Hugging Face download.
- No full chunk or model is held in memory; the installer never calls `readAsBytes` on model data.
- The previous model is replaced only by a fully verified file and never while the runtime holds it.

## Anti-rollback limits

The floor lives in app-private storage and is excluded from backup. Clearing app data, reinstalling or restoring a backup drops it back to the compiled `ModelPackageConfig.minimumPackageVersion`. An unreadable state file is moved aside (`*.corrupt`), logged as `model.package.state_unreadable` and treated the same way. This is not hardware-backed rollback protection.

## Native decoder

`src/apps/worker/android/app/src/main/cpp/` builds `libedgemint_zstd.so` from the official libzstd 1.6.0 release (`zstd-1.6.0.tar.gz`, SHA-256 `2ba599ae2a257976278e7e71e998433a387bfd18aa7b78678229fd5d84f5e9b8`, matching the published checksum). Only `lib/common`, `lib/decompress` and the public headers are vendored; legacy formats and assembly are off. The JNI shim checks every buffer position against the real direct-buffer capacity before libzstd sees it. The library exports only the six JNI functions and links with `-z max-page-size=16384`.

zstd-jni was the first choice but every release that fixes the 2026 advisories (1.5.7-14 to 1.6.0-1) requires `compileSdk` 37, which AGP 9.0.1 and this project (36) do not support. It remains a test-only dependency for creating frames in JVM tests.

## Enabling and deploying later

1. **Signing key (offline):** `openssl genpkey -algorithm ed25519 -out package-signing.pem` on the release machine or in the HSM/KMS. Never commit or upload the private key.
2. **Public key:** `openssl pkey -in package-signing.pem -pubout -outform DER | tail -c 32 | od -An -tx1 -v | tr -d ' \n'` gives 64 hex characters. Add it to `ModelPackageConfig.productionTrustedKeys` in a reviewed change (at most 3 keys; keep the previous key listed while rotating).
3. **Sign the exact manifest bytes:** `openssl pkeyutl -sign -inkey package-signing.pem -rawin -in manifest.json -out manifest.sig` (64 bytes). Do not reformat `manifest.json` afterwards.
4. **Publish** `gemma-4-e4b-it/v<N>/manifest.json`, `manifest.sig` and `chunk-000.zst` … `chunk-054.zst` to a static HTTPS origin that serves files byte-exact, without `Content-Encoding`, with `Content-Length`, a strong `ETag`, single-range requests (206/416) and no redirects. Never change files of a published version; publish a higher version instead.
5. **Build:** `flutter build apk --release --dart-define=WORKER_MODEL_PACKAGE_ENABLED=true --dart-define=WORKER_MODEL_PACKAGE_BASE_URL=https://ORIGIN/gemma-4-e4b-it/v<N>/`.
6. **Turn it off:** build without the two defines; the single-file download is used again and installed models stay valid.

### Production deployment (2026-12-06)

- **Key:** public `33be4999f7b8709a6d68743d6136f21a8b5f97b8c6a6de8a0b2d483f3fca1862`. The private key exists only on the publishing workstation, outside the repository; keep an offline backup. Losing it means a new key and a new app release before another package version can be published.
- **Origin:** `/opt/edgemint/var/model-packages/` on the server, mounted read-only into the `edge` (Caddy) container at `/srv/model-packages` and served by `handle_path /model-packages/*` with `file_server` and no `encode`. Base URL `https://fibonai.app/model-packages/gemma-4-e4b-it/v1/`.
- **App:** 5.0.15 (40115) is built with `--dart-define=EDGEMINT_WORKER_BASE_URL=https://fibonai.app/worker --dart-define=EDGEMINT_API_BASE_URL=https://fibonai.app --dart-define=WORKER_MODEL_PACKAGE_ENABLED=true --dart-define=WORKER_MODEL_PACKAGE_BASE_URL=https://fibonai.app/model-packages/gemma-4-e4b-it/v1/`. Later builds without the last two defines go back to the single-file download.

## Release APK signing

Every published APK is signed with the certificate SHA-256 `83da58af77fd8b08bc59ce6f49f3547c64921ae4aef2e3eedda91718277247c5`; only an APK with the same certificate can update an installed app. `android/app/build.gradle.kts` signs release builds with the keystore named in `android/key.properties` (git-ignored: `storeFile`, `storePassword`, `keyAlias`, `keyPassword`) or the `EDGEMINT_SIGNING_*` variables, defaulting to `~/.android/debug.keystore`. `verifyReleaseSigningCertificate` runs before `preReleaseBuild` and fails the build when the keystore is missing or has another certificate, instead of letting AGP sign with a newly generated debug key. The Docker build (`src/apps/worker/docker/`) requires the `android_debug_keystore` secret.

## Device acceptance runbook (NOT RUN)

1. Serve the reference package: `python3 src/apps/worker/integration_test/support/serve_model_package.py --dir PACKAGE_DIR --cert cert.pem --key key.pem` (a test CA and certificate for the workstation address), where `PACKAGE_DIR` holds the research `manifest.json`, the 55 chunks and a `manifest.sig` made with a throwaway test key (step 3 above).
2. Run `flutter test integration_test/model_package_device_test.dart -d DEVICE --dart-define=PACKAGE_TEST_BASE_URL=https://HOST:8443/gemma-4-e4b-it/v1/ --dart-define=PACKAGE_TEST_PUBLIC_KEY=HEX --dart-define=PACKAGE_TEST_CA_PEM_BASE64=BASE64` and keep the `MODEL_PACKAGE_DEVICE_RESULT` line (stage timings, process RSS, runtime init time, model reply).
3. During the run, sample `adb shell dumpsys meminfo io.edgemint.edgemint_worker` before the install and during decoding to separate baseline, native heap and total PSS.
4. Kill tests: `adb shell am force-stop io.edgemint.edgemint_worker` while downloading, while decoding and right after a checkpoint (watch `model.package.*` events), and one reboot; then restart and confirm resume without duplicate extraction and the exact final hash.
5. Check free space with `adb shell df /data` before, during and after.

Installing a test build may require uninstalling the existing app, which deletes its model (debug keystore mismatch); use a spare device or accept the re-download.

## Tests

| Area | Path | Command (from `src/apps/worker`) |
| --- | --- | --- |
| Manifest, strict JSON | `test/models/model_package_manifest_test.dart` | `flutter test test/models/model_package_manifest_test.dart` |
| Ed25519 (OpenSSL fixtures, RFC 8032, Wycheproof) | `test/runtime/model_package_signature_test.dart` | `flutter test test/runtime/model_package_signature_test.dart` |
| Version policy | `test/runtime/model_package_state_test.dart` | same pattern |
| Configuration | `test/config/model_package_config_test.dart` | default flags only |
| Chunk transfer policy | `test/runtime/resumable_package_chunk_test.dart` | default flags |
| Installer orchestration and recovery | `test/runtime/model_package_installer_test.dart` | default flags |
| Controller | `test/runtime/model_package_controller_test.dart` | `--dart-define=WORKER_MODEL_PACKAGE_ENABLED=true --dart-define=WORKER_MODEL_PACKAGE_BASE_URL=https://cdn.example.test/gemma-4-e4b-it/v1/` (skipped otherwise) |
| Progress card | `test/ui/model_package_progress_card_test.dart` | default flags |
| Native decoder, durable files | `android/app/src/test/kotlin/io/edgemint/edgemint_worker/ZstdChunkDecoderTest.kt`, `DurableFilesTest.kt` | `cd android && ./gradlew :app:testDebugUnitTest` |
| Full reference package (host) | `android/app/src/test/kotlin/io/edgemint/edgemint_worker/ReferencePackageReconstructionTest.kt` | `EDGEMINT_FULL_PACKAGE=1 ./gradlew :app:testDebugUnitTest --no-daemon` |
| Device acceptance | `integration_test/model_package_device_test.dart` | runbook above |

## Known gaps and conflicts

- No physical-device evidence (MDL-017 to 021 real kills and reboot, MDL-030 to 032, 041, 042, memory, storage): BLOCKED, no device connected.
- Server authorization of the install and the extra §53 manifest metadata: [CONFLICTS.md](CONFLICTS.md) C-22.
- `libonnxruntime.so` in the APK is 4 KB aligned: C-23 (pre-existing, outside this module).
- Legacy single-file path findings remain as recorded: C-15 to C-20.

## Sync log

- 2026-12-05/06, branch `feature/model-package-zstd` from `b0a48ac` (uncommitted): P9-PKG-A to P9-PKG-H. Worker `flutter test` 905 passed, 2 skipped (flag-gated controller tests), 3 failed (pre-existing); with the package flag 141 package tests passed; `flutter analyze` 126 issues, the same set as before the change (0 errors); Gradle `:app:testDebugUnitTest` 32 passed including the full reference rebuild (host decode with sync 6.06 s, compressed hashing 3.06 s, final hash 4.93 s); `flutter build apk --debug` and `--release` passed; `zipalign -c -P 16` passed and `libedgemint_zstd.so` has 16 KB LOAD alignment.
- 2026-12-06, on `1b1ccdd` (uncommitted): P9-PKG-I. Production key compiled in; `manifest.sig` published with the 55 chunks; Caddy route added. `flutter test` 908 passed, 2 skipped, 3 failed (pre-existing, reproduced on an untouched worktree); controller tests with the package flag 2 passed; `flutter analyze` 126 issues (0 errors). Signing check passes for the pinned keystore, fails for a different or missing one. APK 5.0.15 (40115) SHA-256 `d1282018…2120`, certificate `83da58af…47c5`, published at `/worker/worker-app/release`.
