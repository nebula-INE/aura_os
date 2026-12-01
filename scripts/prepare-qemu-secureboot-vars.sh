#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

TARGET_ARCH="${1:?Usage: prepare-qemu-secureboot-vars.sh ARCH OUTPUT_DIR}"
OUTPUT_DIR="${2:?Usage: prepare-qemu-secureboot-vars.sh ARCH OUTPUT_DIR}"
CERT_FILE="${AURA_UEFI_SECURE_BOOT_CERT_FILE:-}"

[[ -n "$CERT_FILE" && -s "$CERT_FILE" ]] || {
  echo "error: the Aura UEFI Secure Boot signing certificate is missing." >&2
  exit 1
}

case "$TARGET_ARCH" in
  x86_64)
    VARS_TEMPLATE="${OVMF_VARS:-/usr/share/OVMF/OVMF_VARS_4M.fd}"
    CODE_FILE="${OVMF_SECURE_BOOT_CODE:-/usr/share/OVMF/OVMF_CODE_4M.secboot.fd}"
    ;;
  aarch64)
    VARS_TEMPLATE="${AAVMF_VARS:-/usr/share/AAVMF/AAVMF_VARS.fd}"
    CODE_FILE="${AAVMF_SECURE_BOOT_CODE:-/usr/share/AAVMF/AAVMF_CODE.secboot.fd}"
    ;;
  *)
    echo "error: QEMU owner-key Secure Boot validation is supported only for x86_64 and aarch64." >&2
    exit 2
    ;;
esac

for input in "$VARS_TEMPLATE" "$CODE_FILE"; do
  [[ -s "$input" ]] || {
    echo "error: required Secure Boot firmware input is missing or empty: $input" >&2
    exit 1
  }
done
command -v virt-fw-vars >/dev/null 2>&1 || {
  echo "error: virt-fw-vars is required (install python3-virt-firmware)." >&2
  exit 1
}

mkdir -p "$OUTPUT_DIR"
chmod 0700 "$OUTPUT_DIR"
OUTPUT_VARS="$OUTPUT_DIR/$TARGET_ARCH-secureboot-vars.fd"
REPORT_FILE="$OUTPUT_DIR/$TARGET_ARCH-secureboot-vars.txt"
OWNER_GUID="a4b1c8e2-6d39-4a1f-9b57-1e2c3d4f5a60"

# These are disposable CI variable stores. Enroll the same ephemeral test
# identity as PK, KEK, and db so only Aura-signed EFI applications are trusted.
# This does not touch host firmware or any persistent user variable store.
virt-fw-vars \
  --input "$VARS_TEMPLATE" \
  --set-pk "$OWNER_GUID" "$CERT_FILE" \
  --add-kek "$OWNER_GUID" "$CERT_FILE" \
  --add-db "$OWNER_GUID" "$CERT_FILE" \
  --secure-boot \
  --output "$OUTPUT_VARS"

[[ -s "$OUTPUT_VARS" ]] || {
  echo "error: virt-fw-vars did not create the enrolled variable store." >&2
  exit 1
}
[[ "$(stat -c '%s' "$OUTPUT_VARS")" -eq "$(stat -c '%s' "$VARS_TEMPLATE")" ]] || {
  echo "error: enrolled variable store size does not match its firmware template." >&2
  exit 1
}

{
  printf 'Architecture: %s\n' "$TARGET_ARCH"
  printf 'Firmware code: %s\n' "$CODE_FILE"
  printf 'Firmware variables template: %s\n' "$VARS_TEMPLATE"
  printf 'Enrolled variable store: %s\n' "$OUTPUT_VARS"
  printf 'Enrollment: disposable owner PK, KEK, and db from Aura UEFI certificate\n'
  printf 'Secure Boot mode: enabled by virt-fw-vars --secure-boot\n'
  printf 'Certificate SHA-256: '
  openssl x509 -in "$CERT_FILE" -outform DER | sha256sum | awk '{print toupper($1)}'
  printf 'Variable store SHA-256: '
  sha256sum "$OUTPUT_VARS" | awk '{print $1}'
} > "$REPORT_FILE"
chmod 0600 "$OUTPUT_VARS"
chmod 0644 "$REPORT_FILE"

# Keep the non-secret firmware enrollment report with the other QEMU
# diagnostics so it is included in the per-architecture Actions artifact.
ARTIFACT_REPORT_DIR="${GITHUB_WORKSPACE:-$PWD}/build/qemu-installer"
mkdir -p "$ARTIFACT_REPORT_DIR"
cp "$REPORT_FILE" "$ARTIFACT_REPORT_DIR/$TARGET_ARCH-secureboot-vars.txt"

if [[ -n "${GITHUB_ENV:-}" ]]; then
  {
    printf 'AURA_QEMU_SECURE_BOOT_CODE_FILE=%s\n' "$CODE_FILE"
    printf 'AURA_QEMU_SECURE_BOOT_VARS_FILE=%s\n' "$OUTPUT_VARS"
  } >> "$GITHUB_ENV"
fi

printf 'Prepared disposable %s UEFI Secure Boot variable store.\n' "$TARGET_ARCH"
