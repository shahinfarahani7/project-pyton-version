#!/usr/bin/env bash
# Fast-forward only. The checkout keeps local edits and untracked files, so this
# agent never resets, checks out, cleans, or stashes.
set -euo pipefail

print_apk=""
dry_run=0
force=0
github_token=""
work_dir=""

REPO=""
CHECKOUT=""
CONFIG_DIR=""
STATE_DIR=""
APK_DIR=""
APK_CONTAINER_DIR=""
EXPECTED_CERT_SHA256=""
PUBLIC_BASE=""

commit=""
short=""
tag=""
version_name=""
version_code=""
apk_file=""
apk_sha=""
apk_size=""
apk_action=""
current_code=""
current_sha=""
container_apk=""

declare -a CURL_BASE=()
declare -a app_services=()
# These stay running as they are. compose config --services also lists them,
# but they are mail, database, and object storage rather than this repo's apps.
protected_services=(
  edge
  mailer
  mailpit
  minio
  postgresql
  postgresql-init
  postgresql-seed
  webmail
)

log() {
  printf '%s stage-agent: %s\n' "$(date -u +'%Y-%m-%dT%H:%M:%SZ')" "$*"
}

die() {
  log "$*"
  exit 1
}

usage() {
  printf '%s\n' "usage: edgemint-stage-agent.sh [--dry-run] [--force] [--print-apk-cert FILE]"
}

cleanup() {
  if [[ -n "${work_dir}" ]]; then
    rm -rf -- "$work_dir"
  fi
}

parse_args() {
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --dry-run)
        dry_run=1
        ;;
      --force)
        force=1
        ;;
      --print-apk-cert)
        if [[ $# -lt 2 || -z "$2" ]]; then
          die "--print-apk-cert requires a file"
        fi
        print_apk="$2"
        shift
        ;;
      -h|--help)
        usage
        exit 0
        ;;
      *)
        usage >&2
        die "unknown argument: $1"
        ;;
    esac
    shift
  done
}

load_config() {
  local env_file="/etc/edgemint/stage-agent.env"
  if [[ -f "$env_file" ]]; then
    # shellcheck disable=SC1090
    source "$env_file"
    set -euo pipefail
  fi
  set +a
  github_token="${GITHUB_TOKEN:-}"
  unset GITHUB_TOKEN || true
  set -euo pipefail
  if [[ "$github_token" == *$'\n'* || "$github_token" == *$'\r'* ]]; then
    die "GITHUB_TOKEN must be a single line"
  fi

  : "${REPO:=shahinfarahani7/project-pyton-version}"
  : "${CHECKOUT:=/opt/edgemint}"
  : "${CONFIG_DIR:=/opt/edgemint-config}"
  : "${STATE_DIR:=/var/lib/edgemint-stage}"
  : "${APK_DIR:=/opt/edgemint/dist/android-worker}"
  : "${APK_CONTAINER_DIR:=/var/edgemint/worker-app}"
  : "${EXPECTED_CERT_SHA256:=83da58af77fd8b08bc59ce6f49f3547c64921ae4aef2e3eedda91718277247c5}"
  : "${PUBLIC_BASE:=https://fibonai.app}"

  EXPECTED_CERT_SHA256="${EXPECTED_CERT_SHA256,,}"
  PUBLIC_BASE="${PUBLIC_BASE%/}"

  if [[ ! "$REPO" =~ ^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$ ]]; then
    die "REPO must look like owner/name"
  fi
  require_absolute_path CHECKOUT "$CHECKOUT"
  require_absolute_path CONFIG_DIR "$CONFIG_DIR"
  require_absolute_path STATE_DIR "$STATE_DIR"
  require_absolute_path APK_DIR "$APK_DIR"
  require_absolute_path APK_CONTAINER_DIR "$APK_CONTAINER_DIR"
  if [[ "$CHECKOUT" == "/" || "$APK_DIR" == "/" || "$CONFIG_DIR" == "/" || "$STATE_DIR" == "/" ]]; then
    die "refusing to use / as a working path"
  fi
  if [[ ! "$EXPECTED_CERT_SHA256" =~ ^[0-9a-f]{64}$ ]]; then
    die "EXPECTED_CERT_SHA256 must be 64 hex characters"
  fi
  if [[ ! "$PUBLIC_BASE" =~ ^https://[A-Za-z0-9.-]+(:[0-9]+)?$ ]]; then
    die "PUBLIC_BASE must be an https origin"
  fi
}

require_absolute_path() {
  local name="$1"
  local value="$2"
  if [[ "$value" != /* || "$value" == *".."* || "$value" =~ [[:space:]] ]]; then
    die "${name} must be an absolute path without '..'"
  fi
}

require_command() {
  if ! command -v "$1" >/dev/null 2>&1; then
    die "required command not found: $1"
  fi
}

acquire_lock() {
  mkdir -p -- "$STATE_DIR"
  exec 9>"${STATE_DIR}/agent.lock"
  if ! flock -n 9; then
    exit 0
  fi
}

prepare_temp() {
  work_dir=$(mktemp -d)
  case "$work_dir" in
    /tmp/*|/var/tmp/*) ;;
    *) die "refusing unexpected temp directory" ;;
  esac
  trap cleanup EXIT
}

init_curl() {
  CURL_BASE=(-fL --retry 5 --retry-delay 2 --retry-connrefused --connect-timeout 20)
  if curl --help all 2>/dev/null | grep -q -- '--retry-all-errors'; then
    CURL_BASE+=(--retry-all-errors)
  fi
}

curl_gh() {
  local -a args
  args=("${CURL_BASE[@]}")
  if [[ -n "$github_token" ]]; then
    args+=(-H "Authorization: Bearer ${github_token}")
  fi
  curl "${args[@]}" "$@"
}

require_https_url() {
  local url="$1"
  if [[ "$url" != https://* || "$url" =~ [[:space:]] || "$url" == *\'* || "$url" == *\"* ]]; then
    die "refusing asset URL that is not a plain https URL"
  fi
}

apk_cert_sha256() {
  python3 - "$1" <<'PY'
import hashlib
import subprocess
import struct
import sys
import zipfile

V2_ID = 0x7109871A
V3_ID = 0xF05368C0


def fail(message):
    print("stage-agent: " + message, file=sys.stderr)
    raise SystemExit(1)


def run_openssl(args, payload):
    proc = subprocess.run(
        ["openssl", *args],
        input=payload,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", "replace").strip()
        fail(detail or "openssl failed")
    return proc.stdout


def ensure_x509(der):
    if not der or der[0] != 0x30:
        fail("signer certificate is not a DER SEQUENCE")
    run_openssl(["x509", "-inform", "DER", "-noout"], der)


def sha256_der(der):
    ensure_x509(der)
    return hashlib.sha256(der).hexdigest()


def first_pem_cert(pem_bytes):
    start = pem_bytes.find(b"-----BEGIN CERTIFICATE-----")
    end = pem_bytes.find(b"-----END CERTIFICATE-----")
    if start < 0 or end < start:
        fail("openssl pkcs7 did not return a certificate")
    end += len(b"-----END CERTIFICATE-----")
    return pem_bytes[start:end] + b"\n"


def pkcs7_cert_sha256(blobs):
    digests = []
    for blob in blobs:
        pem = run_openssl(["pkcs7", "-inform", "DER", "-print_certs"], blob)
        der = run_openssl(["x509", "-outform", "DER"], first_pem_cert(pem))
        digests.append(hashlib.sha256(der).hexdigest())
    if len(set(digests)) != 1:
        fail("META-INF signature files do not share one certificate")
    return digests[0]


def v1_signature_blobs(path):
    try:
        archive = zipfile.ZipFile(path)
    except zipfile.BadZipFile:
        return None
    names = []
    try:
        for name in archive.namelist():
            upper = name.upper()
            if not upper.startswith("META-INF/"):
                continue
            leaf = name.split("/", 1)[1]
            if "/" in leaf or "." not in leaf:
                continue
            if upper.rsplit(".", 1)[-1] in {"RSA", "EC", "DSA"}:
                names.append(name)
        names.sort()
        return [archive.read(name) for name in names]
    finally:
        archive.close()


def u32(buf, offset):
    if offset + 4 > len(buf):
        fail("truncated APK signing block length")
    return struct.unpack_from("<I", buf, offset)[0], offset + 4


def find_eocd(data):
    if len(data) < 22:
        fail("APK is too small to contain a ZIP directory")
    start = max(0, len(data) - (65535 + 22))
    pos = len(data) - 22
    while pos >= start:
        if data[pos:pos + 4] == b"PK\x05\x06":
            comment_len = struct.unpack_from("<H", data, pos + 20)[0]
            if pos + 22 + comment_len == len(data):
                cd_size = struct.unpack_from("<I", data, pos + 12)[0]
                cd_offset = struct.unpack_from("<I", data, pos + 16)[0]
                return cd_offset, cd_size, pos
        pos -= 1
    fail("ZIP end of central directory not found")


def zip64_cd_offset(data, eocd_pos, cd_offset, cd_size):
    if cd_offset != 0xFFFFFFFF and cd_size != 0xFFFFFFFF:
        return cd_offset
    loc = eocd_pos - 20
    if loc < 0 or data[loc:loc + 4] != b"PK\x06\x07":
        fail("ZIP64 end-of-central-directory locator is missing")
    z64_off = struct.unpack_from("<Q", data, loc + 8)[0]
    if z64_off + 56 > len(data) or data[z64_off:z64_off + 4] != b"PK\x06\x06":
        fail("ZIP64 end of central directory is missing")
    return struct.unpack_from("<Q", data, z64_off + 48)[0]


def signing_block_pairs(data):
    cd_offset, cd_size, eocd_pos = find_eocd(data)
    cd_offset = zip64_cd_offset(data, eocd_pos, cd_offset, cd_size)
    if cd_offset < 32 or cd_offset > len(data):
        fail("central directory offset is outside the APK")
    if data[cd_offset - 16:cd_offset] != b"APK Sig Block 42":
        return None
    size_tail = struct.unpack_from("<Q", data, cd_offset - 24)[0]
    block_start = cd_offset - size_tail - 8
    if block_start < 0 or block_start + 8 > len(data):
        fail("APK Signing Block size is out of range")
    size_head = struct.unpack_from("<Q", data, block_start)[0]
    if size_head != size_tail:
        fail("APK Signing Block size fields do not match")
    pairs = data[block_start + 8:cd_offset - 24]
    parsed = {}
    pos = 0
    while pos < len(pairs):
        if pos + 8 > len(pairs):
            fail("truncated APK Signing Block pair")
        pair_len = struct.unpack_from("<Q", pairs, pos)[0]
        pos += 8
        if pair_len < 4 or pos + pair_len > len(pairs):
            fail("APK Signing Block pair length is invalid")
        pair_id = struct.unpack_from("<I", pairs, pos)[0]
        value = pairs[pos + 4:pos + pair_len]
        pos += pair_len
        parsed.setdefault(pair_id, value)
    if pos != len(pairs):
        fail("APK Signing Block has trailing bytes")
    return parsed


def first_signer_cert(value):
    signers_len, offset = u32(value, 0)
    if signers_len < 4 or offset + signers_len > len(value):
        fail("APK signer sequence is invalid")
    signers = value[offset:offset + signers_len]
    signer_len, soff = u32(signers, 0)
    if signer_len < 4 or soff + signer_len > len(signers):
        fail("APK signer record is invalid")
    signer = signers[soff:soff + signer_len]
    signed_len, doff = u32(signer, 0)
    if signed_len < 4 or doff + signed_len > len(signer):
        fail("APK signed-data record is invalid")
    signed = signer[doff:doff + signed_len]
    digests_len, doff = u32(signed, 0)
    if doff + digests_len > len(signed):
        fail("APK digest sequence is invalid")
    doff += digests_len
    certs_len, doff = u32(signed, doff)
    certs_end = doff + certs_len
    if certs_len < 4 or certs_end > len(signed):
        fail("APK certificate sequence is invalid")
    cert_len, doff = u32(signed, doff)
    if cert_len < 1 or doff + cert_len > certs_end:
        fail("APK signer certificate length is invalid")
    return signed[doff:doff + cert_len]


def signing_block_cert(data):
    # No apksigner here. v2 (0x7109871a) or v3 (0xf05368c0) keeps the signer
    # certificate in the APK Signing Block when META-INF has no PKCS#7 file.
    pairs = signing_block_pairs(data)
    if pairs is None:
        return None
    selected = []
    for scheme_id in (V2_ID, V3_ID):
        if scheme_id in pairs:
            selected.append(first_signer_cert(pairs[scheme_id]))
    if not selected:
        fail("APK Signing Block has neither a v2 nor a v3 signer")
    digest = sha256_der(selected[0])
    for cert in selected[1:]:
        if sha256_der(cert) != digest:
            fail("v2 and v3 signer certificates differ")
    return selected[0]


def main():
    if len(sys.argv) != 2:
        fail("certificate extraction requires one APK path")
    path = sys.argv[1]
    try:
        with open(path, "rb") as handle:
            data = handle.read()
    except OSError as exc:
        fail(str(exc))
    if not data:
        fail("APK is empty")
    v1_blobs = v1_signature_blobs(path)
    try:
        block_cert = signing_block_cert(data)
    except SystemExit:
        raise
    except Exception as exc:
        fail("APK Signing Block parse failed: " + str(exc))
    if v1_blobs:
        digest = pkcs7_cert_sha256(v1_blobs)
        if block_cert is not None and sha256_der(block_cert) != digest:
            fail("v1 certificate does not match the v2/v3 certificate")
        print(digest)
        return
    if v1_blobs is None and block_cert is None:
        fail("APK is not a ZIP and has no APK Signing Block")
    if block_cert is None:
        fail("APK has no v1 signature file and no APK Signing Block")
    print(sha256_der(block_cert))


if __name__ == "__main__":
    main()
PY
}

select_release() {
  python3 - "$1" "$2" <<'PY'
import datetime
import json
import sys

source = sys.argv[1]
dest = sys.argv[2]


def fail(message):
    print("stage-agent: " + message, file=sys.stderr)
    raise SystemExit(1)


def published_at(release):
    raw = release.get("published_at")
    if not raw:
        return None
    if not isinstance(raw, str):
        fail("release published_at is not a string")
    try:
        return datetime.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        fail("unparsable published_at: " + raw)


with open(source, encoding="utf-8") as handle:
    try:
        payload = json.load(handle)
    except json.JSONDecodeError as exc:
        fail("GitHub releases response is not JSON: " + str(exc))

if isinstance(payload, dict):
    message = payload.get("message") or "GitHub releases response was not a list"
    fail(str(message))
if not isinstance(payload, list):
    fail("GitHub releases response was not a list")

candidates = []
for release in payload:
    if not isinstance(release, dict) or release.get("draft"):
        continue
    tag = release.get("tag_name")
    if not isinstance(tag, str) or not tag.startswith("stage-"):
        continue
    if release.get("prerelease") not in (True, False):
        continue
    stamp = published_at(release)
    if stamp is None:
        continue
    candidates.append((stamp, tag, release))

if not candidates:
    with open(dest, "w", encoding="utf-8") as handle:
        json.dump({"status": "none"}, handle)
    raise SystemExit(0)

candidates.sort(key=lambda item: (item[0], item[1]))
chosen = candidates[-1][2]
assets = {}
for asset in chosen.get("assets") or []:
    if not isinstance(asset, dict):
        continue
    name = asset.get("name")
    url = asset.get("browser_download_url")
    if isinstance(name, str) and isinstance(url, str) and name and url:
        assets[name] = url
if "stage-release.json" not in assets:
    fail("newest stage release has no stage-release.json asset")

document = {
    "status": "ok",
    "tag": chosen.get("tag_name"),
    "published_at": chosen.get("published_at"),
    "assets": assets,
}
with open(dest, "w", encoding="utf-8") as handle:
    json.dump(document, handle)
PY
}

release_status() {
  python3 -c 'import json,sys; print(json.load(open(sys.argv[1], encoding="utf-8"))["status"])' "$1"
}

release_value() {
  python3 -c 'import json,sys; print(json.load(open(sys.argv[1], encoding="utf-8"))[sys.argv[2]])' "$1" "$2"
}

release_asset_url() {
  python3 - "$1" "$2" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as handle:
    assets = json.load(handle)["assets"]
url = assets.get(sys.argv[2])
if not url:
    print("stage-agent: release has no asset " + sys.argv[2], file=sys.stderr)
    raise SystemExit(1)
print(url)
PY
}

validate_manifest() {
  python3 - "$1" "$2" "$3" "$4" "$5" <<'PY'
import hashlib
import json
import os
import re
import sys

manifest_path, apk_path, expected_tag, expected_cert, expected_name = sys.argv[1:6]
APK_NAME_RE = re.compile(r"^FibonAi-[0-9A-Za-z._-]+-[0-9]+\.apk$")
VERSION_RE = re.compile(r"^[0-9A-Za-z._+-]+$")
MAX_VERSION_CODE = 2147483647


def fail(message):
    print("stage-agent: " + message, file=sys.stderr)
    raise SystemExit(1)


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


with open(manifest_path, encoding="utf-8") as handle:
    try:
        doc = json.load(handle)
    except json.JSONDecodeError as exc:
        fail("stage-release.json is not JSON: " + str(exc))
if not isinstance(doc, dict):
    fail("stage-release.json must be an object")

commit = doc.get("commit")
if not isinstance(commit, str) or re.fullmatch(r"[0-9a-fA-F]{40}", commit) is None:
    fail("manifest commit must be 40 hex characters")
commit = commit.lower()
short = commit[:12]
tag = expected_tag.strip().lower()
if tag != "stage-" + short:
    fail("release tag " + expected_tag + " is not stage-" + short)

apk_file = doc.get("apkFile")
if not isinstance(apk_file, str) or APK_NAME_RE.fullmatch(apk_file) is None:
    fail("apkFile does not match FibonAi-<versionName>-<versionCode>.apk")
if apk_file != expected_name:
    fail("apkFile does not match the downloaded asset name")

version_name = doc.get("versionName")
if not isinstance(version_name, str) or VERSION_RE.fullmatch(version_name) is None or len(version_name) > 32:
    fail("versionName is missing or unsafe")
version_code = doc.get("versionCode")
if type(version_code) is not int or not 0 < version_code <= MAX_VERSION_CODE:
    fail("versionCode must be an int from 1 to 2147483647")
apk_size = doc.get("apkSize")
if type(apk_size) is not int or apk_size <= 0:
    fail("apkSize must be a positive int")
apk_sha = doc.get("apkSha256")
cert = doc.get("certSha256")
if not isinstance(apk_sha, str) or re.fullmatch(r"[0-9a-fA-F]{64}", apk_sha) is None:
    fail("apkSha256 must be 64 hex characters")
if not isinstance(cert, str) or re.fullmatch(r"[0-9a-fA-F]{64}", cert) is None:
    fail("certSha256 must be 64 hex characters")
apk_sha = apk_sha.lower()
cert = cert.lower()
if cert != expected_cert.lower():
    fail("manifest certSha256 does not match EXPECTED_CERT_SHA256")

actual_size = os.path.getsize(apk_path)
if actual_size != apk_size:
    fail("APK size " + str(actual_size) + " does not match manifest " + str(apk_size))
actual_sha = sha256_file(apk_path)
if actual_sha != apk_sha:
    fail("APK sha256 does not match the manifest")

fields = {
    "commit": commit,
    "short": short,
    "version_name": version_name,
    "version_code": str(version_code),
    "apk_file": apk_file,
    "apk_sha": apk_sha,
    "apk_size": str(apk_size),
    "manifest_cert": cert,
}
for key, value in fields.items():
    print(key + "=" + value)
PY
}

read_manifest_fields() {
  local raw="$1"
  local line seen_commit=0 seen_short=0 seen_name=0 seen_code=0
  local seen_file=0 seen_sha=0 seen_size=0 seen_cert=0
  commit=""
  short=""
  version_name=""
  version_code=""
  apk_file=""
  apk_sha=""
  apk_size=""
  while IFS= read -r line || [[ -n "$line" ]]; do
    case "$line" in
      commit=*) commit="${line#commit=}"; seen_commit=1 ;;
      short=*) short="${line#short=}"; seen_short=1 ;;
      version_name=*) version_name="${line#version_name=}"; seen_name=1 ;;
      version_code=*) version_code="${line#version_code=}"; seen_code=1 ;;
      apk_file=*) apk_file="${line#apk_file=}"; seen_file=1 ;;
      apk_sha=*) apk_sha="${line#apk_sha=}"; seen_sha=1 ;;
      apk_size=*) apk_size="${line#apk_size=}"; seen_size=1 ;;
      manifest_cert=*) seen_cert=1 ;;
      "") ;;
      *) die "unexpected manifest field" ;;
    esac
  done <<<"$raw"
  if [[ "$seen_commit" -ne 1 || "$seen_short" -ne 1 || "$seen_name" -ne 1 || "$seen_code" -ne 1 || "$seen_file" -ne 1 || "$seen_sha" -ne 1 || "$seen_size" -ne 1 || "$seen_cert" -ne 1 ]]; then
    die "manifest validation did not return every field"
  fi
}

read_configured_release() {
  python3 - "$1" <<'PY'
import re
import sys

path = sys.argv[1]
code = ""
digest = ""
seen_code = False
seen_digest = False


def unquote(value):
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def fail(message):
    print("stage-agent: " + message, file=sys.stderr)
    raise SystemExit(1)


with open(path, encoding="utf-8") as handle:
    lines = handle.read().splitlines()

for raw in lines:
    text = raw.strip()
    if not text or text.startswith("#") or "=" not in text:
        continue
    if text.startswith("export "):
        text = text[len("export "):].strip()
    key, value = text.split("=", 1)
    key = key.strip()
    value = unquote(value)
    if key == "EDGEMINT_WORKER_APP_RELEASE_VERSION_CODE":
        code = value
        seen_code = True
    elif key == "EDGEMINT_WORKER_APP_RELEASE_SHA256":
        digest = value.lower()
        seen_digest = True

if seen_code and code and re.fullmatch(r"[0-9]+", code) is None:
    fail("configured EDGEMINT_WORKER_APP_RELEASE_VERSION_CODE is not an integer")
if seen_digest and digest and re.fullmatch(r"[0-9a-f]{64}", digest) is None:
    fail("configured EDGEMINT_WORKER_APP_RELEASE_SHA256 is not 64 hex characters")
print("code=" + code)
print("sha=" + digest)
PY
}

read_configured_fields() {
  local raw="$1"
  local line seen_code=0 seen_sha=0
  current_code=""
  current_sha=""
  while IFS= read -r line || [[ -n "$line" ]]; do
    case "$line" in
      code=*) current_code="${line#code=}"; seen_code=1 ;;
      sha=*) current_sha="${line#sha=}"; seen_sha=1 ;;
      "") ;;
      *) die "unexpected configured release field" ;;
    esac
  done <<<"$raw"
  if [[ "$seen_code" -ne 1 || "$seen_sha" -ne 1 ]]; then
    die "could not read the configured worker app release"
  fi
}

decide_apk_action() {
  local configured_code="$1"
  local configured_sha="$2"
  local new_code="$3"
  local new_sha="$4"
  if [[ -z "$configured_code" ]]; then
    apk_action="publish"
    log "no worker app release is configured; will publish versionCode ${new_code}"
    return 0
  fi
  if (( 10#$new_code > 10#$configured_code )); then
    apk_action="publish"
    return 0
  fi
  if (( 10#$new_code == 10#$configured_code )); then
    if [[ -n "$configured_sha" && "$configured_sha" == "$new_sha" ]]; then
      apk_action="skip_already"
      return 0
    fi
    log "REFUSING DEPLOY: versionCode ${new_code} equals configured ${configured_code} but sha256 differs (manifest ${new_sha}, configured ${configured_sha:-empty})"
    return 1
  fi
  apk_action="skip_downgrade"
  log "REFUSING APK PUBLISH: manifest versionCode ${new_code} is lower than configured ${configured_code}; the served APK will stay unchanged"
  return 0
}

is_protected() {
  local candidate="$1"
  local item
  for item in "${protected_services[@]}"; do
    if [[ "$item" == "$candidate" ]]; then
      return 0
    fi
  done
  return 1
}

compose() {
  docker compose \
    --project-directory "$CHECKOUT" \
    -f "${CHECKOUT}/compose.yaml" \
    -f "${CHECKOUT}/compose.backend.yaml" \
    -f "${CHECKOUT}/compose.portals.yaml" \
    -f "${CONFIG_DIR}/compose.server.yaml" \
    --env-file "${CONFIG_DIR}/server.env" \
    "$@"
}

discover_app_services() {
  local raw svc
  app_services=()
  raw=$(compose config --services)
  while IFS= read -r svc || [[ -n "$svc" ]]; do
    if [[ -z "$svc" ]]; then
      continue
    fi
    if [[ ! "$svc" =~ ^[A-Za-z0-9._-]+$ ]]; then
      die "refusing unusual compose service name"
    fi
    if is_protected "$svc"; then
      continue
    fi
    app_services+=("$svc")
  done <<<"$raw"
  if [[ ${#app_services[@]} -eq 0 ]]; then
    die "compose config --services returned no application services"
  fi
}

file_sha256() {
  local digest
  digest=$(sha256sum -- "$1")
  printf '%s\n' "${digest%% *}"
}

record_previous_images() {
  local out="$1"
  local tmp
  tmp=$(mktemp "${STATE_DIR}/previous-images.XXXXXX")
  if (
    set -euo pipefail
    printf '# Manual rollback reference recorded before %s. This agent does not apply it.\n' "$commit"
    printf '# service\tcontainer_id\tname\timage_ref\timage_id\n'
    svc=""
    cids=""
    cid=""
    inspected=""
    for svc in "${app_services[@]}"; do
      cids=$(compose ps -aq "$svc")
      if [[ -z "$cids" ]]; then
        printf '%s\tabsent\n' "$svc"
        continue
      fi
      while IFS= read -r cid || [[ -n "$cid" ]]; do
        cid="${cid//$'\r'/}"
        if [[ -z "$cid" ]]; then
          continue
        fi
        inspected=$(docker inspect --format '{{.Name}}{{"\t"}}{{.Config.Image}}{{"\t"}}{{.Image}}' "$cid")
        printf '%s\t%s\t%s\n' "$svc" "$cid" "$inspected"
      done <<<"$cids"
    done
  ) >"$tmp"; then
    mv -f -- "$tmp" "$out"
  else
    rm -f -- "$tmp"
    die "could not record previous image ids"
  fi
}

wait_for_health() {
  local deadline last_log code unhealthy
  deadline=$((SECONDS + 180))
  last_log=-999
  while true; do
    if ! unhealthy=$(docker ps -q --filter health=unhealthy); then
      unhealthy="docker-ps-failed"
    fi
    code=$(curl -sS -o /dev/null -w '%{http_code}' --max-time 15 "${PUBLIC_BASE}/health/live" || true)
    if [[ -z "$unhealthy" && "$code" == "200" ]]; then
      log "health ok (${PUBLIC_BASE}/health/live)"
      return 0
    fi
    if (( SECONDS - last_log >= 30 )); then
      log "waiting for health: http=${code:-000} unhealthy=$(printf '%s' "$unhealthy" | tr '\n' ' ')"
      last_log=$SECONDS
    fi
    if (( SECONDS >= deadline )); then
      log "health check failed after 180s: http=${code:-000}"
      return 1
    fi
    sleep 5
  done
}

public_release_matches() {
  python3 - "$1" "$2" "$3" <<'PY'
import json
import sys

path, expected_code, expected_sha = sys.argv[1], int(sys.argv[2]), sys.argv[3].lower()


def fail(message):
    print("stage-agent: " + message, file=sys.stderr)
    raise SystemExit(1)


def find_application(document):
    # A model release wraps the catalog as {"updates": [...]}; the app object
    # is the entry with target "application". A lone app release is flat.
    if not isinstance(document, dict):
        return None
    updates = document.get("updates")
    if isinstance(updates, list):
        for item in updates:
            if isinstance(item, dict) and item.get("target") == "application":
                return item
        return None
    if "versionCode" in document and "sha256" in document:
        return document
    return None


try:
    with open(path, encoding="utf-8") as handle:
        document = json.load(handle)
except json.JSONDecodeError as exc:
    fail("public release is not JSON: " + str(exc))

app = find_application(document)
if not isinstance(app, dict):
    fail("public release has no application versionCode")
try:
    actual_code = int(app["versionCode"])
except (KeyError, TypeError, ValueError):
    fail("public release versionCode is missing")
actual_sha = str(app.get("sha256") or "").lower()
if actual_code != expected_code or actual_sha != expected_sha:
    fail(
        "public versionCode "
        + str(actual_code)
        + " sha256 "
        + (actual_sha or "missing")
        + " != "
        + str(expected_code)
        + " "
        + expected_sha
    )
PY
}

wait_for_public_release() {
  local deadline last_log body err
  deadline=$((SECONDS + 180))
  last_log=-999
  while true; do
    body=$(curl -fsS --max-time 20 "${PUBLIC_BASE}/worker/worker-app/release" 2>"${work_dir}/public.err" || true)
    if [[ -n "$body" ]]; then
      printf '%s' "$body" > "${work_dir}/public.json"
      if public_release_matches "${work_dir}/public.json" "$version_code" "$apk_sha" 2>"${work_dir}/public.err"; then
        log "public release matches versionCode ${version_code}"
        return 0
      fi
    fi
    if (( SECONDS - last_log >= 30 )); then
      err=$(tr '\n' ' ' < "${work_dir}/public.err" 2>/dev/null || true)
      log "waiting for public release: ${err:-no response}"
      last_log=$SECONDS
    fi
    if (( SECONDS >= deadline )); then
      err=$(tr '\n' ' ' < "${work_dir}/public.err" 2>/dev/null || true)
      log "public release check failed: ${err:-no response}"
      return 1
    fi
    sleep 5
  done
}

update_server_env() {
  python3 - "$1" "$2" "$3" "$4" "$5" <<'PY'
import os
import re
import sys
import tempfile

path, version_name, version_code, apk_path, apk_sha = sys.argv[1:6]
KEYS = (
    "EDGEMINT_WORKER_APP_RELEASE_VERSION_NAME",
    "EDGEMINT_WORKER_APP_RELEASE_VERSION_CODE",
    "EDGEMINT_WORKER_APP_RELEASE_APK_PATH",
    "EDGEMINT_WORKER_APP_RELEASE_SHA256",
)


def fail(message):
    print("stage-agent: " + message, file=sys.stderr)
    raise SystemExit(1)


def safe(label, value, pattern):
    if not isinstance(value, str) or re.fullmatch(pattern, value) is None:
        fail("unsafe " + label)
    return value


safe("versionName", version_name, r"[0-9A-Za-z._+-]{1,32}")
safe("versionCode", version_code, r"[0-9]+")
safe("apkSha256", apk_sha, r"[0-9a-f]{64}")
safe("apkPath", apk_path, r"/[A-Za-z0-9._+/-]+")
if ".." in apk_path.split("/"):
    fail("unsafe apkPath")

updates = {
    "EDGEMINT_WORKER_APP_RELEASE_VERSION_NAME": version_name,
    "EDGEMINT_WORKER_APP_RELEASE_VERSION_CODE": version_code,
    "EDGEMINT_WORKER_APP_RELEASE_APK_PATH": apk_path,
    "EDGEMINT_WORKER_APP_RELEASE_SHA256": apk_sha,
}

if os.path.islink(path) or not os.path.isfile(path):
    fail("server.env must be a regular file")
mode = os.stat(path).st_mode
with open(path, encoding="utf-8") as handle:
    text = handle.read()
newline = "\r\n" if "\r\n" in text else "\n"
lines = text.splitlines(keepends=True)
seen = set()
output = []
for line in lines:
    body = line.rstrip("\r\n")
    ending = line[len(body):]
    content = body.strip()
    replaced = False
    if content and not content.startswith("#") and "=" in body:
        left = body.split("=", 1)[0].strip()
        exported = left.startswith("export ")
        key = left[len("export "):].strip() if exported else left
        if key in updates:
            prefix = "export " if exported else ""
            output.append(prefix + key + "=" + updates[key] + (ending or newline))
            seen.add(key)
            replaced = True
    if not replaced:
        output.append(line)
missing = [key for key in KEYS if key not in seen]
if missing:
    if output and not output[-1].endswith(("\n", "\r\n")):
        output[-1] = output[-1] + newline
    for key in missing:
        output.append(key + "=" + updates[key] + newline)
data = "".join(output).encode("utf-8")
directory = os.path.dirname(path) or "."
fd, tmp_name = tempfile.mkstemp(prefix=".server.env.", dir=directory)
try:
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
        os.fchmod(handle.fileno(), mode & 0o7777)
    os.replace(tmp_name, path)
except Exception:
    try:
        os.unlink(tmp_name)
    except FileNotFoundError:
        pass
    raise
PY
}

restore_server_env() {
  local backup="$1"
  log "restoring ${CONFIG_DIR}/server.env from ${backup}"
  cp -a -- "$backup" "${CONFIG_DIR}/server.env"
  if ! compose up -d --no-build --no-deps worker-registry; then
    log "worker-registry did not recreate after restoring server.env"
  fi
}

publish_apk() {
  local partial dest actual backup
  mkdir -p -- "$APK_DIR"
  partial="${APK_DIR}/.${apk_file}.partial"
  dest="${APK_DIR}/${apk_file}"
  install -m 0644 -- "${work_dir}/${apk_file}" "$partial"
  actual=$(file_sha256 "$partial")
  if [[ "$actual" != "$apk_sha" ]]; then
    rm -f -- "$partial"
    die "copied APK sha256 mismatch"
  fi
  mv -f -- "$partial" "$dest"
  actual=$(file_sha256 "$dest")
  if [[ "$actual" != "$apk_sha" ]]; then
    die "published APK sha256 mismatch"
  fi
  backup="${CONFIG_DIR}/server.env.before-stage-${short}"
  cp -a -- "${CONFIG_DIR}/server.env" "$backup"
  log "backed up server.env to ${backup}"
  if ! update_server_env "${CONFIG_DIR}/server.env" "$version_name" "$version_code" "$container_apk" "$apk_sha"; then
    die "failed to update server.env; backup remains ${backup}"
  fi
  log "updated worker app release settings to versionCode ${version_code}"
  if ! compose up -d --no-build --no-deps worker-registry; then
    restore_server_env "$backup"
    die "worker-registry recreate failed; restored server.env"
  fi
  if ! wait_for_public_release; then
    restore_server_env "$backup"
    die "public worker app release did not match the manifest; restored server.env"
  fi
  log "published ${apk_file} versionCode ${version_code}"
}

git_fast_forward() {
  local head
  # A timer must not stop on a credential prompt.
  export GIT_TERMINAL_PROMPT=0
  log "fetching origin stage"
  git -C "$CHECKOUT" fetch --quiet origin stage
  git -C "$CHECKOUT" cat-file -e "${commit}^{commit}"
  git -C "$CHECKOUT" merge-base --is-ancestor "$commit" origin/stage
  head=$(git -C "$CHECKOUT" rev-parse HEAD)
  if [[ "$head" == "$commit" ]]; then
    log "HEAD already at ${commit}; skip merge"
    return 0
  fi
  log "fast-forwarding ${CHECKOUT} to ${commit}"
  if ! git -C "$CHECKOUT" merge --ff-only "$commit"; then
    die "fast-forward to ${commit} failed; working tree left unchanged"
  fi
}

verify_gateway_proxy() {
  local env_dump
  # Recreating worker-gateway must keep the proxy bypass. Docker's injected
  # proxy turns internal registry calls into failures when either variable is lost.
  env_dump=$(docker inspect edgemint-worker-gateway-1 --format '{{range .Config.Env}}{{println .}}{{end}}')
  if ! grep -qxF 'NO_PROXY=*' <<<"$env_dump"; then
    die "edgemint-worker-gateway-1 is missing NO_PROXY=*"
  fi
  if ! grep -qxF 'no_proxy=*' <<<"$env_dump"; then
    die "edgemint-worker-gateway-1 is missing no_proxy=*"
  fi
  log "worker-gateway has NO_PROXY=* and no_proxy=*"
}

record_deployed() {
  local tmp now
  now=$(date -u +'%Y-%m-%dT%H:%M:%SZ')
  printf '%s commit=%s tag=%s versionName=%s versionCode=%s apk=%s sha256=%s action=%s\n' \
    "$now" "$commit" "$tag" "$version_name" "$version_code" "$apk_file" "$apk_sha" "$apk_action" \
    >> "${STATE_DIR}/history.log"
  tmp=$(mktemp "${STATE_DIR}/deployed.XXXXXX")
  printf '%s\n' "$commit" >"$tmp"
  mv -f -- "$tmp" "${STATE_DIR}/deployed"
  log "deployed ${commit}"
}

print_plan() {
  local head=""
  if [[ -e "${CHECKOUT}/.git" ]]; then
    head=$(git -C "$CHECKOUT" rev-parse HEAD 2>/dev/null || true)
  else
    die "checkout ${CHECKOUT} is not present"
  fi
  log "dry-run: current HEAD ${head:-unknown}; target ${commit}"
  log "dry-run: would run git -C ${CHECKOUT} fetch --quiet origin stage"
  log "dry-run: would verify ${commit} is a commit and an ancestor of origin/stage"
  log "dry-run: would run git -C ${CHECKOUT} merge --ff-only ${commit} unless HEAD is already that commit"
  log "dry-run: would record image ids in ${STATE_DIR}/previous-images-<UTC timestamp>.txt"
  log "dry-run: would compose build ${app_services[*]} and log to ${STATE_DIR}/build-${short}.log"
  log "dry-run: would compose up -d --no-build --no-deps ${app_services[*]}"
  log "dry-run: would leave untouched: ${protected_services[*]}"
  log "dry-run: would require no unhealthy container and ${PUBLIC_BASE}/health/live = 200"
  case "$apk_action" in
    publish)
      log "dry-run: would install ${APK_DIR}/${apk_file} and set the release path to ${container_apk}"
      log "dry-run: would set versionName=${version_name} versionCode=${version_code} sha256=${apk_sha}"
      log "dry-run: would compose up -d --no-build --no-deps worker-registry and confirm ${PUBLIC_BASE}/worker/worker-app/release"
      ;;
    skip_already)
      log "dry-run: APK versionCode ${version_code} and sha256 already match; would not publish"
      ;;
    skip_downgrade)
      log "dry-run: would not publish the APK"
      ;;
    *)
      die "unknown apk action"
      ;;
  esac
  log "dry-run: would require NO_PROXY=* and no_proxy=* on edgemint-worker-gateway-1"
  log "dry-run: would write ${STATE_DIR}/deployed and append ${STATE_DIR}/history.log"
  log "dry-run: no files outside the temp directory were changed"
}

deploy_release() {
  local stamp image_record build_log
  git_fast_forward
  stamp=$(date -u +'%Y%m%dT%H%M%SZ')
  image_record="${STATE_DIR}/previous-images-${stamp}.txt"
  record_previous_images "$image_record"
  log "recorded previous image ids in ${image_record}"
  build_log="${STATE_DIR}/build-${short}.log"
  log "compose build -> ${build_log}"
  if ! compose build "${app_services[@]}" >"$build_log" 2>&1; then
    log "compose build failed; see ${build_log}"
    tail -n 40 "$build_log" || true
    exit 1
  fi
  log "compose up application services"
  compose up -d --no-build --no-deps "${app_services[@]}"
  if ! wait_for_health; then
    die "health check failed; deployed state not written"
  fi
  case "$apk_action" in
    publish)
      publish_apk
      ;;
    skip_already)
      log "APK already published for versionCode ${version_code}; not publishing again"
      ;;
    skip_downgrade)
      log "REFUSING APK PUBLISH: leaving the configured worker app release unchanged"
      ;;
    *)
      die "unknown apk action"
      ;;
  esac
  verify_gateway_proxy
  record_deployed
}

resolve_release() {
  local api selection status manifest_url apk_url manifest_raw configured_raw deployed_commit cert_hash
  if [[ -n "$github_token" ]]; then
    log "GitHub API authentication enabled"
  else
    log "GitHub API authentication not configured"
  fi
  api="https://api.github.com/repos/${REPO}/releases?per_page=20"
  selection="${work_dir}/selection.json"
  curl_gh --max-time 60 \
    -H "Accept: application/vnd.github+json" \
    -H "X-GitHub-Api-Version: 2022-11-28" \
    -o "${work_dir}/releases.json" \
    "$api"
  select_release "${work_dir}/releases.json" "$selection"
  status=$(release_status "$selection")
  if [[ "$status" == "none" ]]; then
    log "no stage release found"
    exit 0
  fi
  if [[ "$status" != "ok" ]]; then
    die "could not choose a stage release"
  fi
  tag=$(release_value "$selection" tag)
  log "selected ${tag} published $(release_value "$selection" published_at)"
  manifest_url=$(release_asset_url "$selection" "stage-release.json")
  require_https_url "$manifest_url"
  curl_gh --max-time 60 -o "${work_dir}/stage-release.json" "$manifest_url"

  apk_file=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1], encoding="utf-8"))["apkFile"])' "${work_dir}/stage-release.json")
  if [[ ! "$apk_file" =~ ^FibonAi-[0-9A-Za-z._-]+-[0-9]+\.apk$ ]]; then
    die "refusing apkFile before download"
  fi
  apk_url=$(release_asset_url "$selection" "$apk_file")
  require_https_url "$apk_url"
  log "downloading ${apk_file}"
  curl_gh --max-time 600 -o "${work_dir}/${apk_file}" "$apk_url"

  manifest_raw=$(validate_manifest "${work_dir}/stage-release.json" "${work_dir}/${apk_file}" "$tag" "$EXPECTED_CERT_SHA256" "$apk_file")
  read_manifest_fields "$manifest_raw"
  if [[ "$tag" != "stage-${short}" ]]; then
    die "release tag does not match the manifest commit"
  fi
  log "validating APK signing certificate"
  if ! cert_hash=$(apk_cert_sha256 "${work_dir}/${apk_file}"); then
    die "refusing to deploy: APK signing certificate could not be read"
  fi
  cert_hash="${cert_hash,,}"
  if [[ "$cert_hash" != "$EXPECTED_CERT_SHA256" ]]; then
    die "refusing to deploy: APK certificate ${cert_hash} does not match EXPECTED_CERT_SHA256"
  fi
  log "APK certificate matches EXPECTED_CERT_SHA256"

  if [[ ! -f "${CONFIG_DIR}/server.env" ]]; then
    die "server.env is missing"
  fi
  configured_raw=$(read_configured_release "${CONFIG_DIR}/server.env")
  read_configured_fields "$configured_raw"
  if ! decide_apk_action "$current_code" "$current_sha" "$version_code" "$apk_sha"; then
    exit 1
  fi
  container_apk="${APK_CONTAINER_DIR%/}/${apk_file}"
  if [[ ! "$container_apk" =~ ^/[A-Za-z0-9._+/-]+$ || "$container_apk" == *..* ]]; then
    die "refusing unsafe container APK path"
  fi

  deployed_commit=""
  if [[ -f "${STATE_DIR}/deployed" ]]; then
    deployed_commit=$(tr -d '[:space:]' < "${STATE_DIR}/deployed")
  fi
  if [[ "$force" -eq 0 && "$deployed_commit" == "$commit" ]]; then
    log "up to date"
    exit 0
  fi
  log "release ${tag} version ${version_name} (${version_code}) size ${apk_size} action ${apk_action}"
  discover_app_services
  log "application services: ${app_services[*]}"
  if [[ "$dry_run" -eq 1 ]]; then
    print_plan
    exit 0
  fi
  deploy_release
}

main() {
  parse_args "$@"
  if [[ -n "$print_apk" ]]; then
    apk_cert_sha256 "$print_apk"
    exit 0
  fi
  load_config
  require_command python3
  require_command curl
  require_command openssl
  require_command git
  require_command docker
  require_command flock
  require_command sha256sum
  require_command install
  export COMPOSE_ANSI=never
  export DOCKER_CLI_HINTS=false
  if [[ "$dry_run" -eq 0 ]]; then
    acquire_lock
  fi
  prepare_temp
  init_curl
  resolve_release
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  main "$@"
fi
