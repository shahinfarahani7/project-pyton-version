# Galaxy A51 Gemma 4 E4B CPU RCA — phase 2

Date: 2026-12-14

This phase builds isolated diagnostics on top of [Galaxy_A51_Gemma4_E4B_CPU_RCA.md](Galaxy_A51_Gemma4_E4B_CPU_RCA.md). It does not name a device root cause. No phone was attached. Model timings are **NOT RUN**.

The production model, its SHA-256, its byte size, the CPU backend, and the `flutter_gemma` / `flutter_gemma_litertlm` pins are unchanged. Assignment, heartbeat, accounting, Fibo pricing, settlement, and server deadlines were not modified.

Labels: **source-verified**, **host-verified** (this x86_64 machine, not a phone), **device-verified**.

## 1. Gradle resolution

**Host-verified.** JDK is OpenJDK 17.0.21. `ANDROID_HOME` is `/home/amirmahdi/Android/Sdk` with platforms 28, 30, 33, 34, 35, and 36. TLS to `dl.google.com` completed over HTTP/2. There was no certificate error.

Three different outcomes, from the same URLs:

- Through `HTTP_PROXY=http://127.0.0.1:37041`, the AGP POM returned `curl` error 56, `CONNECT tunnel failed, response 502`. `repo1.maven.org` returned CONNECT 403. TLS verification did not fail (`ssl_verify_result=0`).
- Direct requests to `https://dl.google.com/dl/android/maven2/` returned HTTP 404 HTML for `master-index.xml`, AGP 8.7.0, 8.11.0, and 8.11.1, and for `annotation-jvm` 1.8.2 and 1.9.1. `https://maven.google.com/...` answered 301 and then that same 404. One direct attempt also failed earlier with `Could not resolve host: dl.google.com`. Maven Central returned 404 for `annotation-jvm` 1.9.1, which is expected for an AndroidX artifact.
- The Aliyun Google mirror already listed in the app settings returned HTTP 200 for both POMs: `https://maven.aliyun.com/repository/google/com/android/tools/build/gradle/8.11.1/gradle-8.11.1.pom` and `.../androidx/annotation/annotation-jvm/1.9.1/annotation-jvm-1.9.1.pom`. The Gradle cache had neither POM. AGP was not downgraded. The artifacts are published on that mirror. Google's own Maven path did not serve them from this machine.

The app plugin request in [src/apps/worker/android/settings.gradle.kts](src/apps/worker/android/settings.gradle.kts) is `com.android.application` 9.0.1, and that file also lists an Aliyun Google mirror. The build fails earlier, inside the Flutter SDK includeBuild at `/home/amirmahdi/flutter/packages/flutter_tools/gradle/build.gradle.kts` lines 54 and 67, which `compileOnly` AGP 8.11.1 and `annotation-jvm` 1.9.1. That included build's `settings.gradle.kts` sets `FAIL_ON_PROJECT_REPOS` and only `google()` plus `mavenCentral()`, so the app's Aliyun mirror does not apply to it. The Flutter SDK was not edited.

`./gradlew :app:compileDebugKotlin` therefore still stops in `:gradle:compileKotlin` before the worker sources compile. The diagnostic APK was **not built**.

## 2. Hardware fixtures

**Source-verified.** Production tiering still uses `/proc/cpuinfo` implementer and part, then `min(ram tier, cpu tier)`. It does not branch on the string `SM-A515F`. It does not read NEON, DotProd, I8MM, or FP16. Those flags are parsed only by the diagnostic `A51RcaCpuFeatures`.

The memory tests that were labeled `SM-A515F` with part `0xD41` and 7398 MB were describing a high-RAM Cortex-A78 shape. They are now `synthetic-high-ram`. Their assertions are still about fresh versus stale RAM, not about an A51.

[src/apps/worker/lib/runtime/diagnostics/exynos_9611_profile.dart](src/apps/worker/lib/runtime/diagnostics/exynos_9611_profile.dart) adds three policy inputs for `SM-A515F`:

| Class | Representative `totalRamMb` | CPU parts | Class | Context from the production table |
| --- | ---: | --- | --- | ---: |
| Marketed 4 GB band | 3840 | `0xD09` A73, `0xD03` A53 | c1 | 1024 |
| Marketed 6 GB band | 5632 | same | c1 | 1536 |
| Marketed 8 GB band | 7424 | same | c1 | 2048 |

These RAM numbers are band representatives under `RamTierClassifier` (below 4096, below 6144, below 8192). They are not MemTotal from a phone. The highest part is A73, so the CPU ceiling is T2. The 4 GB and 6 GB bands are limited by RAM, not by that ceiling.

A synthetic `/proc/cpuinfo` with `Features: fp asimd ...` and those part ids parses as NEON present and DotProd, I8MM, and FP16 arithmetic absent. That string is not a device dump. `DeviceCapabilityProfile.a53Baseline` remains SM-A536E (`0xD05` and `0xD41`).

**Device-verified** capability data: none. No phone was read.

## 3. Three diagnostic environments

Build steps are in [tools/a51-rca/README.md](tools/a51-rca/README.md).

| Environment | Runtime | ABI artifact | What ran here |
| --- | --- | --- | --- |
| A. Flutter harness | LiteRT-LM 0.14.0 via `flutter_gemma_litertlm` 1.3.1 | unchanged production dependency | unit tests only |
| B. `tools/a51-rca/out/a51_rca_014` and `a51_rca_014_android_arm64` | 0.14.0 cache from `flutter_gemma` | host ELF and ARM64 PIE | symbol probe on the host; ARM64 binary not executed |
| C. `tools/a51-rca/out/a51_rca_020` and `a51_rca_020_android_arm64` | `native-v0.20.2-a` | verified tarballs, separate headers | symbol probe on the host; ARM64 binary not executed |

The 0.20 archives matched the `litertlm_dart` 0.20.2+1 checksums:

- `litertlm-android_arm64.tar.gz` `2c6135d8c54244ef760d7d30e46d5176baf348343a2896a99af70d2f51bfbf83`
- `litertlm-linux_x86_64.tar.gz` `6ed62f668096b59f8cf11c7dccf207f2d7b98d88368e09bcc219ec282df87e27`

`libLiteRtLm.so` SHA-256 after extract:

| File | SHA-256 |
| --- | --- |
| 0.14.0 Android arm64 cache | `2bdc1cc328867c1f5bdbf5d8d1efafce3577d3a45e12ddf5db6452a74cfe3e26` |
| 0.14.0 Linux x86_64 cache | `6c3d2845387a460993c5a63053ecfdb59229ef1e86816930be1b79643476d745` |
| 0.20.2-a Android arm64 | `8a2a0d4c8e4df66a2ee21559c253147af4804e3ba4dc79e2982cabb0c01c7c28` |
| 0.20.2-a Linux x86_64 | `f064ae8d9b84a7cf52c00a9e9671dab017a3d2751f6fd053e80939a9d64ad963` |

Android diagnostic executables, not run:

| File | SHA-256 |
| --- | --- |
| `tools/a51-rca/out/a51_rca_014_android_arm64` | `591fd1d24495e2bff1f7ebc3190f508acce6e34571f72f24de6b4d4e5bae3b36` |
| `tools/a51-rca/out/a51_rca_020_android_arm64` | `e5395ad1e335981a7d5ba10b9a4337b7ce6f044cf629b08348cdd29042d1cb89` |

`file` reports both as `ELF 64-bit LSB pie executable, ARM aarch64`, interpreter `/system/bin/linker64`.

ABI compatibility, **source-verified** from the headers:

| Call | 0.14.0 | 0.20.2 C API |
| --- | --- | --- |
| `engine_settings_create` / `engine_create` | return a pointer | return `LiteRtLmStatusCode` and write an out pointer |
| Prefill inputs | array of `LiteRtLmInputData` | array of pointers from `litert_lm_input_data_create` |
| Stream callback | `const char*`, `bool`, `const char*` | `const LiteRtLmStreamChunk*` |
| Sampler | `.so` exports `litert_lm_sampler_params_create`; the packaged header still shows a public struct | opaque params, status-returning create |
| Threads | header omits the setter; both cached `.so` files export `litert_lm_engine_settings_set_num_threads` | declared, returns status, no effect unless the backend is CPU |
| YNNPACK | symbol absent on the 0.14 probe | `litert_lm_engine_settings_set_enable_ynnpack` present |

The 0.14 Flutter bindings were not pointed at the 0.20 library. The 0.14 benchmark binary refuses `--threads` and context below 1024. The 0.20 header marks `set_enable_speculative_decoding` deprecated in favor of `set_speculative_decoding_config`. The 0.20 diagnostic still calls the bool setter with false, which the header says disables it.

## 4. Host symbol probe

**Host-verified** on the Linux x86_64 0.14.0 library. This is not an A51 timing.

```json
{"schema":"a51-rca-symbols-v2","runtime":"0.14.0","symbols":{"litert_lm_engine_create":true,"litert_lm_engine_settings_set_num_threads":true,"litert_lm_engine_settings_set_prefill_chunk_size":true,"litert_lm_engine_settings_set_enable_speculative_decoding":true,"litert_lm_engine_settings_set_enable_ynnpack":false,"litert_lm_session_run_prefill":true,"litert_lm_session_run_decode":true,"litert_lm_session_run_decode_async":true,"litert_lm_sampler_params_create":true}}
```

**Host-verified** on the Linux x86_64 0.20.2-a library:

```json
{"schema":"a51-rca-symbols-v2","runtime":"0.20.2","symbols":{"litert_lm_engine_create":true,"litert_lm_engine_settings_set_num_threads":true,"litert_lm_engine_settings_set_enable_ynnpack":true,"litert_lm_engine_settings_set_prefill_chunk_size":true,"litert_lm_session_run_prefill":true,"litert_lm_session_run_decode":true,"litert_lm_get_api_version":true}}
```

The same `set_num_threads` and `set_enable_ynnpack` exports are present in the Android arm64 0.20.2-a library (`nm -D`). The Android 0.14.0 library also exports `set_num_threads` and does not export `set_enable_ynnpack`. The Flutter harness still does not call `set_num_threads`, because that symbol is not in the 0.14 Dart bindings.

## 5. Benchmark settings

Prompt text for both native programs and the Dart harness is `Reply with the word ok.`. Sampler values passed where the API allows them are temperature 0.1, topK 20, topP 0.8, seed 1, type TopP. Backend string is `cpu`. Speculative decoding is set false when the API accepts it. `contextTokensEffective` stays null in the JSON record until a runtime readback exists. The 0.14 path records `threadsEffective` as `native-default-not-readable`.

Matrix:

- Context 1024 and 1536.
- Context 2048 only after a 1024 or 1536 baseline succeeds in that harness call.
- Context 256 and 512 refused.
- Threads: default only on the 0.14 protocol. The 0.20 program accepts `--threads`.
- Output limit 1, 8, and 16.
- Text only. Separate cache directory per run.
- Sync prefill/decode, plus async decode dispatch on the 0.14 program.
- Production prefill threshold recorded as 120 seconds. Diagnostic deadline remains 480 seconds. A critical thermal sample or a failed native start cools that model hash and does not loop.

Structured records use schema `a51-rca-benchmark-v2`. `A51RcaRunReport.toJson()` sets `deviceExecution` to `NOT_RUN`.

## 6. Instrumentation and CPU paths

The native programs print `MARK` lines on stderr for engine init, session create, tokenization, prefill, and decode around the C calls that exist. They do not rename a missing stage as observed. Weight packing, sampler entry, and the raw sampled token id are not separate C calls in these headers, so they are not logged.

**Host-verified** `nm` on the Android 0.14.0 library shows `cpuinfo_arm64_linux_decode_isa_from_proc_cpuinfo` and `cpuinfo_arm_linux_hwcap_from_getauxval`. Feature detection is inside that binary. Which XNNPACK kernel it chooses for Exynos 9611 was not traced. The 0.20.2-a Android library exports both `LiteRtStaticLinkedAcceleratorXnnpackDef` and `LiteRtStaticLinkedAcceleratorYnnpackDef` plus `set_enable_ynnpack`. That is linkage, not a dispatch trace. No failure is attributed to a kernel.

## 7. Cancellation prototype

[src/apps/worker/lib/runtime/diagnostics/a51_rca_isolated_process.dart](src/apps/worker/lib/runtime/diagnostics/a51_rca_isolated_process.dart) is not referenced by assignment. The parent starts `requestCancel` and does not wait for it. `kill` still runs. Tests without a phone cover:

- cancellation that never returns, while a watchdog tick still runs
- an inference hang, with a second start rejected while the first is active
- process exit code 9
- a second terminal line counted and not treated as a new result
- a terminal line for another epoch ignored
- a failed kill refusing the next start
- two failures putting that model hash in cooldown

This is an in-process supervisor with a fake child. It is not an Android `:inference` process and it is not enabled in production.

## 8. Device results

`adb devices -l` in the previous phase listed no devices. No phone was attached for this phase. Every A51 and A53 timing, thermal sample, and token latency is **NOT RUN**.

## 9. Verification

| Check | Result |
| --- | --- |
| `flutter analyze lib/runtime/diagnostics test/runtime/exynos_9611_and_isolation_test.dart` | no issues |
| `flutter test` of `a51_gemma_rca_test.dart` and `exynos_9611_and_isolation_test.dart` | passed |
| `bash tools/a51-rca/build_native.sh` | host 0.14 probe and Android arm64 link |
| `bash tools/a51-rca/fetch_020.sh` plus the 0.20 compile in the README | checksums matched; host probe and Android arm64 link |
| `./gradlew :app:compileDebugKotlin` | blocked, section 1 |
| Model inference on a phone | NOT RUN |

Production behavior stays on LiteRT-LM 0.14.0 CPU until a phone A/B run shows a configuration that should change it.
