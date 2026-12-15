#!/usr/bin/env bash
# Copy version-matched Android ARM64 diagnostics into separate directories.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
DEPLOY="$ROOT/tools/a51-rca/deploy"
LIB014="${LITERT_014_ANDROID_DIR:-$HOME/.cache/flutter_gemma/native/android_arm64}"
LIB020="$ROOT/tools/a51-rca/third_party/litertlm-0.20.2-a/android_arm64"
OUT="$ROOT/tools/a51-rca/out"

rm -rf "$DEPLOY/014" "$DEPLOY/020"
mkdir -p "$DEPLOY/014" "$DEPLOY/020"

cp "$OUT/a51_rca_014_android_arm64" "$DEPLOY/014/a51_rca_014"
cp "$LIB014/libLiteRtLm.so" "$DEPLOY/014/libLiteRtLm.so"
cp "$LIB014/libGemmaModelConstraintProvider.so" "$DEPLOY/014/libGemmaModelConstraintProvider.so"

cp "$OUT/a51_rca_020_android_arm64" "$DEPLOY/020/a51_rca_020"
cp "$LIB020/libLiteRtLm.so" "$DEPLOY/020/libLiteRtLm.so"

# GPU, OpenCL, WebGPU, and QNN libraries stay out of both directories.
if find "$DEPLOY" -name 'libLiteRtGpu*' -o -name 'libQnn*' -o -name 'libLiteRtOpenCl*' | grep -q .; then
  echo "refusing to package GPU or NPU libraries" >&2
  exit 1
fi

(
  cd "$DEPLOY"
  find 014 020 -type f -print0 | sort -z | xargs -0 sha256sum
) > "$ROOT/tools/a51-rca/SHA256SUMS"
cat "$ROOT/tools/a51-rca/SHA256SUMS"
