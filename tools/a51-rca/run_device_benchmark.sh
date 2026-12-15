#!/usr/bin/env bash
# Run one native diagnostic on an attached phone.
# Device inference is not started unless --serial and --case are set.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
SERIAL=""
CASE_ID=""
MODEL_SRC=""
TIMEOUT_SECONDS=480
PRODUCTION_THRESHOLD_SECONDS=120
CANONICAL_SHA=0b2a8980ce155fd97673d8e820b4d29d9c7d99b8fa6806f425d969b145bd52e0
CANONICAL_BYTES=3659530240
MIN_SDK=30

usage() {
  echo "Usage: $0 --serial SERIAL --case T01|T02|T03|T04 [--model-src HOST_FILE]" >&2
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --serial) SERIAL="${2:-}"; shift 2 ;;
    --case) CASE_ID="${2:-}"; shift 2 ;;
    --model-src) MODEL_SRC="${2:-}"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown argument: $1" >&2; usage; exit 2 ;;
  esac
done

if [[ -z "$SERIAL" || -z "$CASE_ID" ]]; then
  usage
  exit 2
fi

case "$CASE_ID" in
  T01) RUNTIME=014; CONTEXT=1536; EXPECT='A53|SM-A536' ;;
  T02) RUNTIME=014; CONTEXT=1536; EXPECT='A51|SM-A515' ;;
  T03) RUNTIME=014; CONTEXT=1024; EXPECT='A51|SM-A515' ;;
  T04) RUNTIME=020; CONTEXT=1536; EXPECT='A51|SM-A515' ;;
  *) echo "unsupported case $CASE_ID" >&2; exit 2 ;;
esac

if [[ "$CONTEXT" -lt 1024 ]]; then
  echo "context below 1024 is refused" >&2
  exit 3
fi

adb -s "$SERIAL" get-state >/dev/null
MODEL="$(adb -s "$SERIAL" shell getprop ro.product.model | tr -d '\r')"
SDK="$(adb -s "$SERIAL" shell getprop ro.build.version.sdk | tr -d '\r')"
ABI="$(adb -s "$SERIAL" shell getprop ro.product.cpu.abi | tr -d '\r')"
MEM="$(adb -s "$SERIAL" shell cat /proc/meminfo | awk '/MemTotal/{print $2}')"

if [[ "$ABI" != "arm64-v8a" ]]; then
  echo "ABI $ABI is not arm64-v8a" >&2
  exit 3
fi
if [[ "$SDK" -lt "$MIN_SDK" ]]; then
  echo "Android SDK $SDK is below $MIN_SDK" >&2
  exit 3
fi
if ! printf '%s\n' "$MODEL" | grep -Eq "$EXPECT"; then
  echo "case $CASE_ID expected $EXPECT but device is $MODEL" >&2
  exit 3
fi

REMOTE="/data/local/tmp/a51-rca/$RUNTIME"
LOCK="$REMOTE/lock"
COOL="$REMOTE/cooldown-until"
CACHE="$REMOTE/cache-${CASE_ID}-$(date +%s)"
LOCAL_PKG="$ROOT/tools/a51-rca/deploy/$RUNTIME"
LOG_DIR="$ROOT/tools/a51-rca/logs"
mkdir -p "$LOG_DIR"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
LOG="$LOG_DIR/${CASE_ID}-${STAMP}"

if [[ ! -d "$LOCAL_PKG" ]]; then
  echo "missing $LOCAL_PKG; run package_native.sh" >&2
  exit 2
fi

adb -s "$SERIAL" shell "mkdir -p '$REMOTE'"
if ! adb -s "$SERIAL" shell "mkdir '$LOCK'" >/dev/null 2>&1; then
  echo "another diagnostic holds $LOCK" >&2
  exit 3
fi
cleanup() {
  adb -s "$SERIAL" shell "rmdir '$LOCK'" >/dev/null 2>&1 || true
}
trap cleanup EXIT

NOW="$(date +%s)"
UNTIL="$(adb -s "$SERIAL" shell "cat '$COOL' 2>/dev/null" | tr -d '\r' || true)"
if [[ -n "$UNTIL" && "$NOW" -lt "$UNTIL" ]]; then
  echo "cooldown until $UNTIL" >&2
  exit 3
fi

THERMAL="$(adb -s "$SERIAL" shell dumpsys thermalservice 2>/dev/null | tr -d '\r' || true)"
if [[ -z "$THERMAL" ]]; then
  echo "thermal status is unreadable; refusing to start" >&2
  exit 3
fi
if printf '%s\n' "$THERMAL" | grep -Eq 'THERMAL_STATUS_(CRITICAL|EMERGENCY|SHUTDOWN)|status=critical'; then
  echo "thermal status blocks the run" >&2
  exit 3
fi

AVAIL_KB="$(adb -s "$SERIAL" shell "df -k /data/local/tmp | awk 'NR==2{print \$4}'" | tr -d '\r')"
NEED_KB=$((CANONICAL_BYTES / 1024 + 1048576))
if [[ -z "$AVAIL_KB" || "$AVAIL_KB" -lt "$NEED_KB" ]]; then
  echo "not enough free space in /data/local/tmp ($AVAIL_KB KB)" >&2
  exit 3
fi

REMOTE_MODEL="$REMOTE/gemma-4-E4B-it.litertlm"
REMOTE_SIZE="$(adb -s "$SERIAL" shell "wc -c < '$REMOTE_MODEL' 2>/dev/null" | tr -d '[:space:]' || true)"
REMOTE_SHA="$(adb -s "$SERIAL" shell "sha256sum '$REMOTE_MODEL' 2>/dev/null || toybox sha256sum '$REMOTE_MODEL'" | awk '{print $1}' | tr -d '\r' || true)"
if [[ "$REMOTE_SIZE" != "$CANONICAL_BYTES" || "$REMOTE_SHA" != "$CANONICAL_SHA" ]]; then
  if [[ -z "$MODEL_SRC" ]]; then
    echo "on-device model is missing or does not match the production digest" >&2
    echo "pass --model-src after verifying the host file yourself" >&2
    exit 3
  fi
  HOST_SIZE="$(wc -c < "$MODEL_SRC" | tr -d '[:space:]')"
  HOST_SHA="$(sha256sum "$MODEL_SRC" | awk '{print $1}')"
  if [[ "$HOST_SIZE" != "$CANONICAL_BYTES" || "$HOST_SHA" != "$CANONICAL_SHA" ]]; then
    echo "host model does not match the production artifact" >&2
    exit 3
  fi
  adb -s "$SERIAL" push "$MODEL_SRC" "$REMOTE_MODEL"
  REMOTE_SHA="$(adb -s "$SERIAL" shell "sha256sum '$REMOTE_MODEL' || toybox sha256sum '$REMOTE_MODEL'" | awk '{print $1}' | tr -d '\r')"
  REMOTE_SIZE="$(adb -s "$SERIAL" shell "wc -c < '$REMOTE_MODEL'" | tr -d '[:space:]')"
  if [[ "$REMOTE_SIZE" != "$CANONICAL_BYTES" || "$REMOTE_SHA" != "$CANONICAL_SHA" ]]; then
    echo "pushed model failed verification" >&2
    exit 3
  fi
fi

adb -s "$SERIAL" push "$LOCAL_PKG/." "$REMOTE/"
adb -s "$SERIAL" shell "chmod 755 '$REMOTE'/a51_rca_*"
adb -s "$SERIAL" shell "mkdir -p '$CACHE'"

if [[ "$RUNTIME" == "014" ]]; then
  BIN="./a51_rca_014"
  ARGS="--lib ./libLiteRtLm.so --model '$REMOTE_MODEL' --context $CONTEXT --output 1 --cache '$CACHE' --mode sync"
else
  BIN="./a51_rca_020"
  ARGS="--lib ./libLiteRtLm.so --model '$REMOTE_MODEL' --context $CONTEXT --output 1 --cache '$CACHE'"
fi

set +e
adb -s "$SERIAL" shell "cd '$REMOTE' && LD_LIBRARY_PATH='$REMOTE' timeout $TIMEOUT_SECONDS $BIN $ARGS" \
  > "$LOG.stdout" 2> "$LOG.stderr"
EXIT_CODE=$?
set -e
adb -s "$SERIAL" shell "pkill -x a51_rca_014; pkill -x a51_rca_020" >/dev/null 2>&1 || true
if [[ "$EXIT_CODE" -ne 0 ]]; then
  echo "$((NOW + 600))" | adb -s "$SERIAL" shell "cat > '$COOL'"
fi

python3 - "$LOG" "$EXIT_CODE" "$CASE_ID" "$RUNTIME" "$CONTEXT" "$MODEL" "$SDK" "$ABI" "$MEM" "$PRODUCTION_THRESHOLD_SECONDS" "$TIMEOUT_SECONDS" << 'PY'
import json, pathlib, sys
log, exit_code, case_id, runtime, context, model, sdk, abi, mem, threshold, timeout = sys.argv[1:]
stdout = pathlib.Path(log + ".stdout").read_text(errors="replace")
stderr = pathlib.Path(log + ".stderr").read_text(errors="replace")
marks = {}
for line in stderr.splitlines():
    parts = line.split()
    if len(parts) == 3 and parts[0] == "MARK":
        marks[parts[1]] = int(parts[2])
prefill = None
if "PREFILL_START" in marks and "PREFILL_END" in marks:
    prefill = marks["PREFILL_END"] - marks["PREFILL_START"]
record = {
    "schema": "a51-rca-benchmark-v2",
    "case": case_id,
    "deviceExecution": "adb",
    "exitCode": int(exit_code),
    "deviceModel": model,
    "androidSdk": int(sdk),
    "abi": abi,
    "memTotalKb": int(mem) if mem else None,
    "runtime": "0.14.0" if runtime == "014" else "0.20.2",
    "backendRequested": "cpu",
    "contextTokensRequested": int(context),
    "contextTokensEffective": None,
    "threadsRequested": None,
    "threadsEffective": "native-default",
    "outputLimitRequested": 1,
    "outputTokenIdsSupported": False,
    "productionPrefillThresholdSeconds": int(threshold),
    "diagnosticDeadlineSeconds": int(timeout),
    "prefillMicroseconds": prefill,
    "exceededProductionPrefillThreshold": None if prefill is None else prefill > int(threshold) * 1000000,
    "marks": marks,
    "stdout": stdout,
    "stderr": stderr,
}
path = pathlib.Path(log + ".json")
path.write_text(json.dumps(record, indent=2) + "\n")
print(path)
PY
exit "$EXIT_CODE"
