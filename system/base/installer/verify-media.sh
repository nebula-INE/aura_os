#!/bin/sh
# Verify the signed installer payload manifest before install or rescue actions.
set -eu

MEDIA_ROOT=${1:-}
ARCH=${AURA_TARGET_ARCH:-}
PUBLIC_KEY_FILE=${AURA_RELEASE_PUBLIC_KEY_FILE:-/etc/aura/installer-release-key.pub}

fail() {
    printf '[Aura OS] ERROR: release verification failed: %s\n' "$*" >&2
    exit 1
}

[ -n "$MEDIA_ROOT" ] && [ -d "$MEDIA_ROOT" ] ||
    fail "installer media directory is unavailable: $MEDIA_ROOT"
case "$ARCH" in
    x86_64|aarch64|riscv64) ;;
    *) fail "unsupported or unset installer architecture: $ARCH" ;;
esac
[ -s "$PUBLIC_KEY_FILE" ] || fail "trusted release public key is missing: $PUBLIC_KEY_FILE"
MANIFEST="$MEDIA_ROOT/aura-payloads.sha256"
SIGNATURE="$MANIFEST.sig"
[ -s "$MANIFEST" ] || fail "signed payload manifest is missing"
[ -s "$SIGNATURE" ] || fail "payload manifest signature is missing"
command -v openssl >/dev/null 2>&1 || fail "openssl is unavailable"
command -v sha256sum >/dev/null 2>&1 || fail "sha256sum is unavailable"
command -v awk >/dev/null 2>&1 || fail "awk is unavailable"

LEGACY_BIOS_MARKER="$MEDIA_ROOT/boot/aura-legacy-bios.marker"
LEGACY_BIOS_PRESENT=0
if [ -e "$LEGACY_BIOS_MARKER" ]; then
    [ "$ARCH" = x86_64 ] || fail "Legacy BIOS media is restricted to x86-64"
    [ "$(cat "$LEGACY_BIOS_MARKER")" = "AURA_LEGACY_BIOS_MEDIA=1" ] ||
        fail "Legacy BIOS media marker is malformed"
    LEGACY_BIOS_PRESENT=1
fi

SECUREBOOT_CERT="$MEDIA_ROOT/secureboot/aura-uefi-db.cer"
SECUREBOOT_FINGERPRINT="$MEDIA_ROOT/secureboot/aura-uefi-db.fingerprint"
SECUREBOOT_PRESENT=0
if [ -e "$SECUREBOOT_CERT" ] || [ -e "$SECUREBOOT_FINGERPRINT" ]; then
    [ -s "$SECUREBOOT_CERT" ] && [ -s "$SECUREBOOT_FINGERPRINT" ] ||
        fail "Secure Boot certificate metadata is incomplete"
    SECUREBOOT_PRESENT=1
fi
SECUREBOOT_GRUB_EXPECTED=0
case "$ARCH" in
    x86_64|aarch64)
        if [ "$SECUREBOOT_PRESENT" -eq 1 ]; then
            SECUREBOOT_GRUB_EXPECTED=1
        fi
        ;;
esac

# The signed manifest is limited to the four core installer assets.
# Secure Boot media adds the certificate and fingerprint, plus the signed
# installed GRUB EFI image, menu, and menu signature on x86-64/AArch64.
# Reject unexpected paths and duplicate entries even with a valid signature.
awk -v rootfs="rootfs/aura-base-$ARCH.tar.gz" \
    -v kernel="boot/aura-kernel-image-$ARCH.deb" \
    -v meta="boot/aura-kernel-$ARCH.deb" \
    -v esp="boot/efi.img" \
    -v secureboot_cert="secureboot/aura-uefi-db.cer" \
    -v secureboot_fingerprint="secureboot/aura-uefi-db.fingerprint" \
    -v secureboot_grub="boot/aura-grub-$ARCH.efi" \
    -v secureboot_menu="boot/aura-grub-$ARCH.cfg" \
    -v secureboot_menu_signature="boot/aura-grub-$ARCH.cfg.sig" \
    -v secureboot_expected="$SECUREBOOT_PRESENT" \
    -v secureboot_grub_expected="$SECUREBOOT_GRUB_EXPECTED" \
    -v legacy_bios="$LEGACY_BIOS_PRESENT" \
    -v bios_marker="boot/aura-legacy-bios.marker" \
    -v bios_kernel="boot/vmlinuz-aura-installer" \
    -v bios_initramfs="boot/aura-installer-initramfs-x86_64.cpio.gz" '
    NF != 2 || length($1) != 64 || $1 !~ /^[[:xdigit:]]+$/ { invalid = 1; next }
    $2 == rootfs { seen_rootfs++; next }
    $2 == kernel { seen_kernel++; next }
    $2 == meta { seen_meta++; next }
    $2 == esp { seen_esp++; next }
    $2 == secureboot_cert { seen_secureboot_cert++; next }
    $2 == secureboot_fingerprint { seen_secureboot_fingerprint++; next }
    $2 == secureboot_grub { seen_secureboot_grub++; next }
    $2 == secureboot_menu { seen_secureboot_menu++; next }
    $2 == secureboot_menu_signature { seen_secureboot_menu_signature++; next }
    $2 == bios_marker { seen_bios_marker++; next }
    $2 == bios_kernel { seen_bios_kernel++; next }
    $2 == bios_initramfs { seen_bios_initramfs++; next }
    { invalid = 1 }
    END {
        expected_entries = (legacy_bios == 1 ? 6 : ((secureboot_expected == 1 ? 6 : 4) + (3 * secureboot_grub_expected)))
        if (invalid || NR != expected_entries || seen_rootfs != 1 || seen_kernel != 1 ||
            seen_meta != 1 ||
            (legacy_bios == 1 && (seen_bios_marker != 1 || seen_bios_kernel != 1 || seen_bios_initramfs != 1)) ||
            (legacy_bios != 1 && (seen_esp != 1 || seen_bios_marker || seen_bios_kernel || seen_bios_initramfs)) ||
            (secureboot_expected == 1 &&
             (seen_secureboot_cert != 1 || seen_secureboot_fingerprint != 1)) ||
            (secureboot_expected != 1 &&
             (seen_secureboot_cert || seen_secureboot_fingerprint)) ||
            (secureboot_grub_expected == 1 &&
             (seen_secureboot_grub != 1 || seen_secureboot_menu != 1 ||
              seen_secureboot_menu_signature != 1)) ||
            (secureboot_grub_expected != 1 &&
             (seen_secureboot_grub || seen_secureboot_menu || seen_secureboot_menu_signature)) ||
            (legacy_bios == 1 && secureboot_expected == 1)) {
            exit 1
        }
    }
' "$MANIFEST" || fail "payload manifest has unexpected or duplicate entries"

openssl pkeyutl -verify -pubin -inkey "$PUBLIC_KEY_FILE" -rawin \
    -in "$MANIFEST" -sigfile "$SIGNATURE" >/dev/null 2>&1 ||
    fail "Ed25519 signature is invalid or was not made by the trusted release key"

(
    cd "$MEDIA_ROOT"
    sha256sum --check --strict --status aura-payloads.sha256
) || fail "one or more signed installer payloads failed SHA-256 verification"

if [ "$SECUREBOOT_PRESENT" -eq 1 ]; then
    expected_fingerprint=$(awk '
        NF == 2 && $2 == "SHA256(aura-uefi-db.cer)" {
            value = toupper($1)
            count++
        }
        END {
            if (NR != 1 || count != 1) exit 1
            print value
        }
    ' "$SECUREBOOT_FINGERPRINT") ||
        fail "Secure Boot certificate fingerprint file is malformed"
    case "$expected_fingerprint" in
        ''|*[!0123456789ABCDEF]*) fail "Secure Boot certificate fingerprint is not hexadecimal" ;;
    esac
    [ "${#expected_fingerprint}" -eq 64 ] ||
        fail "Secure Boot certificate fingerprint must contain 64 hexadecimal characters"
    actual_fingerprint=$(openssl x509 -inform DER -in "$SECUREBOOT_CERT" -outform DER |
        sha256sum | awk '{print toupper($1)}')
    [ "$actual_fingerprint" = "$expected_fingerprint" ] ||
        fail "Secure Boot certificate fingerprint does not match the embedded certificate"
fi

printf 'AURA_MEDIA_SIGNATURE_OK\n'
