# Galaxy A51 CPU diagnostic builds

These tools do not change the worker's `flutter_gemma` or `flutter_gemma_litertlm` pins.

## A. Flutter integration, LiteRT-LM 0.14.0

From `src/apps/worker`:

```bash
flutter test test/runtime/a51_gemma_rca_test.dart test/runtime/exynos_9611_and_isolation_test.dart
```

A device run of the same engine requires a debug build that calls `runGalaxyA51Rca` with `--dart-define=WORKER_A51_RCA=true`. The production assignment path does not call it. Context values below 1024 are refused. Context 2048 runs only after a 1024 or 1536 baseline succeeds in that harness call.

## B. Native 0.14.0

```bash
bash tools/a51-rca/build_native.sh
```

This compiles:

- `tools/a51-rca/out/a51_rca_014` for the host, linked to the cached `linux_x86_64` `libLiteRtLm.so`
- `tools/a51-rca/out/a51_rca_014_android_arm64` with NDK r28 `aarch64-linux-android30-clang` when that compiler and the cached Android library exist

Symbol probe, no model load:

```bash
LD_LIBRARY_PATH="$HOME/.cache/flutter_gemma/native/linux_x86_64" \
  tools/a51-rca/out/a51_rca_014 --probe-symbols \
  --lib "$HOME/.cache/flutter_gemma/native/linux_x86_64/libLiteRtLm.so"
```

The Android executable is not run on an x86_64 host. A device run also needs the matching `libLiteRtLm.so` on `LD_LIBRARY_PATH` and the production model path. `--threads` is rejected. Context below 1024 is rejected.

## C. Native 0.20.2-a

```bash
bash tools/a51-rca/fetch_020.sh
```

The script checks these SHA-256 values from `litertlm_dart` 0.20.2+1:

- `litertlm-android_arm64.tar.gz` `2c6135d8c54244ef760d7d30e46d5176baf348343a2896a99af70d2f51bfbf83`
- `litertlm-linux_x86_64.tar.gz` `6ed62f668096b59f8cf11c7dccf207f2d7b98d88368e09bcc219ec282df87e27`

Headers come from that same pub package. Compile against those headers only:

```bash
INC=tools/a51-rca/third_party/litertlm-0.20.2-a/headers
LIB=tools/a51-rca/third_party/litertlm-0.20.2-a/linux_x86_64
gcc -O2 -Wall -Wextra -o tools/a51-rca/out/a51_rca_020 \
  tools/a51-rca/native/020/main.c -I"$INC" -L"$LIB" -lLiteRtLm -ldl -Wl,-rpath,"$PWD/$LIB"
"$HOME/Android/Sdk/ndk/28.2.13676358/toolchains/llvm/prebuilt/linux-x86_64/bin/aarch64-linux-android30-clang" \
  -O2 -Wall -Wextra -o tools/a51-rca/out/a51_rca_020_android_arm64 \
  tools/a51-rca/native/020/main.c -I"$INC" \
  -Ltools/a51-rca/third_party/litertlm-0.20.2-a/android_arm64 -lLiteRtLm -ldl
```

Do not point the 0.14 Dart bindings at the 0.20 library. The bool speculative-decoding setter is deprecated in this header; the binary still exports it, and the diagnostic calls it with false.

## Model

Every inference path must use `gemma-4-E4B-it.litertlm`, 3659530240 bytes, SHA-256 `0b2a8980ce155fd97673d8e820b4d29d9c7d99b8fa6806f425d969b145bd52e0`. The harnesses refuse a different size or digest when they check identity. The native binaries do not hash the file themselves; the caller must.

## Pilot update without ADB

`dist/android-worker/FibonAi-5.0.23-40218.apk` is version 5.0.23 (40218), package `io.edgemint.edgemint_worker`, signed with certificate SHA-256 `83da58af77fd8b08bc59ce6f49f3547c64921ae4aef2e3eedda91718277247c5`. The installed stage release is 5.0.22 (40217). Open the APK on the phone. Do not uninstall and do not clear storage. Profile, **Runtime diagnostics**, then **Run CPU baseline** or **Run reduced context**, then **Export and share**. Runtime comparison (LiteRT-LM 0.20.2) is blocked in this APK. Details are in `Galaxy_A51_Diagnostic_Update_Report.md`.

## Install and run

`adb devices -l` on this host on 2026-12-15 listed no devices. No benchmark was run.

The native baseline does not install, uninstall, or clear the worker app, and it does not replace the app-private model. It uses `/data/local/tmp/a51-rca/014` only.

```bash
adb devices -l
bash tools/a51-rca/run_device_benchmark.sh \
  --serial SERIAL \
  --case T02 \
  --model-src /absolute/path/gemma-4-E4B-it.litertlm
```

T02 is LiteRT-LM 0.14.0, CPU, context 1536, one output token, synchronous prefill and decode. The script refuses any file other than 3659530240 bytes and SHA-256 `0b2a8980ce155fd97673d8e820b4d29d9c7d99b8fa6806f425d969b145bd52e0`. It also refuses a device that is not arm64, below Android API 30, or whose model string is not A51/SM-A515. Do not run `adb uninstall` or `pm clear` if the push fails.

The diagnostic APK is `dist/android-worker/worker-a51-rca-debug.apk`, package `io.edgemint.edgemint_worker`, Android debug certificate SHA-256 `83da58af77fd8b08bc59ce6f49f3547c64921ae4aef2e3eedda91718277247c5`.

```bash
adb install -r dist/android-worker/worker-a51-rca-debug.apk
```

`-r` keeps application data. If Android reports `INSTALL_FAILED_UPDATE_INCOMPATIBLE`, stop. Do not uninstall the installed app. The diagnostic home screen title is `A51 CPU diagnostic`. Type the path of the existing model and press `Context 1536`. Leave `Context 2048` until that baseline succeeds. That screen does not claim an assignment, open a lease, or call settlement.

## Output

Benchmark records use schema `a51-rca-benchmark-v2`. Symbol probes use `a51-rca-symbols-v2`. Isolation tests use `a51-rca-isolation-v2`. A missing stage stays absent. `deviceExecution` is `NOT_RUN` until a phone produces the record.
