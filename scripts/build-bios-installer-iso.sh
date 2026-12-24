#!/usr/bin/env bash
set -Eeuo pipefail
ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
TARGET_ARCH="${TARGET_ARCH:-}"
OUTPUT_DIR="${OUTPUT_DIR:-$ROOT_DIR/build/iso}"
STAGING_DIR="${STAGING_DIR:-$ROOT_DIR/build/iso/staging/x86_64-bios}"
ROOTFS_ARCHIVE="${ROOTFS_ARCHIVE:-$ROOT_DIR/build/base-userspace/x86_64/aura-base-x86_64.tar.gz}"
ROOTFS_CHECKSUM="${ROOTFS_CHECKSUM:-$ROOTFS_ARCHIVE.sha256}"
KERNEL_IMAGE_PACKAGE="${KERNEL_IMAGE_PACKAGE:-$ROOT_DIR/build/kernel-packages/x86_64/aura-kernel-image-x86_64.deb}"
KERNEL_META_PACKAGE="${KERNEL_META_PACKAGE:-$ROOT_DIR/build/kernel-packages/x86_64/aura-kernel-x86_64.deb}"
INSTALLER_KERNEL="${INSTALLER_KERNEL:-$ROOT_DIR/build/kernel/arch/x86/boot/bzImage}"
INSTALLER_INITRAMFS="${INSTALLER_INITRAMFS:-$ROOT_DIR/build/installer-initramfs/x86_64/aura-installer-initramfs-x86_64.cpio.gz}"
AURA_RELEASE_PRIVATE_KEY_FILE="${AURA_RELEASE_PRIVATE_KEY_FILE:-}"
AURA_RELEASE_PUBLIC_KEY_FILE="${AURA_RELEASE_PUBLIC_KEY_FILE:-}"
AURA_RELEASE_SIGNING_MODE="${AURA_RELEASE_SIGNING_MODE:-unconfigured}"

[[ "$TARGET_ARCH" == "x86_64" ]] || { echo "error: Legacy BIOS media is x86-64 only." >&2; exit 2; }
for input in "$ROOTFS_ARCHIVE" "$ROOTFS_CHECKSUM" "$KERNEL_IMAGE_PACKAGE" "$KERNEL_META_PACKAGE" "$INSTALLER_KERNEL" "$INSTALLER_INITRAMFS" "$AURA_RELEASE_PRIVATE_KEY_FILE" "$AURA_RELEASE_PUBLIC_KEY_FILE"; do
  [[ -n "$input" && -s "$input" ]] || { echo "error: missing Legacy BIOS build input: $input" >&2; exit 1; }
done
for tool in grub-mkrescue xorriso openssl sha256sum python3; do
  command -v "$tool" >/dev/null 2>&1 || { echo "error: required tool unavailable: $tool" >&2; exit 1; }
done

derived_public_key="$(mktemp)"
trap 'rm -f "$derived_public_key"' EXIT HUP INT TERM
openssl pkey -in "$AURA_RELEASE_PRIVATE_KEY_FILE" -pubout -out "$derived_public_key"
cmp -s "$derived_public_key" "$AURA_RELEASE_PUBLIC_KEY_FILE" || { echo "error: release signing key pair does not match." >&2; exit 1; }
rm -f "$derived_public_key"
trap - EXIT HUP INT TERM

mkdir -p "$OUTPUT_DIR"
rm -rf "$STAGING_DIR"
mkdir -p "$STAGING_DIR/boot/grub" "$STAGING_DIR/rootfs"
cp "$ROOTFS_ARCHIVE" "$STAGING_DIR/rootfs/aura-base-x86_64.tar.gz"
cp "$ROOTFS_CHECKSUM" "$STAGING_DIR/rootfs/aura-base-x86_64.tar.gz.sha256"
cp "$KERNEL_IMAGE_PACKAGE" "$STAGING_DIR/boot/aura-kernel-image-x86_64.deb"
cp "$KERNEL_META_PACKAGE" "$STAGING_DIR/boot/aura-kernel-x86_64.deb"
cp "$INSTALLER_KERNEL" "$STAGING_DIR/boot/vmlinuz-aura-installer"
cp "$INSTALLER_INITRAMFS" "$STAGING_DIR/boot/aura-installer-initramfs-x86_64.cpio.gz"
printf '%s\n' "AURA_LEGACY_BIOS_MEDIA=1" > "$STAGING_DIR/boot/aura-legacy-bios.marker"

cat > "$STAGING_DIR/boot/grub/grub.cfg" <<'GRUB'
set default=0
set timeout=5
insmod biosdisk
insmod iso9660
insmod search_fs_file
insmod linux
menuentry "Aura OS Legacy BIOS installer" {
    search --no-floppy --file --set=root /boot/aura-legacy-bios.marker
    linux /boot/vmlinuz-aura-installer console=ttyS0,115200n8 rdinit=/init panic=-1 aura.iso=1
    initrd /boot/aura-installer-initramfs-x86_64.cpio.gz
}
GRUB

cp "$AURA_RELEASE_PUBLIC_KEY_FILE" "$STAGING_DIR/aura-release-signing.pub"
(
  cd "$STAGING_DIR"
  sha256sum rootfs-aura-base-x86_64.tar.gz \
    boot/aura-kernel-image-x86_64.deb boot/aura-kernel-x86_64.deb \
    boot/vmlinuz-aura-installer boot/aura-installer-initramfs-x86_64.cpio.gz \
    boot/aura-legacy-bios.marker > aura-payloads.sha256
)
openssl pkeyutl -sign -rawin -inkey "$AURA_RELEASE_PRIVATE_KEY_FILE" \
  -in "$STAGING_DIR/aura-payloads.sha256" -out "$STAGING_DIR/aura-payloads.sha256.sig"

cat > "$STAGING_DIR/README.txt" <<'README'
Aura OS x86-64 Legacy BIOS installer media
Boot method: GRUB i386-pc El Torito boot image.
Firmware: legacy PC BIOS / SeaBIOS.
Disk layout: GPT, 2 MiB BIOS Boot Partition, ext4 root.
UEFI and Secure Boot are not provided by this BIOS-only image.

The signed manifest is verified before disk selection. Installation requires
an explicit target and two destructive confirmations. All target-disk data
will be erased.
README

OUTPUT_ISO="$OUTPUT_DIR/aura-os-x86_64-bios.iso"
rm -f "$OUTPUT_ISO"
grub-mkrescue --modules="biosdisk iso9660 search_fs_file linux" --output="$OUTPUT_ISO" "$STAGING_DIR"
[[ -s "$OUTPUT_ISO" ]] || { echo "error: GRUB did not create the BIOS ISO." >&2; exit 1; }
REPORT_FILE="$OUTPUT_ISO.eltorito.txt"
xorriso -indev "$OUTPUT_ISO" -report_el_torito plain 2>&1 | tee "$REPORT_FILE"
grep -Eqi "BIOS|Platform.*0x00|platform.*x86" "$REPORT_FILE" || { echo "error: ISO does not report a BIOS El Torito boot entry." >&2; exit 1; }

(
  cd "$OUTPUT_DIR"
  sha256sum "$(basename "$OUTPUT_ISO")" > "$(basename "$OUTPUT_ISO").sha256"
)
openssl pkeyutl -sign -rawin -inkey "$AURA_RELEASE_PRIVATE_KEY_FILE" \
  -in "$OUTPUT_ISO.sha256" -out "$OUTPUT_ISO.sha256.sig"
cp "$AURA_RELEASE_PUBLIC_KEY_FILE" "$OUTPUT_ISO.pub"
fingerprint="$(openssl pkey -pubin -in "$AURA_RELEASE_PUBLIC_KEY_FILE" -outform DER | sha256sum | awk '{print $1}')"
printf '%s  Ed25519 public-key DER SHA-256\n' "$fingerprint" > "$OUTPUT_ISO.pub.fingerprint"
python3 - "$OUTPUT_ISO" "$AURA_RELEASE_SIGNING_MODE" "$fingerprint" <<'PY' > "$OUTPUT_ISO.provenance.json"
import json, sys
from pathlib import Path
image, mode, fingerprint = sys.argv[1:]
p = Path(image)
print(json.dumps({
  "status": "built", "architecture": "x86_64", "format": "ISO9660",
  "boot_method": "Legacy BIOS GRUB i386-pc El Torito",
  "firmware_profile": "Legacy x86 PC BIOS / QEMU SeaBIOS",
  "installer_ready": True, "secure_boot": False,
  "disk_layout": "GPT / 2 MiB BIOS Boot Partition / ext4 root",
  "image": p.name, "image_size_bytes": p.stat().st_size,
  "signing_mode": mode, "release_public_key_der_sha256": fingerprint
}, sort_keys=True, indent=2))
PY
printf 'Created x86-64 Legacy BIOS installer ISO: %s\n' "$OUTPUT_ISO"
cat "$OUTPUT_ISO.sha256"
cat "$OUTPUT_ISO.provenance.json"
