#!/usr/bin/env bash
set -Eeuo pipefail

TARGET_ARCH="${1:?Usage: build-grub-image-in-container.sh ARCH FORMAT WORK_DIR}"
GRUB_FORMAT="${2:?Usage: build-grub-image-in-container.sh ARCH FORMAT WORK_DIR}"
WORK_DIR="${3:?Usage: build-grub-image-in-container.sh ARCH FORMAT WORK_DIR}"

GRUB_VERSION="${AURA_GRUB_TOOLCHAIN_VERSION:-2.14-5}"
GRUB_IMAGE="${AURA_GRUB_TOOLCHAIN_IMAGE:-debian:unstable-slim}"
case "$TARGET_ARCH" in
  x86_64) EFI_FILENAME=BOOTX64.EFI; GRUB_PLATFORM=x86_64-efi ;;
  aarch64) EFI_FILENAME=BOOTAA64.EFI; GRUB_PLATFORM=arm64-efi ;;
  *)
    echo "error: signed GRUB toolchain supports x86_64 and aarch64 only." >&2
    exit 2
    ;;
esac

command -v docker >/dev/null 2>&1 || {
  echo "error: Docker is required to build the pinned GRUB 2.14 Secure Boot image." >&2
  exit 1
}
[[ -d "$WORK_DIR" ]] || { echo "error: GRUB work directory is missing: $WORK_DIR" >&2; exit 1; }
[[ -s "$WORK_DIR/grub.cfg" ]] || { echo "error: embedded GRUB config is missing." >&2; exit 1; }
[[ -s "$WORK_DIR/grub-trusted-key.gpg" ]] || { echo "error: embedded GRUB public key is missing." >&2; exit 1; }
WORK_DIR="$(cd -- "$WORK_DIR" && pwd -P)"

docker run --pull=missing --rm --platform linux/amd64 \
  --volume "$WORK_DIR:/work" \
  --env TARGET_ARCH="$TARGET_ARCH" \
  --env GRUB_FORMAT="$GRUB_FORMAT" \
  --env GRUB_VERSION="$GRUB_VERSION" \
  --env GRUB_PLATFORM="$GRUB_PLATFORM" \
  "$GRUB_IMAGE" \
  sh -eu -c '
    export DEBIAN_FRONTEND=noninteractive
    apt-get update
    apt-get install -y --no-install-recommends \
      "grub2-common=$GRUB_VERSION" \
      "grub-efi-amd64-bin=$GRUB_VERSION" \
      ca-certificates
    grub-mkimage --help | grep -Fq -- "--disable-cli" || {
      echo "error: pinned GRUB toolchain does not support --disable-cli." >&2
      exit 1
    }
    if [ "$TARGET_ARCH" = "aarch64" ]; then
      dpkg --add-architecture arm64
      apt-get update
      mkdir -p /tmp/aura-grub-arm64
      cd /tmp
      apt-get download "grub-efi-arm64-bin:arm64=$GRUB_VERSION"
      arm64_package="$(find /tmp -maxdepth 1 -type f -name "grub-efi-arm64-bin_*_arm64.deb" -print -quit)"
      [ -n "$arm64_package" ] || {
        echo "error: pinned AArch64 GRUB module package was not downloaded." >&2
        exit 1
      }
      dpkg-deb -x "$arm64_package" /tmp/aura-grub-arm64
      MODULE_DIR="/tmp/aura-grub-arm64/usr/lib/grub/arm64-efi"
    else
      MODULE_DIR="/usr/lib/grub/x86_64-efi"
    fi
    [ -d "$MODULE_DIR" ] || {
      echo "error: GRUB module directory is missing: $MODULE_DIR" >&2
      exit 1
    }
    modules="part_gpt ext2 search search_label search_fs_uuid probe normal configfile linux gzio pgp gcry_rsa gcry_sha1 gcry_sha256 echo test regexp halt reboot"
    for module in $modules; do
      [ -s "$MODULE_DIR/$module.mod" ] || {
        echo "error: GRUB module missing for $TARGET_ARCH: $module.mod" >&2
        exit 1
      }
    done
    if [ "$TARGET_ARCH" = "x86_64" ]; then
      output=/work/BOOTX64.EFI
    else
      output=/work/BOOTAA64.EFI
    fi
    grub-mkimage \
      --directory "$MODULE_DIR" \
      --format "$GRUB_FORMAT" \
      --output "$output" \
      --prefix /boot/grub \
      --pubkey /work/grub-trusted-key.gpg \
      --config /work/grub.cfg \
      --compression auto \
      --disable-cli \
      --disable-shim-lock \
      $modules
    [ -s "$output" ] || {
      echo "error: GRUB 2.14 did not produce the EFI image." >&2
      exit 1
    }
    printf "GRUB version: "
    grub-mkimage --version
  '

OUTPUT_IMAGE="$WORK_DIR/$EFI_FILENAME"
[[ -s "$OUTPUT_IMAGE" ]] || {
  echo "error: GRUB toolchain container did not create $OUTPUT_IMAGE." >&2
  exit 1
}
printf 'Built GRUB %s EFI core image for %s: %s\n' "$GRUB_VERSION" "$TARGET_ARCH" "$OUTPUT_IMAGE"
