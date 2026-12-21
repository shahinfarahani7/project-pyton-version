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
EXPECTED_PACKAGE_NAME=""
EXPECTED_RELEASE_AUTHOR=""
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
  : "${EXPECTED_PACKAGE_NAME:=io.edgemint.edgemint_worker}"
  : "${EXPECTED_RELEASE_AUTHOR:=github-actions[bot]}"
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
  if [[ ! "$EXPECTED_PACKAGE_NAME" =~ ^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)+$ ]]; then
    die "EXPECTED_PACKAGE_NAME must look like a Java package name"
  fi
  if [[ ! "$EXPECTED_RELEASE_AUTHOR" =~ ^[A-Za-z0-9._-]+(\[[A-Za-z0-9._-]+\])?$ ]]; then
    die "EXPECTED_RELEASE_AUTHOR must be a GitHub login"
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
  CURL_BASE=(-fsSL --retry 5 --retry-delay 2 --retry-connrefused --connect-timeout 20)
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
  python3 - "$@" <<'PY'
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


def length_prefixed_items(buf):
    items = []
    pos = 0
    while pos < len(buf):
        if pos + 4 > len(buf):
            fail("truncated length-prefixed sequence")
        item_len, pos = u32(buf, pos)
        if item_len < 1 or pos + item_len > len(buf):
            fail("length-prefixed item is invalid")
        items.append(buf[pos:pos + item_len])
        pos += item_len
    return items


def first_certificate(signer):
    signed_len, offset = u32(signer, 0)
    if signed_len < 4 or offset + signed_len > len(signer):
        fail("APK signed-data record is invalid")
    signed = signer[offset:offset + signed_len]
    digests_len, offset = u32(signed, 0)
    if offset + digests_len > len(signed):
        fail("APK digest sequence is invalid")
    offset += digests_len
    certs_len, offset = u32(signed, offset)
    if certs_len < 4 or offset + certs_len > len(signed):
        fail("APK certificate sequence is invalid")
    certs = length_prefixed_items(signed[offset:offset + certs_len])
    if not certs:
        fail("APK signer has no certificate")
    return certs[0]


def sole_signer_certificate(value):
    signers_len, offset = u32(value, 0)
    if signers_len < 4 or offset + signers_len > len(value):
        fail("APK signer sequence is invalid")
    signers = length_prefixed_items(value[offset:offset + signers_len])
    if len(signers) != 1:
        fail(
            "APK signing block has "
            + str(len(signers))
            + " signers; expected exactly one"
        )
    return first_certificate(signers[0])


def signing_block_digest(data, expected):
    # No JVM on the server, so this does not verify the signature over the APK.
    # It reads the first certificate of the single v2/v3 signer. CI apksigner
    # verifies the signature. v1 PKCS#7 is used only when v2 and v3 are absent.
    pairs = signing_block_pairs(data)
    if pairs is None:
        return None
    present = [scheme_id for scheme_id in (V2_ID, V3_ID) if scheme_id in pairs]
    if not present:
        return None
    digests = []
    for scheme_id in present:
        digest = sha256_der(sole_signer_certificate(pairs[scheme_id]))
        if expected is not None and digest != expected:
            fail(
                "APK signer certificate "
                + digest
                + " does not match the pinned certificate"
            )
        digests.append(digest)
    if len(set(digests)) != 1:
        fail("v2 and v3 signer certificates differ")
    return digests[0]


def main():
    if len(sys.argv) not in (2, 3):
        fail("certificate extraction requires an APK path")
    path = sys.argv[1]
    expected = None
    if len(sys.argv) == 3:
        expected = sys.argv[2].strip().lower()
        if len(expected) != 64 or any(ch not in "0123456789abcdef" for ch in expected):
            fail("pinned certificate must be 64 hex characters")
    try:
        with open(path, "rb") as handle:
            data = handle.read()
    except OSError as exc:
        fail(str(exc))
    if not data:
        fail("APK is empty")
    v1_blobs = v1_signature_blobs(path)
    try:
        block_digest = signing_block_digest(data, expected)
    except SystemExit:
        raise
    except Exception as exc:
        fail("APK Signing Block parse failed: " + str(exc))
    if block_digest is not None:
        print(block_digest)
        return
    if v1_blobs is None:
        fail("APK is not a ZIP and has no v2/v3 signing block")
    if not v1_blobs:
        fail("APK has no v2/v3 signing block and no v1 signature file")
    digest = pkcs7_cert_sha256(v1_blobs)
    if expected is not None and digest != expected:
        fail("APK v1 certificate " + digest + " does not match the pinned certificate")
    print(digest)


if __name__ == "__main__":
    main()
PY
}

select_release() {
  python3 - "$1" "$2" "$3" <<'PY'
import datetime
import json
import re
import sys

source, dest, expected_author = sys.argv[1:4]
TAG_RE = re.compile(r"^stage-([0-9a-fA-F]{12})$")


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


def asset_map(release):
    assets = {}
    for asset in release.get("assets") or []:
        if not isinstance(asset, dict):
            continue
        name = asset.get("name")
        url = asset.get("browser_download_url")
        if isinstance(name, str) and isinstance(url, str) and name and url:
            assets[name] = url
    return assets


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

skipped = []
ranked = []
for release in payload:
    if not isinstance(release, dict) or release.get("draft"):
        continue
    tag = release.get("tag_name")
    if not isinstance(tag, str) or not tag.startswith("stage-"):
        continue
    stamp = published_at(release)
    if stamp is None:
        skipped.append({"tag": tag, "reason": "missing published_at"})
        continue
    if TAG_RE.fullmatch(tag) is None:
        skipped.append({"tag": tag, "reason": "tag is not stage- plus 12 hex characters"})
        continue
    if release.get("prerelease") is not True:
        skipped.append({"tag": tag, "reason": "not a prerelease"})
        continue
    author = release.get("author")
    login = author.get("login") if isinstance(author, dict) else None
    if login != expected_author:
        shown = login if isinstance(login, str) and login else "missing"
        skipped.append({"tag": tag, "reason": "author " + shown + " is not " + expected_author})
        continue
    assets = asset_map(release)
    if "stage-release.json" not in assets:
        skipped.append({"tag": tag, "reason": "no stage-release.json asset"})
        continue
    ranked.append((stamp, tag, {
        "tag": tag,
        "published_at": release.get("published_at"),
        "assets": assets,
    }))

ranked.sort(key=lambda item: (item[0], item[1]), reverse=True)
candidates = [item[2] for item in ranked]
document = {
    "status": "ok" if candidates else "none",
    "skipped": skipped,
    "candidates": candidates,
}
with open(dest, "w", encoding="utf-8") as handle:
    json.dump(document, handle)
PY
}

log_skipped_releases() {
  local line
  while IFS= read -r line || [[ -n "$line" ]]; do
    if [[ -z "$line" ]]; then
      continue
    fi
    log "skipping release ${line}"
  done <<<"$(python3 - "$1" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as handle:
    document = json.load(handle)
for item in document.get("skipped") or []:
    if not isinstance(item, dict):
        continue
    tag = item.get("tag")
    reason = item.get("reason")
    if not isinstance(tag, str):
        tag = "?"
    if not isinstance(reason, str):
        reason = "rejected"
    print(tag + ": " + reason.replace("\n", " "))
PY
)"
}

write_candidate() {
  python3 - "$1" "$2" "$3" <<'PY'
import json
import sys

source, index_text, dest = sys.argv[1:4]
index = int(index_text)
with open(source, encoding="utf-8") as handle:
    document = json.load(handle)
candidates = document.get("candidates") or []
if index < 0 or index >= len(candidates):
    print("stage-agent: release candidate index is out of range", file=sys.stderr)
    raise SystemExit(1)
chosen = candidates[index]
out = {
    "status": "ok",
    "tag": chosen["tag"],
    "published_at": chosen.get("published_at"),
    "assets": chosen["assets"],
}
with open(dest, "w", encoding="utf-8") as handle:
    json.dump(out, handle)
PY
}

read_release_commit() {
  python3 - "$1" "$2" <<'PY'
import json
import re
import sys

manifest_path, tag = sys.argv[1], sys.argv[2].strip().lower()
try:
    with open(manifest_path, encoding="utf-8") as handle:
        doc = json.load(handle)
except (OSError, json.JSONDecodeError):
    print("skip stage-release.json is not JSON")
    raise SystemExit(0)
if not isinstance(doc, dict):
    print("skip stage-release.json must be an object")
    raise SystemExit(0)
commit = doc.get("commit")
if not isinstance(commit, str) or re.fullmatch(r"[0-9a-fA-F]{40}", commit) is None:
    print("skip stage-release.json commit is not 40 hex characters")
    raise SystemExit(0)
commit = commit.lower()
prefix = tag[len("stage-"):] if tag.startswith("stage-") else ""
if len(prefix) != 12 or not commit.startswith(prefix):
    print("skip tag sha prefix does not match stage-release.json commit " + commit)
    raise SystemExit(0)
print("ok " + commit)
PY
}

read_apk_manifest() {
  python3 - "$1" <<'PY'
import struct
import sys
import zipfile

XML_TYPE = 0x0003
STRING_POOL_TYPE = 0x0001
RESOURCE_MAP_TYPE = 0x0180
START_ELEMENT_TYPE = 0x0102
ANDROID_URI = "http://schemas.android.com/apk/res/android"
VERSION_CODE_ID = 0x0101021B
VERSION_NAME_ID = 0x0101021C
TYPE_STRING = 0x03
TYPE_INT_DEC = 0x10
TYPE_INT_HEX = 0x11


def fail(message):
    print("stage-agent: " + message, file=sys.stderr)
    raise SystemExit(1)


def read_utf8_len(buf, pos, limit):
    if pos >= limit:
        fail("truncated UTF-8 string length")
    first = buf[pos]
    pos += 1
    if first & 0x80:
        if pos >= limit:
            fail("truncated UTF-8 string length")
        return ((first & 0x7F) << 8) | buf[pos], pos + 1
    return first, pos


def read_utf16_len(buf, pos, limit):
    if pos + 2 > limit:
        fail("truncated UTF-16 string length")
    val = struct.unpack_from("<H", buf, pos)[0]
    pos += 2
    if val & 0x8000:
        if pos + 2 > limit:
            fail("truncated UTF-16 string length")
        val = ((val & 0x7FFF) << 16) | struct.unpack_from("<H", buf, pos)[0]
        pos += 2
    return val, pos


def decode_pool_string(buf, pos, limit, utf8):
    if utf8:
        _char_len, pos = read_utf8_len(buf, pos, limit)
        byte_len, pos = read_utf8_len(buf, pos, limit)
        if pos + byte_len > limit:
            fail("UTF-8 string exceeds the pool")
        raw = buf[pos:pos + byte_len]
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            fail("string pool has an invalid UTF-8 string")
    char_len, pos = read_utf16_len(buf, pos, limit)
    byte_len = char_len * 2
    if pos + byte_len > limit:
        fail("UTF-16 string exceeds the pool")
    raw = buf[pos:pos + byte_len]
    try:
        return raw.decode("utf-16-le")
    except UnicodeDecodeError:
        fail("string pool has an invalid UTF-16 string")


def parse_pool(chunk):
    if len(chunk) < 28:
        fail("string pool is truncated")
    _typ, header_size, chunk_size = struct.unpack_from("<HHI", chunk, 0)
    if header_size < 28 or chunk_size > len(chunk) or header_size > chunk_size:
        fail("string pool header is invalid")
    string_count, style_count, flags, strings_start, _styles_start = struct.unpack_from(
        "<IIIII", chunk, 8
    )
    table_end = header_size + 4 * (string_count + style_count)
    if table_end > chunk_size or strings_start > chunk_size:
        fail("string pool offsets are out of range")
    utf8 = (flags & 0x100) != 0
    strings = []
    for index in range(string_count):
        rel = struct.unpack_from("<I", chunk, header_size + 4 * index)[0]
        pos = strings_start + rel
        if pos >= chunk_size:
            fail("string offset is outside the pool")
        strings.append(decode_pool_string(chunk, pos, chunk_size, utf8))
    return strings


def parse_resmap(chunk):
    _typ, header_size, chunk_size = struct.unpack_from("<HHI", chunk, 0)
    if header_size < 8 or chunk_size > len(chunk) or (chunk_size - header_size) % 4 != 0:
        fail("resource map is invalid")
    count = (chunk_size - header_size) // 4
    if count == 0:
        return []
    return list(struct.unpack_from("<" + str(count) + "I", chunk, header_size))


def pool_string(strings, index):
    if index < 0 or index >= len(strings):
        fail("string index is outside the pool")
    return strings[index]


def manifest_attributes(chunk, strings, res_ids):
    if len(chunk) < 8:
        fail("start element is truncated")
    header_size = struct.unpack_from("<H", chunk, 2)[0]
    if header_size < 16 or header_size + 14 > len(chunk):
        fail("start element header is invalid")
    ns_index, name_index = struct.unpack_from("<II", chunk, header_size)
    if not 0 <= name_index < len(strings) or strings[name_index] != "manifest":
        return None
    attr_start, attr_size, attr_count = struct.unpack_from("<HHH", chunk, header_size + 8)
    if attr_count and (attr_start < 20 or attr_size < 20):
        fail("manifest attribute header is invalid")
    # attributeStart is measured from the attribute extension, which begins
    # at headerSize, not from the first byte of the chunk.
    attr_off = header_size + attr_start
    attr_end = attr_off + attr_count * attr_size
    if attr_end > len(chunk):
        fail("manifest attributes do not fit in the start element")
    found = {}

    def assign(key, value):
        if key in found and found[key] != value:
            fail("manifest " + key + " is ambiguous")
        found[key] = value

    def is_android(ns):
        if ns == 0xFFFFFFFF or not 0 <= ns < len(strings):
            return False
        return strings[ns] == ANDROID_URI

    for index in range(attr_count):
        pos = attr_off + index * attr_size
        attr_ns, attr_name, _raw = struct.unpack_from("<III", chunk, pos)
        value_size = struct.unpack_from("<H", chunk, pos + 12)[0]
        if value_size != 8:
            fail("manifest attribute value is not an 8-byte typed value")
        data_type = chunk[pos + 15]
        data = struct.unpack_from("<I", chunk, pos + 16)[0]
        name = strings[attr_name] if 0 <= attr_name < len(strings) else None
        res_id = res_ids[attr_name] if 0 <= attr_name < len(res_ids) else None
        if res_id == VERSION_CODE_ID or (name == "versionCode" and is_android(attr_ns)):
            if data_type not in (TYPE_INT_DEC, TYPE_INT_HEX):
                fail("android:versionCode is not a typed int")
            if data < 1 or data > 2147483647:
                fail("android:versionCode is outside 1..2147483647")
            assign("version_code", data)
        elif res_id == VERSION_NAME_ID or (name == "versionName" and is_android(attr_ns)):
            if data_type != TYPE_STRING:
                fail("android:versionName is not a string")
            assign("version_name", pool_string(strings, data))
        elif name == "package" and attr_ns == 0xFFFFFFFF:
            if data_type != TYPE_STRING:
                fail("manifest package is not a string")
            assign("package", pool_string(strings, data))
    if ns_index not in (0xFFFFFFFF,) and not 0 <= ns_index < len(strings):
        fail("manifest element namespace is invalid")
    for key in ("package", "version_code", "version_name"):
        if key not in found:
            fail("manifest is missing " + key)
    return found


def read_binary_manifest(path):
    try:
        archive = zipfile.ZipFile(path)
    except zipfile.BadZipFile:
        fail("APK is not a ZIP")
    try:
        try:
            blob = archive.read("AndroidManifest.xml")
        except KeyError:
            fail("APK has no AndroidManifest.xml")
    finally:
        archive.close()
    if len(blob) < 8:
        fail("AndroidManifest.xml is truncated")
    typ, header_size, size = struct.unpack_from("<HHI", blob, 0)
    if typ != XML_TYPE:
        fail("AndroidManifest.xml is not a binary XML document")
    if header_size < 8 or size < header_size or size > len(blob):
        fail("AndroidManifest.xml header is invalid")
    document = blob[:size]
    strings = None
    res_ids = []
    offset = header_size
    while offset + 8 <= len(document):
        chunk_type, chunk_header, chunk_size = struct.unpack_from("<HHI", document, offset)
        if chunk_header < 8 or chunk_size < chunk_header or offset + chunk_size > len(document):
            fail("XML chunk size is invalid")
        chunk = document[offset:offset + chunk_size]
        if chunk_type == STRING_POOL_TYPE:
            strings = parse_pool(chunk)
        elif chunk_type == RESOURCE_MAP_TYPE:
            res_ids = parse_resmap(chunk)
        elif chunk_type == START_ELEMENT_TYPE:
            if strings is None:
                fail("manifest element appears before the string pool")
            parsed = manifest_attributes(chunk, strings, res_ids)
            if parsed is not None:
                return parsed
        offset += chunk_size
    fail("AndroidManifest.xml has no manifest element")


def emit(key, value):
    text = str(value)
    if text == "" or "\n" in text or "\r" in text:
        fail(key + " is empty or not a single line")
    print(key + "=" + text)


def main():
    if len(sys.argv) != 2:
        fail("manifest extraction requires one APK path")
    fields = read_binary_manifest(sys.argv[1])
    emit("package", fields["package"])
    emit("version_code", fields["version_code"])
    emit("version_name", fields["version_name"])


if __name__ == "__main__":
    main()
PY
}

read_apk_manifest_fields() {
  local raw="$1"
  local line seen_package=0 seen_code=0 seen_name=0
  apk_package=""
  apk_version_code=""
  apk_version_name=""
  while IFS= read -r line || [[ -n "$line" ]]; do
    case "$line" in
      package=*) apk_package="${line#package=}"; seen_package=1 ;;
      version_code=*) apk_version_code="${line#version_code=}"; seen_code=1 ;;
      version_name=*) apk_version_name="${line#version_name=}"; seen_name=1 ;;
      "") ;;
      *) die "unexpected APK manifest field" ;;
    esac
  done <<<"$raw"
  if [[ "$seen_package" -ne 1 || "$seen_code" -ne 1 || "$seen_name" -ne 1 ]]; then
    die "APK manifest parsing did not return every field"
  fi
  if [[ ! "$apk_version_code" =~ ^[0-9]+$ ]]; then
    die "APK versionCode is not an integer"
  fi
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

release_apk_conflicts() {
  local configured_code="$1"
  local configured_sha="$2"
  local new_code="$3"
  local new_sha="$4"
  if [[ -z "$configured_code" ]]; then
    return 1
  fi
  if (( 10#$new_code != 10#$configured_code )); then
    return 1
  fi
  if [[ -n "$configured_sha" && "$configured_sha" == "$new_sha" ]]; then
    return 1
  fi
  return 0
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

apply_pending_migrations() {
  local runner="${CHECKOUT}/tools/run_postgresql_migrations.sh"
  local sql_dir="${CHECKOUT}/database/sql"
  local container="edgemint-postgresql-1"
  if [[ ! -f "$runner" || ! -d "$sql_dir" ]]; then
    die "migration runner or database/sql is missing from ${CHECKOUT}"
  fi
  if ! docker inspect "$container" >/dev/null 2>&1; then
    die "${container} is not running; migrations were not applied"
  fi
  log "applying pending database migrations from ${sql_dir}"
  docker exec "$container" rm -rf /migrations
  docker exec "$container" mkdir -p /migrations
  docker cp "${sql_dir}/." "${container}:/migrations/"
  docker cp "$runner" "${container}:/tmp/run_postgresql_migrations.sh"
  # The runner records each file in schema_migrations and exits non-zero on failure.
  # A failed migration must stop the deploy before the new code is started.
  if ! docker exec -e POSTGRES_HOST=127.0.0.1 "$container" bash /tmp/run_postgresql_migrations.sh; then
    die "database migrations failed; deploy stopped"
  fi
  verify_migrations_recorded
  log "database migrations are current"
}

verify_migrations_recorded() {
  local container="edgemint-postgresql-1"
  local sql missing=""
  local versions user db
  user=$(docker exec "$container" printenv POSTGRES_USER)
  db=$(docker exec "$container" printenv POSTGRES_DB)
  versions=$(docker exec "$container" psql -U "$user" -d "$db" -At -c "SELECT version FROM public.schema_migrations")
  for sql in "${CHECKOUT}"/database/sql/*.sql; do
    local version
    version=$(basename "$sql")
    if ! grep -qxF "$version" <<<"$versions"; then
      missing="${missing} ${version}"
    fi
  done
  if [[ -n "$missing" ]]; then
    die "migrations missing from schema_migrations:${missing}"
  fi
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

fetch_origin_stage() {
  # A timer must not stop on a credential prompt.
  export GIT_TERMINAL_PROMPT=0
  if [[ ! -e "${CHECKOUT}/.git" ]]; then
    die "checkout ${CHECKOUT} is not present"
  fi
  log "fetching origin stage"
  if ! git -C "$CHECKOUT" fetch --quiet origin stage; then
    die "git fetch origin stage failed"
  fi
  if ! git -C "$CHECKOUT" rev-parse --verify --quiet refs/remotes/origin/stage >/dev/null; then
    die "origin/stage is missing after fetch"
  fi
}

git_fast_forward() {
  local head
  fetch_origin_stage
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
  log "dry-run: ${commit} is a commit and an ancestor of origin/stage"
  log "dry-run: would run git -C ${CHECKOUT} fetch --quiet origin stage"
  log "dry-run: would run git -C ${CHECKOUT} merge --ff-only ${commit} unless HEAD is already that commit"
  log "dry-run: would record image ids in ${STATE_DIR}/previous-images-<UTC timestamp>.txt"
  log "dry-run: would apply pending migrations from ${CHECKOUT}/database/sql and stop if a migration fails"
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
  apply_pending_migrations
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
  local api selection selection_list choice status manifest_url apk_url manifest_raw apk_manifest_raw
  local configured_raw deployed_commit cert_hash candidate_count index chosen commit_line
  if [[ -n "$github_token" ]]; then
    log "GitHub API authentication enabled"
  else
    log "GitHub API authentication not configured"
  fi
  api="https://api.github.com/repos/${REPO}/releases?per_page=20"
  selection_list="${work_dir}/selection.json"
  choice="${work_dir}/choice.json"
  curl_gh --max-time 60 \
    -H "Accept: application/vnd.github+json" \
    -H "X-GitHub-Api-Version: 2022-11-28" \
    -o "${work_dir}/releases.json" \
    "$api"
  select_release "${work_dir}/releases.json" "$selection_list" "$EXPECTED_RELEASE_AUTHOR"
  log_skipped_releases "$selection_list"
  status=$(release_status "$selection_list")
  if [[ "$status" == "none" ]]; then
    log "no acceptable stage release"
    exit 0
  fi
  if [[ "$status" != "ok" ]]; then
    die "could not choose a stage release"
  fi
  candidate_count=$(python3 -c 'import json,sys; print(len(json.load(open(sys.argv[1], encoding="utf-8")).get("candidates") or []))' "$selection_list")
  if [[ ! "$candidate_count" =~ ^[0-9]+$ || "$candidate_count" -eq 0 ]]; then
    log "no acceptable stage release"
    exit 0
  fi
  fetch_origin_stage
  chosen=0
  for (( index=0; index<candidate_count; index++ )); do
    write_candidate "$selection_list" "$index" "$choice"
    tag=$(release_value "$choice" tag)
    manifest_url=$(release_asset_url "$choice" "stage-release.json")
    require_https_url "$manifest_url"
    curl_gh --max-time 60 -o "${work_dir}/stage-release.json" "$manifest_url"
    commit_line=$(read_release_commit "${work_dir}/stage-release.json" "$tag")
    case "$commit_line" in
      "ok "*)
        commit="${commit_line#ok }"
        ;;
      "skip "*)
        log "skipping release ${tag}: ${commit_line#skip }"
        continue
        ;;
      *)
        die "unexpected stage-release.json commit check"
        ;;
    esac
    if ! git -C "$CHECKOUT" cat-file -e "${commit}^{commit}" 2>/dev/null; then
      log "skipping release ${tag}: commit ${commit} is not present after fetching origin/stage"
      continue
    fi
    if ! git -C "$CHECKOUT" merge-base --is-ancestor "$commit" origin/stage 2>/dev/null; then
      log "skipping release ${tag}: commit ${commit} is not reachable from origin/stage"
      continue
    fi
    selection="$choice"
    chosen=1
    break
  done
  if [[ "$chosen" -ne 1 ]]; then
    log "no acceptable stage release"
    exit 0
  fi
  log "selected ${tag} published $(release_value "$selection" published_at)"

  deployed_commit=""
  if [[ -f "${STATE_DIR}/deployed" ]]; then
    deployed_commit=$(tr -d '[:space:]' < "${STATE_DIR}/deployed")
  fi
  # Skip the ~75MB APK download when this commit is already deployed and the
  # published sha256 still matches stage-release.json. --force still downloads.
  if [[ "$force" -eq 0 && "$deployed_commit" == "$commit" ]]; then
    if [[ -f "${CONFIG_DIR}/server.env" ]]; then
      configured_raw=$(read_configured_release "${CONFIG_DIR}/server.env")
      read_configured_fields "$configured_raw"
      json_code=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1], encoding="utf-8"))["versionCode"])' "${work_dir}/stage-release.json")
      json_sha=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1], encoding="utf-8"))["apkSha256"].strip().lower())' "${work_dir}/stage-release.json")
      if release_apk_conflicts "$current_code" "$current_sha" "$json_code" "$json_sha"; then
        log "warning: commit ${commit} is already deployed, but versionCode ${json_code} sha256 ${json_sha} conflicts with the published release (${current_sha:-empty}); not publishing and not retrying"
        exit 0
      fi
      if [[ "$current_sha" == "$json_sha" ]]; then
        apply_pending_migrations
        log "up to date"
        exit 0
      fi
    else
      apply_pending_migrations
      log "up to date"
      exit 0
    fi
  fi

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
  if ! cert_hash=$(apk_cert_sha256 "${work_dir}/${apk_file}" "$EXPECTED_CERT_SHA256"); then
    die "refusing to deploy: APK signing certificate check failed"
  fi
  cert_hash="${cert_hash,,}"
  if [[ "$cert_hash" != "$EXPECTED_CERT_SHA256" ]]; then
    die "refusing to deploy: APK certificate ${cert_hash} does not match EXPECTED_CERT_SHA256"
  fi
  log "APK certificate matches EXPECTED_CERT_SHA256"
  log "reading APK AndroidManifest.xml"
  if ! apk_manifest_raw=$(read_apk_manifest "${work_dir}/${apk_file}"); then
    die "refusing to deploy: APK AndroidManifest.xml could not be read"
  fi
  read_apk_manifest_fields "$apk_manifest_raw"
  if [[ "$apk_package" != "$EXPECTED_PACKAGE_NAME" ]]; then
    die "refusing to deploy: APK package ${apk_package} does not match EXPECTED_PACKAGE_NAME ${EXPECTED_PACKAGE_NAME}"
  fi
  if (( 10#$apk_version_code != 10#$version_code )); then
    die "refusing to deploy: APK versionCode ${apk_version_code} does not match stage-release.json ${version_code}"
  fi
  if [[ "$apk_version_name" != "$version_name" ]]; then
    die "refusing to deploy: APK versionName ${apk_version_name} does not match stage-release.json ${version_name}"
  fi
  log "APK manifest matches stage-release.json (${apk_package} ${apk_version_name} ${apk_version_code})"

  if [[ ! -f "${CONFIG_DIR}/server.env" ]]; then
    die "server.env is missing"
  fi
  configured_raw=$(read_configured_release "${CONFIG_DIR}/server.env")
  read_configured_fields "$configured_raw"
  deployed_commit=""
  if [[ -f "${STATE_DIR}/deployed" ]]; then
    deployed_commit=$(tr -d '[:space:]' < "${STATE_DIR}/deployed")
  fi
  if [[ "$force" -eq 0 && -n "$deployed_commit" && "$deployed_commit" != "$commit" ]] \
    && git -C "$CHECKOUT" merge-base --is-ancestor "$commit" "$deployed_commit" 2>/dev/null; then
    log "up to date: ${commit} is older than deployed ${deployed_commit}"
    exit 0
  fi
  if release_apk_conflicts "$current_code" "$current_sha" "$version_code" "$apk_sha"; then
    if [[ "$deployed_commit" == "$commit" ]]; then
      log "warning: commit ${commit} is already deployed, but versionCode ${version_code} sha256 ${apk_sha} conflicts with the published release (${current_sha:-empty}); not publishing and not retrying"
      exit 0
    fi
  fi
  if ! decide_apk_action "$current_code" "$current_sha" "$version_code" "$apk_sha"; then
    exit 1
  fi
  container_apk="${APK_CONTAINER_DIR%/}/${apk_file}"
  if [[ ! "$container_apk" =~ ^/[A-Za-z0-9._+/-]+$ || "$container_apk" == *..* ]]; then
    die "refusing unsafe container APK path"
  fi

  if [[ "$force" -eq 0 && "$deployed_commit" == "$commit" ]]; then
    apply_pending_migrations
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
