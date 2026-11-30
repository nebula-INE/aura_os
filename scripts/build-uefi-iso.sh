#!/usr/bin/env bash
set -Eeuo pipefail

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
TARGET_ARCH="${TARGET_ARCH:-}"
OUTPUT_DIR="${OUTPUT_DIR:-$ROOT_DIR/build/iso}"
STAGING_DIR="${STAGING_DIR:-$ROOT_DIR/build/iso/staging/$TARGET_ARCH}"
if [[ "${AURA_INSTALLER_MODE:-0}" == "1" ]]; then
  ESP_SIZE="${ESP_SIZE:-512M}"
else
  ESP_SIZE="${ESP_SIZE:-128M}"
fi
AURA_INSTALLER_MODE="${AURA_INSTALLER_MODE:-0}"
AURA_RELEASE_PRIVATE_KEY_FILE="${AURA_RELEASE_PRIVATE_KEY_FILE:-}"
AURA_RELEASE_PUBLIC_KEY_FILE="${AURA_RELEASE_PUBLIC_KEY_FILE:-}"
AURA_RELEASE_SIGNING_MODE="${AURA_RELEASE_SIGNING_MODE:-unconfigured}"
ROOTFS_ARCHIVE="${ROOTFS_ARCHIVE:-$ROOT_DIR/build/base-userspace/$TARGET_ARCH/aura-base-$TARGET_ARCH.tar.gz}"
ROOTFS_CHECKSUM="${ROOTFS_CHECKSUM:-$ROOTFS_ARCHIVE.sha256}"
KERNEL_IMAGE_PACKAGE="${KERNEL_IMAGE_PACKAGE:-$ROOT_DIR/build/kernel-packages/$TARGET_ARCH/aura-kernel-image-$TARGET_ARCH.deb}"
KERNEL_META_PACKAGE="${KERNEL_META_PACKAGE:-$ROOT_DIR/build/kernel-packages/$TARGET_ARCH/aura-kernel-$TARGET_ARCH.deb}"

case "$TARGET_ARCH" in
  x86_64)
    EFI_FILENAME=BOOTX64.EFI
    KERNEL_IMAGE="$ROOT_DIR/build/kernel-efi-iso/x86_64/arch/x86/boot/bzImage"
    FIRMWARE_PROFILE=OVMF-x86_64-UEFI
    FAT_LABEL=AURAX64
    ISO_LABEL=AURA_X86_64
    ;;
  aarch64)
    EFI_FILENAME=BOOTAA64.EFI
    KERNEL_IMAGE="$ROOT_DIR/build/kernel-efi-iso/aarch64/arch/arm64/boot/Image"
    FIRMWARE_PROFILE=AAVMF-aarch64-UEFI
    FAT_LABEL=AURAA64
    ISO_LABEL=AURA_AARCH64
    ;;
  riscv64)
    EFI_FILENAME=BOOTRISCV64.EFI
    KERNEL_IMAGE="$ROOT_DIR/build/kernel-efi-iso/riscv64/arch/riscv/boot/Image"
    FIRMWARE_PROFILE=EDK2-RISCV64-via-QEMU-virt-firmware
    FAT_LABEL=AURARV64
    ISO_LABEL=AURA_RISCV64
    ;;
  *)
    echo "error: TARGET_ARCH must be x86_64, aarch64, or riscv64." >&2
    exit 2
    ;;
esac

AURA_SECURE_BOOT="${AURA_SECURE_BOOT:-0}"
case "$AURA_SECURE_BOOT" in
  0) ;;
  1)
    KERNEL_IMAGE="$ROOT_DIR/build/kernel-efi-iso/$TARGET_ARCH/$EFI_FILENAME.signed"
    SECURE_BOOT_CERT_FILE="$ROOT_DIR/build/kernel-efi-iso/$TARGET_ARCH/aura-uefi-db.cer"
    SECURE_BOOT_FINGERPRINT_FILE="$ROOT_DIR/build/kernel-efi-iso/$TARGET_ARCH/aura-uefi-db.fingerprint"
    GRUB_EFI_IMAGE=""
    GRUB_MENU_CONFIG_FILE=""
    GRUB_MENU_CONFIG_SIGNATURE_FILE=""
    # The installed GRUB chain is required only by installable media. The
    # standalone boot-validation ISO launches its signed EFI-stub kernel
    # directly and must remain independent of the installed-system GRUB image.
    if [[ "$AURA_INSTALLER_MODE" == "1" ]]; then
      if [[ "$TARGET_ARCH" == "x86_64" || "$TARGET_ARCH" == "aarch64" ]]; then
        GRUB_EFI_IMAGE="$ROOT_DIR/build/grub-secureboot/$TARGET_ARCH/$EFI_FILENAME"
        GRUB_MENU_CONFIG_FILE="$ROOT_DIR/build/grub-secureboot/$TARGET_ARCH/aura-grub.cfg"
        GRUB_MENU_CONFIG_SIGNATURE_FILE="$GRUB_MENU_CONFIG_FILE.sig"
        for grub_input in "$GRUB_EFI_IMAGE" "$GRUB_MENU_CONFIG_FILE" "$GRUB_MENU_CONFIG_SIGNATURE_FILE"; do
          [[ -s "$grub_input" ]] || {
            echo "error: signed installed GRUB payload is missing: $grub_input" >&2
            exit 1
          }
        done
      fi
    fi
    for secure_boot_input in "$KERNEL_IMAGE" "$SECURE_BOOT_CERT_FILE" "$SECURE_BOOT_FINGERPRINT_FILE"; do
      [[ -s "$secure_boot_input" ]] || {
        echo "error: Secure Boot media input is missing: $secure_boot_input" >&2
        exit 1
      }
    done
    ;;
  *)
    echo "error: AURA_SECURE_BOOT must be 0 or 1." >&2
    exit 2
    ;;
esac

require_command() {
  command -v "$1" >/dev/null 2>&1 || {
    echo "error: required command not found: $1" >&2
    exit 1
  }
}

for cmd in truncate mformat mmd mcopy mdir xorriso sha256sum python3 openssl cmp; do
  require_command "$cmd"
done
if [[ ! -s "$KERNEL_IMAGE" ]]; then
  echo "error: architecture-specific EFI kernel is missing: $KERNEL_IMAGE" >&2
  exit 1
fi
case "$AURA_INSTALLER_MODE" in
  0) ;;
  1)
    for payload in "$ROOTFS_ARCHIVE" "$ROOTFS_CHECKSUM" "$KERNEL_IMAGE_PACKAGE" "$KERNEL_META_PACKAGE"; do
      if [[ ! -s "$payload" ]]; then
        echo "error: installable ISO payload is missing or empty: $payload" >&2
        exit 1
      fi
    done
    for key_file in "$AURA_RELEASE_PRIVATE_KEY_FILE" "$AURA_RELEASE_PUBLIC_KEY_FILE"; do
      if [[ -z "$key_file" || ! -s "$key_file" ]]; then
        echo "error: installable ISO signing key is missing: $key_file" >&2
        exit 1
      fi
    done
    derived_public_key="$(mktemp)"
    if ! openssl pkey -in "$AURA_RELEASE_PRIVATE_KEY_FILE" -pubout -out "$derived_public_key"; then
      rm -f "$derived_public_key"
      echo "error: could not derive the release public key." >&2
      exit 1
    fi
    if ! cmp -s "$derived_public_key" "$AURA_RELEASE_PUBLIC_KEY_FILE"; then
      rm -f "$derived_public_key"
      echo "error: release private and public keys do not match." >&2
      exit 1
    fi
    rm -f "$derived_public_key"
    ;;
  *)
    echo "error: AURA_INSTALLER_MODE must be 0 or 1." >&2
    exit 2
    ;;
esac

mkdir -p "$OUTPUT_DIR"
rm -rf "$STAGING_DIR"
mkdir -p "$STAGING_DIR/boot" "$STAGING_DIR/EFI/BOOT"
if [[ "$AURA_SECURE_BOOT" == "1" ]]; then
  mkdir -p "$STAGING_DIR/secureboot"
  cp "$SECURE_BOOT_CERT_FILE" "$STAGING_DIR/secureboot/aura-uefi-db.cer"
  cp "$SECURE_BOOT_FINGERPRINT_FILE" "$STAGING_DIR/secureboot/aura-uefi-db.fingerprint"
fi
if [[ "$AURA_SECURE_BOOT" == "1" && -n "${GRUB_EFI_IMAGE:-}" ]]; then
  cp "$GRUB_EFI_IMAGE" "$STAGING_DIR/boot/aura-grub-$TARGET_ARCH.efi"
  cp "$GRUB_MENU_CONFIG_FILE" "$STAGING_DIR/boot/aura-grub-$TARGET_ARCH.cfg"
  cp "$GRUB_MENU_CONFIG_SIGNATURE_FILE" "$STAGING_DIR/boot/aura-grub-$TARGET_ARCH.cfg.sig"
fi
if [[ "$AURA_INSTALLER_MODE" == "1" ]]; then
  mkdir -p "$STAGING_DIR/rootfs"
  cp "$ROOTFS_ARCHIVE" "$STAGING_DIR/rootfs/aura-base-$TARGET_ARCH.tar.gz"
  cp "$ROOTFS_CHECKSUM" "$STAGING_DIR/rootfs/aura-base-$TARGET_ARCH.tar.gz.sha256"
  cp "$KERNEL_IMAGE_PACKAGE" "$STAGING_DIR/boot/aura-kernel-image-$TARGET_ARCH.deb"
  cp "$KERNEL_META_PACKAGE" "$STAGING_DIR/boot/aura-kernel-$TARGET_ARCH.deb"
fi
ESP_IMAGE="$STAGING_DIR/boot/efi.img"
VOLUME_ID="$ISO_LABEL"
OUTPUT_ISO="$OUTPUT_DIR/aura-os-$TARGET_ARCH-uefi.iso"

echo "Creating a FAT32 El Torito EFI System Partition for $TARGET_ARCH..."
truncate -s "$ESP_SIZE" "$ESP_IMAGE"
mformat -i "$ESP_IMAGE" -F -v "$FAT_LABEL" ::
mmd -i "$ESP_IMAGE" ::/EFI
mmd -i "$ESP_IMAGE" ::/EFI/BOOT
mcopy -i "$ESP_IMAGE" "$KERNEL_IMAGE" "::/EFI/BOOT/$EFI_FILENAME"
mdir -i "$ESP_IMAGE" ::/
mdir -i "$ESP_IMAGE" ::/EFI/BOOT

if [[ "$AURA_INSTALLER_MODE" == "1" ]]; then
  cp "$AURA_RELEASE_PUBLIC_KEY_FILE" "$STAGING_DIR/aura-release-signing.pub"
  (
    cd "$STAGING_DIR"
    sha256sum \
      "rootfs/aura-base-$TARGET_ARCH.tar.gz" \
      "boot/aura-kernel-image-$TARGET_ARCH.deb" \
      "boot/aura-kernel-$TARGET_ARCH.deb" \
      "boot/efi.img" > aura-payloads.sha256
  if [[ "$AURA_SECURE_BOOT" == "1" && -n "${GRUB_EFI_IMAGE:-}" ]]; then
    (cd "$STAGING_DIR" && sha256sum \
      "boot/aura-grub-$TARGET_ARCH.efi" \
      "boot/aura-grub-$TARGET_ARCH.cfg" \
      "boot/aura-grub-$TARGET_ARCH.cfg.sig" >> aura-payloads.sha256)
  fi
  )
  if [[ "$AURA_SECURE_BOOT" == "1" ]]; then
    (cd "$STAGING_DIR" && sha256sum "secureboot/aura-uefi-db.cer" "secureboot/aura-uefi-db.fingerprint" >> aura-payloads.sha256)
  fi
  openssl pkeyutl -sign -rawin \
    -inkey "$AURA_RELEASE_PRIVATE_KEY_FILE" \
    -in "$STAGING_DIR/aura-payloads.sha256" \
    -out "$STAGING_DIR/aura-payloads.sha256.sig"
  cat > "$STAGING_DIR/README.txt" <<README
Aura OS $TARGET_ARCH UEFI install media (Debian 13 trixie)

Firmware profile: $FIRMWARE_PROFILE
EFI removable-media loader: EFI/BOOT/$EFI_FILENAME
The installer runs from a Debian 13 initramfs in memory.
The ISO carries a separate Debian rootfs archive and signed Debian kernel packages.

The Ed25519-signed payload manifest covers the rootfs archive, the
versioned kernel image .deb, its lifecycle meta .deb, and the EFI boot image.
Verify the detached ISO signature
with the Aura release public key before booting.
Signing mode: $AURA_RELEASE_SIGNING_MODE
Ed25519 public-key DER SHA-256 fingerprint: ${AURA_RELEASE_PUBLIC_KEY_FINGERPRINT:-unavailable}
Secure Boot EFI image signing: $AURA_SECURE_BOOT

The installer lists eligible disks and requires the operator to type:
  ERASE /dev/<target>
followed by:
  INSTALL AURA

It creates GPT, a 512 MiB FAT32 EFI System Partition, and an ext4 root
filesystem. Do not select a disk containing data you want to keep.
The installer never selects a target automatically.
README
  if [[ "$AURA_SECURE_BOOT" == "1" ]]; then
    cat >> "$STAGING_DIR/README.txt" <<SECUREBOOT

Secure Boot preview:
The EFI-stub installer image is Authenticode-signed. The authorized
certificate is at secureboot/aura-uefi-db.cer; compare its SHA-256 fingerprint
with an independently trusted release channel before enrolling it into UEFI db.
For x86-64 and AArch64, the installer also carries a firmware-signed GRUB
image with an embedded OpenPGP trust key and signature enforcement. Its
embedded bootstrap loads a separately GPG-signed menu from
/boot/grub/aura-grub.cfg. The versioned installed kernel and external
initramfs are also signed for GRUB.
The RISC-V installed GRUB chain is not included in this milestone.
Firmware-on validation with enrolled owner keys is not yet complete, so
disable Secure Boot after installation on every architecture.
SECUREBOOT
  fi
else
  cat > "$STAGING_DIR/README.txt" <<README
Aura OS $TARGET_ARCH UEFI boot media (bring-up prototype)

Firmware profile: $FIRMWARE_PROFILE
EFI removable-media loader: EFI/BOOT/$EFI_FILENAME
Boot medium: UEFI El Torito ISO9660 with an embedded FAT32 EFI System Partition.

This image is a boot-validation prototype. It starts the embedded Aura OS
initramfs and opens a serial console. Type 'p' then Enter to power off, or 'r' then Enter to reboot.
It is NOT an installer and does not install Aura OS onto a target disk.

See docs/installation-media.md in the Aura OS repository for current status.
README
fi

echo "Creating UEFI El Torito ISO..."
rm -f "$OUTPUT_ISO"
xorriso -as mkisofs \
  -iso-level 3 \
  -r -J \
  -V "$VOLUME_ID" \
  -e boot/efi.img \
  -no-emul-boot \
  -isohybrid-gpt-basdat \
  -o "$OUTPUT_ISO" \
  "$STAGING_DIR"

test -s "$OUTPUT_ISO"

REPORT_FILE="$OUTPUT_ISO.eltorito.txt"
xorriso -indev "$OUTPUT_ISO" -report_el_torito plain 2>&1 | tee "$REPORT_FILE"
grep -qi "El Torito" "$REPORT_FILE" || {
  echo "error: xorriso did not report an El Torito boot catalog." >&2
  exit 1
}
grep -Eqi "EFI|0xEF|0xef" "$REPORT_FILE" || {
  echo "error: ISO does not report an EFI El Torito boot entry." >&2
  exit 1
}

# Extract the EFI boot image again from the finished ISO and inspect its loader.
VERIFY_ESP="$OUTPUT_DIR/verify-$TARGET_ARCH-efi.img"
rm -f "$VERIFY_ESP"
xorriso -osirrox on -indev "$OUTPUT_ISO" -extract /boot/efi.img "$VERIFY_ESP"
mdir -i "$VERIFY_ESP" "::/EFI/BOOT/$EFI_FILENAME"
rm -f "$VERIFY_ESP"

(
  cd "$OUTPUT_DIR"
  sha256sum "$(basename "$OUTPUT_ISO")" > "$(basename "$OUTPUT_ISO").sha256"
)
if [[ "$AURA_INSTALLER_MODE" == "1" ]]; then
  openssl pkeyutl -sign -rawin \
    -inkey "$AURA_RELEASE_PRIVATE_KEY_FILE" \
    -in "$OUTPUT_ISO.sha256" \
    -out "$OUTPUT_ISO.sha256.sig"
  cp "$AURA_RELEASE_PUBLIC_KEY_FILE" "$OUTPUT_ISO.pub"
  actual_fingerprint="$(openssl pkey -pubin -in "$AURA_RELEASE_PUBLIC_KEY_FILE" -outform DER | sha256sum | awk '{print $1}')"
  if [[ -n "${AURA_RELEASE_PUBLIC_KEY_FINGERPRINT:-}" && "$actual_fingerprint" != "$AURA_RELEASE_PUBLIC_KEY_FINGERPRINT" ]]; then
    echo "error: release public-key fingerprint changed during the build." >&2
    exit 1
  fi
  printf '%s  Ed25519 public key DER SHA-256\n' "$actual_fingerprint" > "$OUTPUT_ISO.pub.fingerprint"
fi

python3 - "$OUTPUT_ISO" "$TARGET_ARCH" "$EFI_FILENAME" "$FIRMWARE_PROFILE" "$AURA_INSTALLER_MODE" "$AURA_RELEASE_SIGNING_MODE" "$AURA_SECURE_BOOT" "${AURA_UEFI_SECURE_BOOT_CERT_SHA256:-}" "${GRUB_EFI_IMAGE:-}" "${AURA_GRUB_SIGNING_FINGERPRINT:-}" \
  > "$OUTPUT_ISO.provenance.json" <<'PY'
import json
import sys
from pathlib import Path

image, architecture, loader, firmware, installer_mode, signing_mode, secure_boot, secure_boot_fingerprint, grub_image, grub_fingerprint = sys.argv[1:]
path = Path(image)
installer_ready = installer_mode == "1"
grub_signed = bool(grub_image) and Path(grub_image).is_file()
record = {
    "status": "built",
    "architecture": architecture,
    "format": "ISO9660",
    "boot_method": "UEFI El Torito; FAT32 EFI System Partition",
    "efi_fallback_loader": f"EFI/BOOT/{loader}",
    "firmware_profile": firmware,
    "image": path.name,
    "image_size_bytes": path.stat().st_size,
    "installer_ready": installer_ready,
    "purpose": "Debian 13 installer with GPT/ESP/rootfs deployment" if installer_ready else "interactive serial-console boot-validation prototype",
    "secure_boot": {
        "efi_stub_image_signed": secure_boot == "1",
        "signature_format": "UEFI Authenticode / PKCS#7" if secure_boot == "1" else None,
        "certificate_der_sha256": secure_boot_fingerprint or None,
        "installed_grub_authenticode_signed": grub_signed,
        "grub_file_signature_enforcement": grub_signed,
        "grub_openpgp_fingerprint": (grub_fingerprint or None) if grub_signed else None,
        "installed_system_chain_supported": False,
        "runtime_note": "UEFI Secure Boot firmware acceptance and owner-key enrollment remain unvalidated",
    },
}
if installer_ready:
    record["rootfs_archive"] = f"rootfs/aura-base-{architecture}.tar.gz"
    record["kernel_image_package"] = f"boot/aura-kernel-image-{architecture}.deb"
    record["kernel_meta_package"] = f"boot/aura-kernel-{architecture}.deb"
    if grub_signed:
        record["installed_grub_efi_payload"] = f"boot/aura-grub-{architecture}.efi"
    record["signed_payload_manifest"] = "aura-payloads.sha256"
    record["signed_payload_manifest_signature"] = "aura-payloads.sha256.sig"
    record["payload_signature"] = "Ed25519"
    record["iso_signature"] = f"{path.name}.sha256.sig"
    record["release_public_key"] = f"{path.name}.pub"
    record["release_public_key_fingerprint"] = f"{path.name}.pub.fingerprint"
    record["signing_mode"] = signing_mode
print(json.dumps(record, sort_keys=True, indent=2))
PY

printf 'Created bootable UEFI ISO: %s\n' "$OUTPUT_ISO"
cat "$OUTPUT_ISO.sha256"
cat "$OUTPUT_ISO.provenance.json"
