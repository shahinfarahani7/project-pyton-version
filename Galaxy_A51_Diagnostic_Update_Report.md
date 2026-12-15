# Galaxy A51 diagnostic update

Built 2026-12-15. This is an installable pilot update, not a device measurement. No Galaxy A51 was attached, so no token timing is claimed.

## Artifact

| Field | Value |
| --- | --- |
| Path | `dist/android-worker/worker-a51-diagnostic-update.apk` |
| Bytes | 75089847 |
| SHA-256 | `875472b737ff5ed24d1b4d3d444ef86e8699cfcec484a022ff39f05cea7fb091` |
| Package | `io.edgemint.edgemint_worker` |
| versionName | 5.0.23 |
| versionCode | 40218 |
| ABI | arm64-v8a |
| minSdk | 26 |
| Certificate SHA-256 | `83da58af77fd8b08bc59ce6f49f3547c64921ae4aef2e3eedda91718277247c5` |
| Native runtime | LiteRT-LM 0.14.0 (`litert_lm_engine_create` at `0x8da48c`, no `set_enable_ynnpack`) |

The phone is on stage release 5.0.22 (40217). This build is 5.0.23 (40218). Android rejected 40123 because that code is lower than 40217.

The signing certificate matches the pin in `android/app/build.gradle.kts`, the keystore at `~/.local/share/fibonai-signing/fibonai-app.keystore`, and the previously inspected 5.0.15 release APK. `apksigner verify` succeeded. A new debug key was not created.

Release `libapp.so` contains `Runtime diagnostics`, `Run CPU baseline`, `BLOCKED`, `https://fibonai.app/worker`, and the Gemma package URL. Those strings are behind `WORKER_A51_RCA`, so the release snapshot was compiled with the pilot flag on. The production home remains `WorkerHomePage`.

The APK has no GPU, OpenCL, WebGPU, TopK, or QNN libraries.

## What the update changes

- Profile shows **Runtime diagnostics** only when the build flag is on. Startup is still the normal worker shell.
- A diagnostic run holds `holdInferenceExclusive`. A busy production task is refused. The page does not construct the worker controller and does not call the assignment or settlement API.
- Events are appended under the app's private `a51-diagnostics/` directory and flushed before native calls. A later process reads the same files.
- Export builds a ZIP and opens the system share sheet through the existing FileProvider. Upload of one redacted `a51.diagnostic.exported` event uses the existing operations log recorder. There is no new backend route.
- T02 is **Run CPU baseline** (0.14.0, CPU, context 1536, one output token, synchronous). T03 is **Run reduced context** (context 1024). The 120-second production threshold and the 480-second diagnostic deadline are both recorded.
- T04 (LiteRT-LM 0.20.2) is **BLOCKED**. The candidate library's SONAME is `libLiteRtLm.so`, the same as production 0.14.0. It is not packaged in this APK.

The installed model is reused when `WorkerModelInstaller.verifyActive` finds the registered file. The diagnostic screen records `EXISTING_MODEL_FOUND` / `EXISTING_MODEL_REUSED` from that path and does not call uninstall or download. A size mismatch is reported as `size-mismatch` and left on disk.

## Logging coverage

Existing production logs were kept. New A51 events go to the private journal.

| Area | Events | Where | Test |
| --- | --- | --- | --- |
| Startup and update | `APP_START`, `APP_UPDATE_DETECTED`, `APP_MIGRATION_START`, `APP_MIGRATION_END`, `APP_RECOVERY` | `a51_rca_journal.dart` `bindIdentity` | journal restart test |
| Model already present | `EXISTING_MODEL_FOUND`, `EXISTING_MODEL_REUSED` | diagnostic page `_open` | page widget test; size-mismatch unit |
| Production model install | `model.verify.passed`, `model.ready`, admission and download codes | existing `WorkerModelEvents` | unchanged |
| Device | `DEVICE_PROFILE` plus resource samples (RSS, PSS, faults, affinity, frequency, battery, thermal, meminfo). Missing values are listed in `unavailable` | journal, monitor, `readDiagnosticHostSample` | host-sample test; monitor writes samples |
| CPU class | existing Exynos 9611 profile and admission tests | `exynos_9611_profile.dart` | `exynos_9611_and_isolation_test.dart` |
| Integrity and load | `MODEL_INTEGRITY_CHECK_START/END`, `MODEL_LOAD_START/END/FAILED`, `NATIVE_LIBRARY_LOADED`, `RUNTIME_CONFIGURATION`, `CACHE_STATUS` | `a51_rca_harness.dart` | load-before-return test |
| Session and tokens | `SESSION_CREATE_START/END`, `TOKENIZATION_START/END`, `PREFILL_START/END`, `DECODE_START/END`, `FIRST_VISIBLE_TOKEN`, `FIRST_STREAM_CALLBACK`, `OUTPUT_PROGRESS` | harness | existing mark tests plus journal test |
| Not exposed | `FIRST_RAW_TOKEN` with `measurement: NOT_EXPOSED`. Effective context readback stays null | harness `toJson` | journal test expects `NOT_EXPOSED` |
| Watchdog | `WATCHDOG_TICK` every 30s, `FIRST_TOKEN_THRESHOLD_EXCEEDED` after 120s, from the UI isolate while native work is in `Isolate.run` | `a51_rca_monitor.dart` | isolation watchdog test |
| Cancel | `CANCEL_REQUESTED`, `NATIVE_CANCEL_ENTER`, `NATIVE_CANCEL_RETURN`, `CANCEL_ACKNOWLEDGED`, `CANCEL_TIMEOUT`, `STOP_UNCONFIRMED`, `SESSION_DISPOSE_START/END`, `NATIVE_PROCESS_EXIT` | harness `_cancel` / `_shutdown` | deadline and thermal tests |
| Production tasks | `assignment.received`, `assignment.started`, `assignment.blocked.*`, `assignment.completed`, `assignment.failed` | existing controller and coordinator | not re-tested here |
| Settlement | `assignment.settlement.started`, `assignment.settlement.completed`, `assignment.settlement.failed` | result upload in `worker_app_controller.dart`. No result text is added to these events | source does not include the upload body |
| Containment | single flight, cooldown, retired engine, late epoch | `a51_rca_containment.dart`, `a51_rca_isolated_process.dart` | isolation tests |

Diagnostic runs do not emit `assignment.*` or settlement events.

## Tests

From `src/apps/worker`:

- `flutter test test/runtime/a51_diagnostic_update_test.dart` — passed (journal restart, redaction, ZIP names, model size, idle page, load-before-native).
- `flutter test test/runtime/a51_gemma_rca_test.dart test/runtime/exynos_9611_and_isolation_test.dart` — passed before the final journal rename; the update file was re-run after the compile fix.
- `flutter analyze` on `lib/main.dart`, `lib/worker_app_controller.dart`, `lib/ui/tabs/worker_profile_tab.dart`, and `lib/runtime/diagnostics` — no new errors. Pre-existing unused-member warnings remain in the controller.

## Phone owner

Do not uninstall the app and do not clear its storage. That would delete the account session and the model.

1. Copy `worker-a51-diagnostic-update.apk` onto the phone (nearby share, a file the phone can open). Do not use a computer ADB session.
2. Open the APK. Android should offer an update of FibonAI, not a fresh install. If it says the package conflicts or the version is older, stop. Do not uninstall.
3. Sign in only if the existing session is still there. Do not start a model download if the model already shows ready.
4. Open the profile tab and tap **Runtime diagnostics**.
5. Tap **Run CPU baseline** (context 1536) or **Run reduced context** (context 1024). Leave the phone plugged in if the battery is low. The run can take several minutes. The 120-second production limit is recorded even if the diagnostic continues to 480 seconds.
6. If it does not finish, tap **Stop diagnostic**. Then tap **Export and share** and send the ZIP. The ZIP is the evidence. It does not contain the model or the account token.

**Runtime comparison blocked** is expected. That is the 0.20.2 run, and this build does not include it.

## Known limits

- No physical-device tokens, timings, or thermal readings were collected.
- `FIRST_RAW_TOKEN` and the effective context readback are `NOT_EXPOSED` on LiteRT-LM 0.14.0 through the current binding. They are not filled in.
- The five-second sampler runs on the UI isolate. It continues while a native call is inside `Isolate.run`. A hang on the UI isolate itself cannot take further samples; the event written before that call is already on disk.
- T04 is blocked until a differently named 0.20.2 library is loaded from a process that cannot see the production `libLiteRtLm.so`.
- The build was not published to the worker update server.
