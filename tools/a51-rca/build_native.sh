#!/usr/bin/env bash
# Build the isolated native diagnostics. Does not change the Flutter pin.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
OUT="$ROOT/tools/a51-rca/out"
CACHE014="${LITERT_014_LIB_DIR:-$HOME/.cache/flutter_gemma/native}"
mkdir -p "$OUT"

probe() {
  local bin="$1"
  local lib="$2"
  local runtime="$3"
  if [[ ! -x "$bin" || ! -f "$lib" ]]; then
    echo "{\"schema\":\"a51-rca-symbols-v2\",\"runtime\":\"$runtime\",\"built\":false}"
    return 0
  fi
  sha="$(sha256sum "$lib" | awk '{print $1}')"
  echo "sha256 $runtime $sha" >&2
  LD_LIBRARY_PATH="$(dirname "$lib")" "$bin" --probe-symbols --lib "$lib"
}

CC014="${CC:-gcc}"
INC014="${LITERT_014_INCLUDE:-$HOME/.pub-cache/hosted/pub.dev/flutter_gemma_litertlm-1.3.1/native/litert_lm/include}"
LIB014="$CACHE014/linux_x86_64/libLiteRtLm.so"
if [[ -f "$LIB014" && -f "$INC014/engine.h" ]]; then
  "$CC014" -O2 -Wall -Wextra -o "$OUT/a51_rca_014" \
    "$ROOT/tools/a51-rca/native/014/main.c" \
    -I"$INC014" -L"$CACHE014/linux_x86_64" -lLiteRtLm -ldl \
    -Wl,-rpath,"$CACHE014/linux_x86_64"
  probe "$OUT/a51_rca_014" "$LIB014" "0.14.0"
else
  echo "0.14 linux library or header missing" >&2
fi

NDK="${ANDROID_NDK_HOME:-$HOME/Android/Sdk/ndk/28.2.13676358}"
ANDROID_CC="$NDK/toolchains/llvm/prebuilt/linux-x86_64/bin/aarch64-linux-android30-clang"
ANDROID_LIB="$CACHE014/android_arm64/libLiteRtLm.so"
if [[ -x "$ANDROID_CC" && -f "$ANDROID_LIB" && -f "$INC014/engine.h" ]]; then
  "$ANDROID_CC" -O2 -Wall -Wextra -o "$OUT/a51_rca_014_android_arm64" \
    "$ROOT/tools/a51-rca/native/014/main.c" \
    -I"$INC014" -L"$CACHE014/android_arm64" -lLiteRtLm -ldl
  file "$OUT/a51_rca_014_android_arm64" >&2 || true
  sha256sum "$ANDROID_LIB" >&2
else
  echo "android arm64 0.14 cross compile skipped" >&2
fi

echo "0.20.2 build is fetch_020.sh; it is not linked into the Flutter app."
