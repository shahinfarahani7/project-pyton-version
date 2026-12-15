#!/usr/bin/env bash
# Build the diagnostic APK without editing the Flutter SDK.
# The init script adds the Aliyun mirror to every settings object, including
# the Flutter tools included build.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
APP="$ROOT/src/apps/worker"
INIT="$ROOT/tools/a51-rca/aliyun-repos.init.gradle"
LOG="$ROOT/tools/a51-rca/logs/gradle-diagnostic-apk.log"
mkdir -p "$ROOT/tools/a51-rca/logs"

BASELINE_SRC="$APP/build/app/outputs/flutter-apk/app-debug.apk"
BASELINE_DST="$ROOT/dist/android-worker/worker-baseline-debug.apk"
mkdir -p "$ROOT/dist/android-worker"
if [[ -f "$BASELINE_SRC" && ! -f "$BASELINE_DST" ]]; then
  cp -n "$BASELINE_SRC" "$BASELINE_DST"
  echo "preserved baseline $BASELINE_DST"
fi

GRADLEW="$APP/android/gradlew"
if [[ ! -f "$GRADLEW.real" ]]; then
  cp "$GRADLEW" "$GRADLEW.real"
fi
cat > "$GRADLEW" << EOF
#!/usr/bin/env bash
exec "\$(dirname "\$0")/gradlew.real" --init-script "$INIT" "\$@"
EOF
chmod +x "$GRADLEW"
restore_gradlew() {
  if [[ -f "$GRADLEW.real" ]]; then
    mv "$GRADLEW.real" "$GRADLEW"
  fi
}
trap restore_gradlew EXIT

cd "$APP"
env -u http_proxy -u https_proxy -u HTTP_PROXY -u HTTPS_PROXY \
  -u ALL_PROXY -u all_proxy \
  flutter build apk --debug \
  --dart-define=WORKER_A51_RCA=true \
  --target-platform android-arm64 \
  > "$LOG" 2>&1
echo "log=$LOG"
rg -n "a51-rca|annotation-jvm-1.9.1|gradle-8.11.1|BUILD SUCCESSFUL|BUILD FAILED" "$LOG" | tail -80
