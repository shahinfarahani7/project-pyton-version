#!/usr/bin/env bash
# Release update signed with the keystore in android/key.properties.
# The init script is the same one that completed the diagnostic debug build.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
APP="$ROOT/src/apps/worker"
INIT="$ROOT/tools/a51-rca/aliyun-repos.init.gradle"
LOG="$ROOT/tools/a51-rca/logs/gradle-update-apk.log"
mkdir -p "$ROOT/tools/a51-rca/logs" "$ROOT/dist/android-worker"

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
  flutter build apk --release \
  --dart-define=WORKER_A51_RCA=true \
  --dart-define=EDGEMINT_WORKER_BASE_URL=https://fibonai.app/worker \
  --dart-define=EDGEMINT_API_BASE_URL=https://fibonai.app \
  --dart-define=WORKER_MODEL_PACKAGE_ENABLED=true \
  --dart-define=WORKER_MODEL_PACKAGE_BASE_URL=https://fibonai.app/model-packages/gemma-4-e4b-it/v1/ \
  --target-platform android-arm64 \
  > "$LOG" 2>&1
echo "log=$LOG"
tail -20 "$LOG"
