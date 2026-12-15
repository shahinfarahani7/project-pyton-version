# Galaxy A51 Gemma 4 E4B CPU RCA

Date: 2026-12-14

Scope: why a Galaxy A51 (SM-A515F, Exynos 9611) can fail to produce the first token from `gemma-4-E4B-it.litertlm` on the LiteRT-LM CPU backend.

This report does not name a root cause. No physical A51 or A53 was attached, so there are no device-verified timings. Findings are labeled **source-verified**, **device-verified**, or **unverified**.

No production inference setting was changed. The model file, the CPU backend, Fibo pricing, accounting, task settlement, and server deadlines were not modified. Process isolation was not enabled.

## 1. Source references

### Runtime pin

| Item | Location | Value |
| --- | --- | --- |
| Dart packages | [src/apps/worker/pubspec.yaml](src/apps/worker/pubspec.yaml) lines 14 and 17 | `flutter_gemma: ^1.8.0`, `flutter_gemma_litertlm: ^1.3.1` |
| Lock | [src/apps/worker/pubspec.lock](src/apps/worker/pubspec.lock) lines 190–205 | `flutter_gemma` 1.8.0, `flutter_gemma_litertlm` 1.3.1 |
| Native bundle | `flutter_gemma_litertlm-1.3.1/hook/build.dart` lines 149–154 | LiteRT-LM **0.14.0**, library `LiteRtLm` |
| ABI | [src/apps/worker/android/app/build.gradle.kts](src/apps/worker/android/app/build.gradle.kts) lines 62–67 | `arm64-v8a` only |
| Stripped companions | same file, lines 74–88 | x86, armeabi-v7a, QNN, Qualcomm dispatch, GPU, OpenCL, WebGPU, TopK |

**Source-verified:** the app Gradle file does not declare a LiteRT Maven artifact. The `.so` is delivered by the package build hook.

### Model identity

[src/apps/worker/lib/models/worker_model_catalog.dart](src/apps/worker/lib/models/worker_model_catalog.dart) lines 18–28:

- File: `gemma-4-E4B-it.litertlm`
- Size: 3,659,530,240 bytes
- SHA-256: `0b2a8980ce155fd97673d8e820b4d29d9c7d99b8fa6806f425d969b145bd52e0`

The download path checks that size and digest in [src/apps/worker/lib/runtime/worker_model_installer.dart](src/apps/worker/lib/runtime/worker_model_installer.dart). The diagnostic harness refuses any other size or digest (`A51RcaModelCheck` in [src/apps/worker/lib/runtime/diagnostics/a51_rca_plan.dart](src/apps/worker/lib/runtime/diagnostics/a51_rca_plan.dart)).

### Engine, session, and generation

| Step | Symbol | File |
| --- | --- | --- |
| Register the engine | `GemmaBootstrap.ensureInitialized` | [src/apps/worker/lib/runtime/gemma_bootstrap.dart](src/apps/worker/lib/runtime/gemma_bootstrap.dart) |
| Load | `GemmaModelRuntimeManager._defaultActiveModelLoader` | [src/apps/worker/lib/runtime/gemma_model_runtime_manager.dart](src/apps/worker/lib/runtime/gemma_model_runtime_manager.dart) lines 107–112 |
| Context fallback | `_residentMaxTokens` | same file, lines 61–66 |
| Chat | `GemmaLiteRtInferenceAdapter` `createChat` | [src/apps/worker/lib/runtime/gemma_inference_adapter.dart](src/apps/worker/lib/runtime/gemma_inference_adapter.dart) lines 229–239 |
| First-token wait | `GenerationWatch.prefillTimeout` | [src/apps/worker/lib/runtime/generation_watch.dart](src/apps/worker/lib/runtime/generation_watch.dart) lines 11–13 |
| Unconfirmed stop | `WorkerInferenceGate.markStopUnconfirmed` | [src/apps/worker/lib/runtime/worker_inference_gate.dart](src/apps/worker/lib/runtime/worker_inference_gate.dart) lines 21–24 |
| Eligibility | `canAcceptAssignments` | [src/apps/worker/lib/worker_app_controller.dart](src/apps/worker/lib/worker_app_controller.dart) line 1305 |

Production generation uses `chat.generateChatResponseAsync()`, which becomes `litert_lm_conversation_send_message_stream`. The 0.14.0 header also has `litert_lm_session_run_prefill` and `litert_lm_session_run_decode`. The production client binds them and does not call them.

### CPU class

[src/apps/worker/lib/runtime/device_inference_policy_config.dart](src/apps/worker/lib/runtime/device_inference_policy_config.dart) `ArmCpuPartTable` (lines 301–312):

- `0xD03` Cortex-A53, class c0, CPU tier ceiling T1
- `0xD09` Cortex-A73, class c1, CPU tier ceiling T2
- `0xD41` Cortex-A78, class c2

Tier windows in the same file (lines 179–192): T0 context 1024, T1 context 1536.

**Source-verified:** the repository has no Exynos 9611 profile. Tests that use the model string `SM-A515F` ([src/apps/worker/test/runtime/fresh_memory_admission_test.dart](src/apps/worker/test/runtime/fresh_memory_admission_test.dart) lines 17–21 and [src/apps/worker/test/tasks/direct_prompt_admission_test.dart](src/apps/worker/test/tasks/direct_prompt_admission_test.dart) lines 27–30) set 7398 MB and CPU part `0xD41`. That is a Cortex-A78 fixture, not an Exynos 9611 (A73+A53) profile. `DeviceCapabilityProfile.a53Baseline` is SM-A536E, parts `0xD05` and `0xD41` ([src/apps/worker/lib/runtime/device_capability_profile.dart](src/apps/worker/lib/runtime/device_capability_profile.dart) lines 191–206).

## 2. Current runtime configuration

**Source-verified** production settings:

- Backend: `PreferredBackend.cpu` always. `WorkerModelCatalog.preferredInferenceBackend` returns CPU for both branches ([worker_model_catalog.dart](src/apps/worker/lib/models/worker_model_catalog.dart) lines 239–241). There is no automatic GPU fallback on this path. `ffiBackendFallbackOrder` tries CPU only when the caller asks for CPU.
- Context: the device plan's selected window, otherwise the catalog 4096 (`_residentMaxTokens`). The package floor is 1024 (`kMinLitertlmContextTokens` in `flutter_gemma_litertlm-1.3.1/lib/src/litert_lm_engine.dart` lines 15–25). The package comment says 512 crashes tensor allocation because `kv_cache_max_len` is baked at 1024.
- Output cap on the adapter: 256, passed as `maxOutputTokens`. That is not the KV length.
- Sampler passed by the adapter: temperature 0.1, topK 20, topP 0.8. Native sampler type is TopP (2). TopK and Greedy types are rejected by this runtime.
- Speculative decoding: omitted (`null`). The 0.14.0 client skips `litert_lm_engine_settings_set_enable_speculative_decoding` when the flag is null (client lines 681–688), so the model default remains. **Unverified** whether that default is on for this artifact.
- Thinking: `createChat` does not pass `isThinking`. The client sends `{"enable_thinking": true}` only when the flag is true. It does not send `{"enable_thinking": false}`.
- Vision and audio at text load: both backend pointers are null. `max_num_images` is not set.
- CPU threads: **no setter** in the 0.14.0 `engine.h`. The worker never passes a thread count.
- Prefill chunk size and activation data type: setters exist (`engine.h` lines 327–344) and the production client does not call them.
- Prefill wait: 2 minutes to the first streamed chunk, then 45 seconds of silence, 8 minute overall deadline, 3 seconds to confirm stop.
- Cache directory: `getApplicationSupportDirectory()`, not a per-run namespace.
- One resident engine. `parallelInference` in the tier policy is 1.

**Device-verified:** none of the above was read back from an A51.

## 3. Native execution sequence

**Source-verified** production order:

1. `litert_lm_engine_settings_create(path, "cpu", null, null)` on a helper isolate.
2. `set_max_num_tokens`, `enable_benchmark`, `set_cache_dir`. Speculative decoding is left unset. No thread count. No prefill chunk. No vision or audio executor.
3. `litert_lm_engine_create`. The client comment states `shutdown()` waits forever if this call does not return.
4. `litert_lm_conversation_create` on a helper isolate, with a TopP sampler and `max_output_tokens`.
5. `litert_lm_conversation_send_message_stream`. The 0.14.0 callback is `(chunk, is_final, error)` text, not token ids. A null `optional_args` pointer is documented in the client as a crash, so the client allocates one. A stream proxy `strdup`s chunks because `NativeCallable.listener` runs after the native callback returns.
6. The first non-empty extracted chunk is the worker's first token. `SdkTextExtractor` runs on the production path. The stream does not expose a separate prefill-end.
7. On the 2-minute prefill timeout, `litert_lm_conversation_cancel_process` runs on the caller isolate with no timeout. If that call does not return, the UI isolate stays inside it. `WorkerInferenceGate` then stays closed.

`litert_lm_benchmark_info_get_time_to_first_token` is prefill plus the first decode token, and it excludes engine init (`engine.h` lines 598–606).

## 4. Confirmed findings

### Source-verified

- The production artifact and the CPU backend are fixed. GPU and NPU libraries are removed from the APK.
- 0.14.0 cannot set CPU thread count. Requesting 1, 2, 4, or 8 threads would be an invented parameter.
- Context 256 and 512 are not honest measurements on this package. The Dart wrapper rewrites them to 1024, and the package documents a crash below the baked KV length.
- Output token ids are not in the 0.14.0 stream callback or the response object. Input token ids are available from `litert_lm_engine_tokenize`.
- Prefill and decode are separable only through `litert_lm_session_run_prefill` and `litert_lm_session_run_decode`. Production does not call them, so a production log cannot split prefill end from the first streamed chunk.
- The SM-A515F tests in this repository are not an Exynos 9611 capability profile.
- A hung `cancel_process` can freeze the caller isolate after the 2-minute prefill timer. That is a separate failure from "no token was produced."
- `flutter_gemma_litertlm` 1.3.1 is discontinued. The current package is `flutter_edge_ai_litertlm` 1.24.0, which depends on `litertlm_dart` 0.20.2+1 (`native-v0.20.2-a`).

### Device-verified

None. `adb devices -l` on this machine listed no attached devices.

### Unverified

See section 5. None of those items is a confirmed cause.

## 5. Unverified hypotheses

These are not findings. They are the questions a device trace would have to separate.

- Prefill of this 3.66 GB model on Cortex-A73 exceeds the 2-minute production wait, and the token would still appear inside 480 seconds.
- `litert_lm_engine_create` or the first prefill never returns, so the 2-minute timer's cancel also never returns.
- The phone loads catalog 4096 because no device plan was published, and that KV allocation stalls or dies on a 4 GB A51. A real 4 GB A51 would be RAM tier T0 (1024) if the plan ran. A 6 GB A51 would be T1 (1536) and CPU-capped by the A53 class at T1. This was not measured.
- The model's own speculative-decoding default is on, and the drafter path is what stalls CPU prefill. Production leaves the flag null.
- The weight cache under the application support directory is incompatible and the load rebuilds it on every cold start.
- Android API below 30 fails `libLiteRtLm.so` load (`pthread_cond_clockwait`). That would fail at engine create with an exception, which is a different symptom from a silent first-token wait.
- XNNPACK kernel choice or A73 versus A78 instruction selection is the stall. Nothing in the Dart or Kotlin sources selects an XNNPACK kernel. The 0.14.0 header has no YNNPACK/XNNPACK switch. The 0.20.2 header adds `litert_lm_engine_settings_set_enable_ynnpack` and says YNNPACK runs before XNNPACK on CPU. That switch was not executed.

## 6. Newer runtime comparison

**Source-verified** diff of `flutter_gemma_litertlm` 1.3.1 `native/litert_lm/include/engine.h` against `litertlm_dart` 0.20.2+1 `native/litert_lm/include/c/engine.h`. The production pin was not changed.

| Topic | 0.14.0 | 0.20.2 |
| --- | --- | --- |
| CPU threads | no symbol | `litert_lm_engine_settings_set_num_threads` (header lines 912–924). No effect if the backend is not CPU. |
| Prefill chunk | setter, "CPU backend with dynamic models" | same comment (lines 1071–1084), now returns a status code |
| Activations | int setter, 0 F32, 1 F16, 2 I16, 3 I8 | named enum, same four values |
| XNNPACK | no symbol | `set_enable_ynnpack` (lines 1086–1098) |
| Stream callback | `const char* chunk, bool is_final, const char* error` | `const LiteRtLmStreamChunk*`. Text is read with `litert_lm_stream_chunk_get_text` |
| Most setters | `void` | `LiteRtLmStatusCode` (C API 1.0) |
| Conversation API | in `engine.h` | moved to `conversation.h` |
| Speculative decoding | one bool, skipped when null | session bool is deprecated; a mode config defaults to inheriting the engine, and an unset engine field uses the runtime default |

**Unverified:** whether 0.20.2 can load the unchanged 3,659,530,240-byte artifact.

**Blocked:** a second APK was not built. The C ABI is not drop-in, the public package renamed to `flutter_edge_ai`, and no phone was attached. Swapping the production dependency would change every device.

## 7. Diagnostic harness

The harness is off unless the binary is built with `--dart-define=WORKER_A51_RCA=true`. Nothing in the assignment controller, heartbeat, or settlement path imports it. `WORKER_A51_RCA_CONTAINMENT` also defaults off and does not start a second process.

Entry: `runGalaxyA51Rca` in [src/apps/worker/lib/runtime/diagnostics/a51_rca_entry.dart](src/apps/worker/lib/runtime/diagnostics/a51_rca_entry.dart). With the define off, it returns `disabled` and does not open the model file.

Runnable cells, because 0.14.0 actually accepts them:

- Context 1024 and 1536.
- Output tokens 1, 8, and 16.
- Text-only engine, backend string `cpu`, speculative decoding passed as false.
- No tools, no history, no constrained decoding.
- Cold create/delete, then a second session on the same engine.
- Blocking `litert_lm_session_run_prefill` then `litert_lm_session_run_decode` on a helper isolate.
- Conversation `send_message_stream` and blocking `send_message`.
- Fresh directory `a51-rca-<id>` next to the model file. The production application-support cache is not deleted.
- 480-second deadline. A `critical` thermal sample aborts and does not retry.
- One attempt, then a per-model cooldown if native work fails.

Not sent to native:

- Context 256 and 512 (`runtimeUnsupported`).
- CPU threads 1, 2, 4, and 8 (`runtimeUnsupported`). The harness records the native default by sampling `/proc/self/task` instead.
- Any other context, including 2048 and 4096 (`notInMatrix`). Those widths may be legal for the runtime. This harness does not send them.

Optional probe: `prefillChunkSize` calls `litert_lm_engine_settings_set_prefill_chunk_size` and records whether `engine_create` returns. A successful create does not prove the model chunked the prefill. Production still does not call the setter.

`FIRST_RAW_TOKEN` is never stamped. Output token ids are unsupported on this runtime. Input ids from `litert_lm_engine_tokenize` are stored separately. `FIRST_STREAM_CALLBACK` exists only on the streaming cell. Sync prefill stamps `PREFILL_START` and `PREFILL_END` around `litert_lm_session_run_prefill` only.

Host sample: `readDiagnosticHostSample` on the existing worker channel ([WorkerRuntimePlugin.kt](src/apps/worker/android/app/src/main/kotlin/io/edgemint/edgemint_worker/WorkerRuntimePlugin.kt) lines 113–115 and 1175–1210). It is not added to `readDeviceSnapshot` or the heartbeat payload. It reads `/proc/self/status`, `stat`, `smaps_rollup`, `task/*/stat`, `wchan`, `stack` when the kernel allows it, and `scaling_cur_freq`. Missing files stay null. Symbolized `libLiteRtLm.so` frames are not inferred. XNNPACK kernel choice is not inferred.

Sampler values inside the diagnostic native runner match the production adapter (temperature 0.1, topK 20, topP 0.8, seed 1) so a future device log is comparable. They are not a new production setting.

## 8. Failure containment

Designed, not enabled.

[src/apps/worker/lib/runtime/diagnostics/a51_rca_containment.dart](src/apps/worker/lib/runtime/diagnostics/a51_rca_containment.dart) defaults to `enabled: false`. Assignment does not construct it. An enabled instance, used only by the diagnostic entry when `WORKER_A51_RCA` is on:

- Allows one in-flight attempt.
- Accepts a callback only when the epoch and the caller-supplied idempotency key match. A late callback cannot settle a newer attempt. It does not call the completion API and does not add a settlement rule.
- On an unconfirmed cancel, closes `WorkerInferenceGate` and refuses to reuse the engine.
- Cools down one model hash. A different hash is not cooled unless the engine was retired.
- Does not loop.

A future `:inference` process would keep the UI isolate alive when `cancel_process` or `engine_delete` does not return. This change does not set `android:process`. Do not enable that process until lifecycle tests and the existing idempotent completion path are exercised on a device. Financial settlement stays on the current idempotency key.

## 9. Test matrix

Device rows were not executed.

| Cell | A51 SM-A515F | A53-class phone | Result |
| --- | --- | --- | --- |
| Context 1024, threads native default, output 1, cold, sync prefill/decode | not run | not run | NOT RUN |
| Same, warm second session | not run | not run | NOT RUN |
| Context 1024, output 1, streaming | not run | not run | NOT RUN |
| Context 1024, output 1, blocking `send_message` | not run | not run | NOT RUN |
| Context 1536, output 8, cold, sync | not run | not run | NOT RUN |
| Context 256 and 512 | not sent | not sent | unsupported on 0.14.0 |
| Threads 1, 2, 4, 8 | not sent | not sent | unsupported on 0.14.0 |
| Prefill-chunk probe | not run | not run | optional, not a benchmark |

Host checks to record on a real run, and not to invent if the file is missing: model SHA-256, `cpu part` from `/proc/cpuinfo`, current `scaling_cur_freq`, RSS, PSS, swap, minor/major faults, `Cpus_allowed_list`, per-thread `utime+stime` delta, `wchan`, and `stack` only when readable.

The A53 column means a phone whose `/proc/cpuinfo` parts match the A53/A55 class, not the SM-A515F test fixture and not the SM-A536E baseline object by itself.

## 10. Benchmark, memory, and CPU evidence

**Device-verified benchmark results:** none.

**Device-verified memory or CPU samples:** none.

**Source-verified host instrumentation:** the parser in [a51_rca_host_sample.dart](src/apps/worker/lib/runtime/diagnostics/a51_rca_host_sample.dart) and the Kotlin reader above. Unit fixtures cover RSS, PSS, swap, faults, affinity, and thread tick delta. Those fixtures are not phone measurements.

`adb devices -l` output on 2026-12-14:

```
List of devices attached
```

No serial, no SM-A515F, no SM-A536E.

## 11. Recommended minimal patch

No production patch is recommended yet, and none was applied.

Do not, on the evidence in this report:

- Raise the global 2-minute prefill timeout. That changes every phone and the heat budget.
- Enable GPU fallback or ship the GPU `.litertlm`.
- Bump the worker to `flutter_edge_ai_litertlm` / LiteRT-LM 0.20.x.
- Treat the SM-A515F unit-test fixture as the A51's real tier.
- Turn on `android:process` isolation.

The smallest next change, after a device trace and not before, depends on which timestamp is missing:

- If `PREFILL_END` arrives and `FIRST_VISIBLE_TOKEN` arrives between 2 and 8 minutes at context 1024, the production failure is the 2-minute watch on that device class. Any timeout change has to be limited to that class and still has to respect the server deadline. This report does not make that change.
- If `ENGINE_INIT_END` or `PREFILL_END` never arrives, and cancel does not return, the containment in section 8 is the direction: one attempt, no engine reuse, model cooldown. It stays off until those lifecycle tests pass on hardware.
- If 1024 completes and the phone actually loaded 4096, the bug is the resident-context fallback, not the CPU kernel. Confirm `DeviceInferencePlan.contextTokensForResidentLoad()` on that boot before editing it.

## 12. Regression risk

This change adds files under `lib/runtime/diagnostics/` and one unread method on the worker channel. The production adapter, model catalog, backend choice, generation watch, heartbeat payload, and settlement client were not edited.

Risk that remains:

- The new channel method is in the APK. Production Dart does not call it. It only reads `/proc` and sysfs.
- A build with `WORKER_A51_RCA=true` that also calls `runGalaxyA51Rca` will load the production model on CPU and can heat the phone for up to 480 seconds, once. The default build does not call it.
- `WorkerInferenceGate` is process-global. The diagnostic sets it only after an unconfirmed cancel while containment is enabled. The default build does not do that. Tests reset the gate.

Deterministic tests: `flutter test test/runtime/a51_gemma_rca_test.dart` — 18 tests, all passed. `flutter analyze` on `lib/runtime/diagnostics` and that test file — no issues. These tests do not load `libLiteRtLm.so`.

## 13. Acceptance criteria

A later device run accepts the investigation only when all of the following are true:

- The on-disk model length is 3,659,530,240 and the SHA-256 is the catalog general digest.
- The log says backend `cpu`, speculative decoding false, vision and audio unset.
- Context is 1024 or 1536, not a clamped 256 or 512.
- The trace shows which of `ENGINE_INIT_END`, `PREFILL_END`, and `FIRST_VISIBLE_TOKEN` occurred, with monotonic microseconds.
- Output token ids are reported as unsupported, unless a newer runtime that actually returns them is used and named.
- Thermal `critical` or the 480-second deadline produces one cancel and no second native start for that model hash.
- A late callback with the previous epoch does not complete the newer attempt.
- No Fibo balance, lease, or server deadline is required to start the run.
- The same binary without `WORKER_A51_RCA` still uses the production adapter path.

## 14. Rollback

- Ship builds without `--dart-define=WORKER_A51_RCA=true`.
- Leave `WORKER_A51_RCA_CONTAINMENT` unset.
- Keep `flutter_gemma` 1.8.0 and `flutter_gemma_litertlm` 1.3.1.
- To remove the diagnostic surface, delete `src/apps/worker/lib/runtime/diagnostics/a51_rca_*.dart`, `src/apps/worker/test/runtime/a51_gemma_rca_test.dart`, and the `readDiagnosticHostSample` branch in `WorkerRuntimePlugin.kt`.
- Do not delete or replace `gemma-4-E4B-it.litertlm`.

## 15. Verification log

| Check | Result |
| --- | --- |
| `flutter analyze lib/runtime/diagnostics test/runtime/a51_gemma_rca_test.dart` from `src/apps/worker` | No issues |
| `flutter test test/runtime/a51_gemma_rca_test.dart` | 18 passed |
| `./gradlew :app:compileDebugKotlin` from `src/apps/worker/android` | BLOCKED. Gradle failed in Flutter's `:gradle:compileKotlin` before the app sources were compiled: `androidx.annotation:annotation-jvm:1.9.1` and `com.android.tools.build:gradle:8.11.1` were not resolved from Google Maven or Maven Central. This is not a diagnostic of `readDiagnosticHostSample`. |
| `adb devices -l` | No devices. Benchmarks NOT RUN |
| Production pubspec pin | Unchanged |
| Device-verified root cause | None |
