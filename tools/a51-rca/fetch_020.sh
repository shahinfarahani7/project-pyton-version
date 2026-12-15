#!/usr/bin/env bash
# Fetch LiteRT-LM 0.20.2-a archives and compile the 0.20 diagnostic if the
# Android or Linux library and headers are present. Does not replace 0.14.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
DEST="$ROOT/tools/a51-rca/third_party/litertlm-0.20.2-a"
mkdir -p "$DEST"
fetch() {
  local name="$1"
  local sha="$2"
  local url="https://github.com/DenisovAV/flutter_edge_ai/releases/download/native-v0.20.2-a/$name"
  local file="$DEST/$name"
  if [[ ! -f "$file" ]]; then
    env -u http_proxy -u https_proxy -u HTTP_PROXY -u HTTPS_PROXY -u ALL_PROXY -u all_proxy \
      curl -fL --retry 2 --max-time 180 -o "$file" "$url"
  fi
  echo "$sha  $file" | sha256sum -c -
}
fetch litertlm-android_arm64.tar.gz \
  2c6135d8c54244ef760d7d30e46d5176baf348343a2896a99af70d2f51bfbf83
fetch litertlm-linux_x86_64.tar.gz \
  6ed62f668096b59f8cf11c7dccf207f2d7b98d88368e09bcc219ec282df87e27
mkdir -p "$DEST/android_arm64" "$DEST/linux_x86_64" "$DEST/headers"
tar -xzf "$DEST/litertlm-android_arm64.tar.gz" -C "$DEST/android_arm64"
tar -xzf "$DEST/litertlm-linux_x86_64.tar.gz" -C "$DEST/linux_x86_64"
if [[ ! -f "$DEST/headers/c/engine.h" ]]; then
  tmp="$(mktemp -d)"
  env -u http_proxy -u https_proxy -u HTTP_PROXY -u HTTPS_PROXY -u ALL_PROXY -u all_proxy \
    curl -fL --max-time 120 -o "$tmp/pkg.tgz" \
    "https://pub.dev/api/archives/litertlm_dart-0.20.2+1.tar.gz"
  tar -xzf "$tmp/pkg.tgz" -C "$tmp"
  mkdir -p "$DEST/headers"
  cp -a "$tmp/native/litert_lm/include/." "$DEST/headers/"
  rm -rf "$tmp"
fi
echo "0.20.2-a archives verified"
