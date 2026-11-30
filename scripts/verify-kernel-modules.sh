#!/usr/bin/env bash
set -Eeuo pipefail

MODULE_ROOT="${1:?Usage: verify-kernel-modules.sh MODULE_ROOT CERTIFICATE_PEM REPORT_FILE}"
CERT_FILE="${2:?Usage: verify-kernel-modules.sh MODULE_ROOT CERTIFICATE_PEM REPORT_FILE}"
REPORT_FILE="${3:?Usage: verify-kernel-modules.sh MODULE_ROOT CERTIFICATE_PEM REPORT_FILE}"

[[ -d "$MODULE_ROOT" ]] || { echo "error: module tree is missing: $MODULE_ROOT" >&2; exit 1; }
[[ -s "$CERT_FILE" ]] || { echo "error: module-signing certificate is missing: $CERT_FILE" >&2; exit 1; }
for command_name in find sort modinfo openssl sha256sum awk; do
  command -v "$command_name" >/dev/null 2>&1 || {
    echo "error: required module-signature verification tool is missing: $command_name" >&2
    exit 1
  }
done

EXPECTED_SIGNER="$(openssl x509 -in "$CERT_FILE" -noout -subject -nameopt multiline |
  awk '/commonName[[:space:]]*=/ { sub(/^.*commonName[[:space:]]*=[[:space:]]*/, ""); print; exit }')"
[[ -n "$EXPECTED_SIGNER" ]] || {
  echo "error: module-signing certificate must contain a non-empty commonName." >&2
  exit 1
}
CERT_SHA256="$(openssl x509 -in "$CERT_FILE" -outform DER | sha256sum | awk '{print toupper($1)}')"

mkdir -p "$(dirname -- "$REPORT_FILE")"
TMP_REPORT="$REPORT_FILE.tmp.$$"
trap 'rm -f "$TMP_REPORT"' EXIT HUP INT TERM
{
  printf 'Certificate signer: %s\n' "$EXPECTED_SIGNER"
  printf 'Certificate DER SHA-256: %s\n' "$CERT_SHA256"
  printf 'Signature algorithm: PKCS#7 / SHA-256\n'
} > "$TMP_REPORT"

SIGNED_COUNT=0
while IFS= read -r -d '' module; do
  signer="$(modinfo -F signer "$module" 2>/dev/null || true)"
  signature_id="$(modinfo -F sig_id "$module" 2>/dev/null || true)"
  hash_algorithm="$(modinfo -F sig_hashalgo "$module" 2>/dev/null || true)"
  [[ "$signer" == "$EXPECTED_SIGNER" ]] || {
    echo "error: module is unsigned or has an unexpected signer: $module (reported: ${signer:-none})" >&2
    exit 1
  }
  [[ "$signature_id" == "PKCS#7" && "$hash_algorithm" == "sha256" ]] || {
    echo "error: module signature must use PKCS#7/SHA-256: $module (id=${signature_id:-none}, hash=${hash_algorithm:-none})" >&2
    exit 1
  }
  relative_path="${module#"$MODULE_ROOT"/}"
  printf 'Module: %s | signer=%s | signature=%s | hash=%s\n' \
    "$relative_path" "$signer" "$signature_id" "$hash_algorithm" >> "$TMP_REPORT"
  SIGNED_COUNT=$((SIGNED_COUNT + 1))
done < <(find "$MODULE_ROOT" -type f \\( -name '*.ko' -o -name '*.ko.xz' -o -name '*.ko.zst' -o -name '*.ko.gz' \\) -print0 | sort -z)

printf 'Signed modules: %s\n' "$SIGNED_COUNT" >> "$TMP_REPORT"
chmod 0644 "$TMP_REPORT"
mv -f "$TMP_REPORT" "$REPORT_FILE"
trap - EXIT HUP INT TERM
printf 'Verified %s signed kernel module(s) with %s.\n' "$SIGNED_COUNT" "$EXPECTED_SIGNER"
