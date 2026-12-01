#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
TARGET_ARCH="${TARGET_ARCH:-}"
ROOTFS_DIR="${1:?Usage: build-signed-grub-efi.sh ROOTFS_DIR OUTPUT_DIR}"
OUTPUT_DIR="${2:?Usage: build-signed-grub-efi.sh ROOTFS_DIR OUTPUT_DIR}"
UEFI_PRIVATE_KEY_FILE="${AURA_UEFI_SECURE_BOOT_PRIVATE_KEY_FILE:-}"
UEFI_CERT_FILE="${AURA_UEFI_SECURE_BOOT_CERT_FILE:-}"
GRUB_PUBLIC_KEY_FILE="${AURA_GRUB_PUBLIC_KEY_FILE:-}"
GRUB_SIGNING_HOME="${AURA_GRUB_SIGNING_GNUPGHOME:-}"
GRUB_SIGNING_KEY_ID="${AURA_GRUB_SIGNING_KEY_ID:-}"
GRUB_TOOLCHAIN_VERSION="${AURA_GRUB_TOOLCHAIN_VERSION:-2.14-5}"

case "$TARGET_ARCH" in
  x86_64)
    GRUB_PLATFORM=x86_64-efi
    GRUB_FORMAT=x86_64-efi
    EFI_FILENAME=BOOTX64.EFI
    KERNEL_CMDLINE='aura.rootfs=1 console=ttyS0,115200n8'
    ;;
  aarch64)
    GRUB_PLATFORM=arm64-efi
    GRUB_FORMAT=arm64-efi
    EFI_FILENAME=BOOTAA64.EFI
    KERNEL_CMDLINE='aura.rootfs=1 console=ttyAMA0,115200'
    ;;
  *)
    echo "error: signed installed GRUB is currently supported only for x86_64 and aarch64." >&2
    exit 2
    ;;
esac

for input in "$UEFI_PRIVATE_KEY_FILE" "$UEFI_CERT_FILE" "$GRUB_PUBLIC_KEY_FILE"; do
  [[ -s "$input" ]] || {
    echo "error: required signing input is missing: $input" >&2
    exit 1
  }
done
[[ -d "$ROOTFS_DIR" ]] || {
  echo "error: target root filesystem is missing: $ROOTFS_DIR" >&2
  exit 1
}
[[ -n "$GRUB_SIGNING_HOME" && -d "$GRUB_SIGNING_HOME" && -n "$GRUB_SIGNING_KEY_ID" ]] || {
  echo "error: GRUB OpenPGP signing identity is not prepared." >&2
  exit 1
}
for command_name in sbsign sbverify openssl sha256sum; do
  command -v "$command_name" >/dev/null 2>&1 || {
    echo "error: required signed-GRUB build tool is missing: $command_name" >&2
    exit 1
  }
done
if [[ -n "${AURA_GRUB_MKIMAGE_BIN:-}" && ! -x "$AURA_GRUB_MKIMAGE_BIN" ]]; then
  echo "error: explicit GRUB image builder is not executable: $AURA_GRUB_MKIMAGE_BIN" >&2
  exit 1
fi

mkdir -p "$OUTPUT_DIR"
WORK_DIR="$(mktemp -d "${TMPDIR:-/tmp}/aura-signed-grub.XXXXXX")"
cleanup() { rm -rf "$WORK_DIR"; }
trap cleanup EXIT HUP INT TERM
EMBEDDED_CONFIG_FILE="$WORK_DIR/grub.cfg"
MENU_CONFIG_FILE="$OUTPUT_DIR/aura-grub.cfg"
UNSIGNED_EFI="$WORK_DIR/$EFI_FILENAME"
SIGNED_EFI="$OUTPUT_DIR/$EFI_FILENAME"
cat > "$EMBEDDED_CONFIG_FILE" <<'GRUB'
set check_signatures=enforce
search --no-floppy --label AURA_ROOTFS --set=root
configfile /boot/grub/aura-grub.cfg
GRUB
cat > "$MENU_CONFIG_FILE" <<GRUB
set timeout=5
set default=0
menuentry 'Aura OS (current)' --unrestricted {
    search --no-floppy --label AURA_ROOTFS --set=root
    probe --set=root_uuid --fs-uuid (\$root)
    linux /boot/vmlinuz-aura-current root=UUID=\$root_uuid $KERNEL_CMDLINE
GRUB
if [[ "$TARGET_ARCH" != "riscv64" ]]; then
  printf '    initrd /boot/aura-initramfs-current.cpio.gz\n' >> "$MENU_CONFIG_FILE"
fi
cat >> "$MENU_CONFIG_FILE" <<'GRUB'
}
menuentry 'Aura OS (current, Recovery Mode)' --unrestricted {
    search --no-floppy --label AURA_ROOTFS --set=root
    probe --set=root_uuid --fs-uuid ($root)
GRUB
printf '    linux /boot/vmlinuz-aura-current root=UUID=$root_uuid %s systemd.unit=aura-recovery.target\n' "$KERNEL_CMDLINE" >> "$MENU_CONFIG_FILE"
if [[ "$TARGET_ARCH" != "riscv64" ]]; then
  printf '    initrd /boot/aura-initramfs-current.cpio.gz\n' >> "$MENU_CONFIG_FILE"
fi
cat >> "$MENU_CONFIG_FILE" <<'GRUB'
}
menuentry 'Aura OS (fallback)' --unrestricted {
    search --no-floppy --label AURA_ROOTFS --set=root
    probe --set=root_uuid --fs-uuid ($root)
GRUB
printf '    linux /boot/vmlinuz-aura-fallback root=UUID=$root_uuid %s\n' "$KERNEL_CMDLINE" >> "$MENU_CONFIG_FILE"
if [[ "$TARGET_ARCH" != "riscv64" ]]; then
  printf '    initrd /boot/aura-initramfs-fallback.cpio.gz\n' >> "$MENU_CONFIG_FILE"
fi
cat >> "$MENU_CONFIG_FILE" <<'GRUB'
}
menuentry 'Aura OS (fallback, Recovery Mode)' --unrestricted {
    search --no-floppy --label AURA_ROOTFS --set=root
    probe --set=root_uuid --fs-uuid ($root)
GRUB
printf '    linux /boot/vmlinuz-aura-fallback root=UUID=$root_uuid %s systemd.unit=aura-recovery.target\n' "$KERNEL_CMDLINE" >> "$MENU_CONFIG_FILE"
if [[ "$TARGET_ARCH" != "riscv64" ]]; then
  printf '    initrd /boot/aura-initramfs-fallback.cpio.gz\n' >> "$MENU_CONFIG_FILE"
fi
printf '}\n' >> "$MENU_CONFIG_FILE"
chmod 0600 "$EMBEDDED_CONFIG_FILE" "$MENU_CONFIG_FILE"
gpg --batch --homedir "$GRUB_SIGNING_HOME" --local-user "$GRUB_SIGNING_KEY_ID" \
  --digest-algo SHA256 --detach-sign --output "$MENU_CONFIG_FILE.sig" "$MENU_CONFIG_FILE"
gpgv --keyring "$GRUB_PUBLIC_KEY_FILE" "$MENU_CONFIG_FILE.sig" "$MENU_CONFIG_FILE" >/dev/null
cp "$GRUB_PUBLIC_KEY_FILE" "$OUTPUT_DIR/grub-trusted-key.gpg"
chmod 0644 "$MENU_CONFIG_FILE" "$MENU_CONFIG_FILE.sig" "$OUTPUT_DIR/grub-trusted-key.gpg"

cp "$GRUB_PUBLIC_KEY_FILE" "$WORK_DIR/grub-trusted-key.gpg"
MODULES=(
  part_gpt
  ext2
  search
  search_label
  search_fs_uuid
  probe
  normal
  linux
  gzio
  pgp
  gcry_rsa
  gcry_sha1
  gcry_sha256
  configfile
  echo
  test
  regexp
  halt
  reboot
)

if [[ -n "${AURA_GRUB_MKIMAGE_BIN:-}" ]]; then
  # Explicit local tool override for developers and unit tests. The selected
  # binary must implement --disable-cli; unsupported binaries fail closed.
  MODULE_DIR="${AURA_GRUB_MODULE_DIR:-$ROOTFS_DIR/usr/lib/grub/$GRUB_PLATFORM}"
  [[ -d "$MODULE_DIR" ]] || {
    echo "error: explicit GRUB module directory is missing: $MODULE_DIR" >&2
    exit 1
  }
  for module in "${MODULES[@]}"; do
    [[ -s "$MODULE_DIR/$module.mod" ]] || {
      echo "error: required GRUB module is not available for $TARGET_ARCH: $module.mod" >&2
      exit 1
    }
  done
  "$AURA_GRUB_MKIMAGE_BIN" \
    --directory "$MODULE_DIR" \
    --format "$GRUB_FORMAT" \
    --output "$UNSIGNED_EFI" \
    --prefix /boot/grub \
    --pubkey "$WORK_DIR/grub-trusted-key.gpg" \
    --config "$EMBEDDED_CONFIG_FILE" \
    --compression auto \
    --disable-cli \
    --disable-shim-lock \
    "${MODULES[@]}"
else
  bash "$ROOT_DIR/scripts/build-grub-image-in-container.sh" \
    "$TARGET_ARCH" "$GRUB_FORMAT" "$WORK_DIR"
fi
[[ -s "$UNSIGNED_EFI" ]] || {
  echo "error: GRUB toolchain did not create the EFI loader." >&2
  exit 1
}

export AURA_UEFI_SECURE_BOOT_PRIVATE_KEY_FILE="$UEFI_PRIVATE_KEY_FILE"
export AURA_UEFI_SECURE_BOOT_CERT_FILE="$UEFI_CERT_FILE"
bash "$ROOT_DIR/scripts/sign-efi-image.sh" "$UNSIGNED_EFI" "$SIGNED_EFI"
sbverify --cert "$UEFI_CERT_FILE" "$SIGNED_EFI"

{
  printf 'Architecture: %s\n' "$TARGET_ARCH"
  printf 'EFI loader: %s\n' "$EFI_FILENAME"
  printf 'Firmware signature: UEFI Authenticode / RSA-SHA256\n'
  printf 'GRUB file verification: mandatory GPG detached signatures enforced in core.img via --pubkey\n'
  printf 'GRUB verification key fingerprint: %s\n' "$GRUB_SIGNING_KEY_ID"
  printf 'GRUB toolchain: Debian unstable GRUB %s (version-pinned packages)\n' "$GRUB_TOOLCHAIN_VERSION"
  printf 'Embedded bootstrap: %s\n' "$EMBEDDED_CONFIG_FILE"
  printf 'Signed external menu: %s\n' "$MENU_CONFIG_FILE"
  printf 'Signed external menu signature: %s\n' "$MENU_CONFIG_FILE.sig"
  printf 'GRUB configfile module: embedded\n'
  printf 'Console access: disabled; command-line access, menu editing, and rescue mode are disabled\n'
  printf 'EFI image: %s\n' "$SIGNED_EFI"
  printf 'EFI image SHA-256: '
  sha256sum "$SIGNED_EFI" | awk '{print $1}'
} > "$SIGNED_EFI.provenance.txt"
chmod 0644 "$SIGNED_EFI" "$SIGNED_EFI.provenance.txt"
printf 'Built firmware-signed GRUB with mandatory GPG verification: %s\n' "$SIGNED_EFI"
