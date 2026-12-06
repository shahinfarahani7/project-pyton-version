#!/usr/bin/env bash
# Regenerates test/fixtures/model_package/signed/ with OpenSSL (independent of
# the Dart verifier). Keys are throwaway test keys: the private keys are
# created in a temporary directory and deleted; only public keys and
# signatures are written. Never use these keys outside tests.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
reference="$here/gemma-4-e4b-it-v1.manifest.json"
out="$here/signed"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

mkdir -p "$out"
rm -f "$out"/*.json "$out"/*.sig

for key in a b; do
  openssl genpkey -algorithm ed25519 -out "$work/$key.pem"
  openssl pkey -in "$work/$key.pem" -pubout -out "$work/$key.pub.pem"
done

raw_public_key_hex() {
  openssl pkey -pubin -in "$1" -outform DER | tail -c 32 | od -An -tx1 -v | tr -d ' \n'
}

sign() {
  openssl pkeyutl -sign -inkey "$work/$1.pem" -rawin -in "$2" -out "$3"
  openssl pkeyutl -verify -pubin -inkey "$work/$1.pub.pem" -rawin -in "$2" -sigfile "$3" >/dev/null
}

# Variants of the reference manifest, each still validly signed.
sed '1a\  "modelId": "gemma-4-e4b-it",' "$reference" > "$out/duplicate-identical.json"
sed '1a\  "\\u006dodelId": "gemma-4-e4b-it",' "$reference" > "$out/duplicate-escaped.json"
head -c -3 "$reference" > "$out/malformed.json"
sed 's/"modelId": "gemma-4-e4b-it"/"modelId": "gemma-4-e2b-it"/' "$reference" > "$out/identity.json"
sed 's/"schemaVersion": 1,/"schemaVersion": 2,/' "$reference" > "$out/schema.json"

sign a "$reference" "$out/reference.a.sig"
sign b "$reference" "$out/reference.b.sig"
for variant in duplicate-identical duplicate-escaped malformed identity schema; do
  sign a "$out/$variant.json" "$out/$variant.a.sig"
done

cat > "$out/keys.json" <<EOF
{
  "generator": "$(openssl version)",
  "keyA": "$(raw_public_key_hex "$work/a.pub.pem")",
  "keyB": "$(raw_public_key_hex "$work/b.pub.pem")"
}
EOF
