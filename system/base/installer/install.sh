#!/bin/sh
# Destructive disk installer. A target is never selected automatically.
set -eu

PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
export PATH
export LC_ALL=C
umask 077

if [ -r /usr/lib/aura/installer/ui.sh ]; then
    . /usr/lib/aura/installer/ui.sh
fi

MEDIA_ROOT=/run/aura-media
MEDIA_DEVICE="${AURA_MEDIA_DEVICE:-}"
ARCH="${AURA_TARGET_ARCH:-}"
ROOTFS_ARCHIVE="$MEDIA_ROOT/rootfs/aura-base-$ARCH.tar.gz"
KERNEL_IMAGE_PACKAGE="$MEDIA_ROOT/boot/aura-kernel-image-$ARCH.deb"
KERNEL_META_PACKAGE="$MEDIA_ROOT/boot/aura-kernel-$ARCH.deb"

ROOT_MNT=/mnt/aura-root
ESP_MNT="$ROOT_MNT/boot/efi"
CANDIDATES_FILE=/run/aura-install-candidates
ROOT_MOUNTED=0
ESP_MOUNTED=0

cleanup() {
    if [ "$ESP_MOUNTED" -eq 1 ]; then
        umount "$ESP_MNT" 2>/dev/null || true
    fi
    if [ "$ROOT_MOUNTED" -eq 1 ]; then
        umount "$ROOT_MNT" 2>/dev/null || true
    fi
}
trap cleanup EXIT HUP INT TERM

fail() {
    if command -v aura_ui_error >/dev/null 2>&1; then
        aura_ui_error "$*" || true
    else
        echo "[Aura OS] ERROR: $*" >&2
    fi
    exit 1
}

[ "$(id -u)" = 0 ] || fail "installer must run as root."
case "$ARCH:$(uname -m)" in
    x86_64:x86_64|aarch64:aarch64|riscv64:riscv64) ;;
    *) fail "installer architecture does not match this machine." ;;
esac
BOOT_MODE=uefi
if [ ! -d /sys/firmware/efi ]; then
    [ "$ARCH" = x86_64 ] || fail "Legacy BIOS installation is supported only on x86-64."
    [ -s "$MEDIA_ROOT/boot/aura-legacy-bios.marker" ] ||
        fail "this ISO does not provide the x86-64 Legacy BIOS installer path."
    BOOT_MODE=legacy-bios
fi
[ -b "$MEDIA_DEVICE" ] || fail "installer media device is missing."
# Verify the publisher signature and every payload hash before enumerating disks.
[ -s "$ROOTFS_ARCHIVE" ] || fail "Debian root filesystem archive is missing."
[ -s "$KERNEL_IMAGE_PACKAGE" ] || fail "versioned kernel image package is missing."
[ -s "$KERNEL_META_PACKAGE" ] || fail "kernel lifecycle package is missing."
/bin/sh /usr/lib/aura/installer/verify-media.sh "$MEDIA_ROOT" ||
    fail "installer media signature or signed payload verification failed."

case "$ARCH" in
    x86_64)
        GRUB_TARGET=x86_64-efi
        EFI_LOADER=BOOTX64.EFI
        KERNEL_CMDLINE="aura.rootfs=1 console=ttyS0,115200n8"
        ;;
    aarch64)
        GRUB_TARGET=arm64-efi
        EFI_LOADER=BOOTAA64.EFI
        KERNEL_CMDLINE="aura.rootfs=1 console=ttyAMA0,115200"
        ;;
    riscv64)
        GRUB_TARGET=riscv64-efi
        EFI_LOADER=BOOTRISCV64.EFI
        KERNEL_CMDLINE="aura.rootfs=1 console=ttyS0,115200"
        # RV64GC embeds the persistent-root /init in its installed kernel.
        ;;
    *) fail "unsupported target architecture: $ARCH" ;;
esac
if [ "$BOOT_MODE" = legacy-bios ]; then
    GRUB_TARGET=i386-pc
fi

for command_name in lsblk sfdisk blockdev wipefs mkfs.ext4 blkid \
                    udevadm tar grub-install sha256sum openssl dpkg chroot; do
    command -v "$command_name" >/dev/null 2>&1 ||
        fail "required installer command is unavailable: $command_name"
done
if [ "$BOOT_MODE" != legacy-bios ]; then
    command -v mkfs.fat >/dev/null 2>&1 ||
        fail "required installer command is unavailable: mkfs.fat"
fi

[ -d /sys/class/block ] || fail "sysfs block-device inventory is unavailable."
mkdir -p "$ROOT_MNT" "$ESP_MNT"

if command -v aura_ui_message >/dev/null 2>&1 && aura_ui_is_dialog; then
    aura_ui_message "Welcome to Aura OS" \
        "The guided installer will help you install Aura OS.\n\nThe recommended installation uses the full selected disk and creates the standard boot and system partitions.\n\nAll existing data on the disk you confirm will be erased. The installer media and disks currently in use are excluded."
fi

# Resolve the complete ancestry of the live medium so it can never be selected
# as an installation target (also protects hybrid USB media).
MEDIA_ANCESTRY="$(lsblk --inverse --list --noheadings --paths --output NAME "$MEDIA_DEVICE" 2>/dev/null || printf '%s\n' "$MEDIA_DEVICE")"
: > "$CANDIDATES_FILE"
set --

if ! aura_ui_is_dialog 2>/dev/null; then
    echo
    echo "Available installation disks (minimum size: 4 GiB):"
    echo "The installer media and disks with mounted filesystems are excluded."
fi
disk_index=0
for disk in $(lsblk --nodeps --noheadings --paths --output NAME,TYPE |
              awk '$2 == "disk" { print $1 }'); do
    [ -b "$disk" ] || continue
    if printf '%s\n' "$MEDIA_ANCESTRY" | grep -Fqx -- "$disk"; then
        continue
    fi

    disk_name="$(basename "$disk")"
    # lsblk reports zram as TYPE=disk on some systems. Never offer temporary
    # memory-backed, loop, RAM-disk, NBD, or floppy devices as install targets.
    case "$disk_name" in
        zram*|loop*|ram*|nbd*|fd*) continue ;;
    esac
    [ -r "/sys/class/block/$disk_name/ro" ] || continue
    [ "$(cat "/sys/class/block/$disk_name/ro")" = 0 ] || continue

    # Do not wipe any disk with a mounted descendant or active swap.
    mounted="$(lsblk --list --noheadings --paths --output MOUNTPOINTS "$disk" |
               sed '/^[[:space:]]*$/d')"
    [ -z "$mounted" ] || continue
    has_active_swap=0
    while IFS= read -r active_swap; do
        [ -n "$active_swap" ] || continue
        if lsblk --list --noheadings --paths --output NAME "$disk" |
           grep -Fqx -- "$active_swap"; then
            has_active_swap=1
            break
        fi
    done <<SWAP_DEVICES
$(swapon --noheadings --raw --output NAME 2>/dev/null || true)
SWAP_DEVICES
    [ "$has_active_swap" -eq 0 ] || continue

    # Do not destroy disks or partitions currently held by device-mapper,
    # LVM, mdraid, multipath, or another kernel block-device consumer.
    has_holders=0
    while IFS= read -r child_device; do
        [ -n "$child_device" ] || continue
        child_name="$(basename "$child_device")"
        for holder in "/sys/class/block/$child_name/holders/"*; do
            if [ -e "$holder" ]; then
                has_holders=1
                break
            fi
        done
        [ "$has_holders" -eq 0 ] || break
    done <<BLOCK_DEVICES
$(lsblk --list --noheadings --paths --output NAME "$disk")
BLOCK_DEVICES
    [ "$has_holders" -eq 0 ] || continue

    size_bytes="$(blockdev --getsize64 "$disk")"
    [ "$size_bytes" -ge 4294967296 ] || continue

    disk_index=$((disk_index + 1))
    printf '%s\n' "$disk" >> "$CANDIDATES_FILE"
    disk_size_gib=$((size_bytes / 1073741824))
    disk_model="$(lsblk --nodeps --noheadings --output MODEL "$disk" | sed 's/^[[:space:]]*//;s/[[:space:]]*$//')"
    disk_transport="$(lsblk --nodeps --noheadings --output TRAN "$disk" | sed 's/^[[:space:]]*//;s/[[:space:]]*$//')"
    disk_description="$disk - ${disk_size_gib} GiB"
    [ -n "$disk_model" ] && disk_description="$disk_description - $disk_model"
    [ -n "$disk_transport" ] && disk_description="$disk_description - $disk_transport"
    if aura_ui_is_dialog; then
        set -- "$@" "$disk_index" "$disk_description"
    else
        printf '  %s) %s\n' "$disk_index" "$(lsblk --nodeps --noheadings --output SIZE,MODEL,TRAN "$disk")"
    fi
done

[ "$disk_index" -gt 0 ] || fail "no eligible installation disk was found."

if aura_ui_is_dialog; then
    selection="$(aura_ui_menu "Choose installation disk" \
        "Select the whole disk to use. Its existing data will be erased:" "$@")" ||
        fail "disk selection was cancelled. No disk was changed."
else
    echo
    printf 'Select the target disk number: '
    IFS= read -r selection
fi
case "$selection" in
    ''|*[!0-9]*) fail "invalid disk selection." ;;
esac
TARGET_DISK="$(sed -n "${selection}p" "$CANDIDATES_FILE")"
[ -n "$TARGET_DISK" ] || fail "the selected disk number is not available."

# Revalidate the selected device immediately before asking for destructive consent.
[ -b "$TARGET_DISK" ] || fail "selected disk disappeared."
TARGET_DEVICE_ID="$(cat "/sys/class/block/$(basename "$TARGET_DISK")/dev")"
[ "$(lsblk --nodeps --noheadings --output TYPE "$TARGET_DISK")" = disk ] ||
    fail "selected device is no longer a whole disk."
printf '%s\n' "$MEDIA_ANCESTRY" | grep -Fqx -- "$TARGET_DISK" &&
    fail "refusing to overwrite the installer medium."
mounted="$(lsblk --list --noheadings --paths --output MOUNTPOINTS "$TARGET_DISK" |
           sed '/^[[:space:]]*$/d')"
[ -z "$mounted" ] || fail "selected disk now has a mounted filesystem."
while IFS= read -r child_device; do
    [ -n "$child_device" ] || continue
    child_name="$(basename "$child_device")"
    for holder in "/sys/class/block/$child_name/holders/"*; do
        [ ! -e "$holder" ] || fail "selected disk or a partition is held by another block-device consumer."
    done
done <<BLOCK_DEVICES
$(lsblk --list --noheadings --paths --output NAME "$TARGET_DISK")
BLOCK_DEVICES
[ "$(cat "/sys/class/block/$(basename "$TARGET_DISK")/ro")" = 0 ] ||
    fail "selected disk is read-only."
[ "$(blockdev --getsize64 "$TARGET_DISK")" -ge 4294967296 ] ||
    fail "selected disk is smaller than 4 GiB."
while IFS= read -r active_swap; do
    [ -n "$active_swap" ] || continue
    if lsblk --list --noheadings --paths --output NAME "$TARGET_DISK" |
       grep -Fqx -- "$active_swap"; then
        fail "selected disk has active swap on $active_swap."
    fi
done <<SWAP_DEVICES
$(swapon --noheadings --raw --output NAME 2>/dev/null || true)
SWAP_DEVICES

if aura_ui_is_dialog; then
    if [ "$BOOT_MODE" = legacy-bios ]; then
        disk_layout="GPT / 2 MiB BIOS Boot Partition / ext4 root (remaining space)"
    else
        disk_layout="GPT / 512 MiB FAT32 EFI / ext4 root (remaining space)"
    fi
    disk_summary="$(lsblk --nodeps --output NAME,SIZE,MODEL,TRAN "$TARGET_DISK")"
    aura_ui_message "Review installation target" \
        "Boot mode: $BOOT_MODE\n\nTarget disk:\n$disk_summary\n\nLayout:\n$disk_layout\n\nWARNING: ALL DATA ON $TARGET_DISK WILL BE DESTROYED."
    confirmation="$(aura_ui_input "First safety confirmation" \
        "Type exactly: ERASE $TARGET_DISK" "") ||
        fail "disk erase confirmation was cancelled."
    [ "$confirmation" = "ERASE $TARGET_DISK" ] ||
        fail "disk erase confirmation did not match."
    final_confirmation="$(aura_ui_input "Final confirmation" \
        "This is the last check before writing. Type exactly: INSTALL AURA" "") ||
        fail "final installation confirmation was cancelled."
else
    echo
    echo "DESTRUCTIVE OPERATION"
    echo "  Target: $TARGET_DISK"
    lsblk --nodeps --output NAME,SIZE,MODEL,TRAN "$TARGET_DISK"
    if [ "$BOOT_MODE" = legacy-bios ]; then
        echo "  Layout: GPT / 2 MiB BIOS Boot Partition / ext4 root (remaining space)"
    else
        echo "  Layout: GPT / 512 MiB FAT32 EFI / ext4 root (remaining space)"
    fi
    echo "  ALL DATA ON $TARGET_DISK WILL BE DESTROYED."
    printf 'Type ERASE %s to confirm: ' "$TARGET_DISK"
    IFS= read -r confirmation
    [ "$confirmation" = "ERASE $TARGET_DISK" ] ||
        fail "disk erase confirmation did not match."
    printf 'Final confirmation: type INSTALL AURA to begin writing: '
    IFS= read -r final_confirmation
fi
[ "$final_confirmation" = "INSTALL AURA" ] ||
    fail "final installation confirmation did not match."

# Revalidate the exact kernel device identity and every exclusion once more
# after the destructive confirmations, immediately before the first disk write.
[ -b "$TARGET_DISK" ] || fail "selected disk disappeared before writing."
[ "$(lsblk --nodeps --noheadings --output TYPE "$TARGET_DISK")" = disk ] ||
    fail "selected path is no longer a whole disk."
CURRENT_DEVICE_ID="$(cat "/sys/class/block/$(basename "$TARGET_DISK")/dev")"
[ "$CURRENT_DEVICE_ID" = "$TARGET_DEVICE_ID" ] ||
    fail "selected device identity changed during confirmation."
printf '%s\n' "$MEDIA_ANCESTRY" | grep -Fqx -- "$TARGET_DISK" &&
    fail "refusing to overwrite the installer medium."
[ "$(cat "/sys/class/block/$(basename "$TARGET_DISK")/ro")" = 0 ] ||
    fail "selected disk became read-only."
[ "$(blockdev --getsize64 "$TARGET_DISK")" -ge 4294967296 ] ||
    fail "selected disk became smaller than 4 GiB."
mounted="$(lsblk --list --noheadings --paths --output MOUNTPOINTS "$TARGET_DISK" |
           sed '/^[[:space:]]*$/d')"
[ -z "$mounted" ] || fail "selected disk acquired a mounted filesystem."
while IFS= read -r active_swap; do
    [ -n "$active_swap" ] || continue
    if lsblk --list --noheadings --paths --output NAME "$TARGET_DISK" |
       grep -Fqx -- "$active_swap"; then
        fail "selected disk acquired active swap on $active_swap."
    fi
done <<SWAP_DEVICES
$(swapon --noheadings --raw --output NAME 2>/dev/null || true)
SWAP_DEVICES
while IFS= read -r child_device; do
    [ -n "$child_device" ] || continue
    child_name="$(basename "$child_device")"
    for holder in "/sys/class/block/$child_name/holders/"*; do
        [ ! -e "$holder" ] || fail "selected disk acquired a block-device holder."
    done
done <<BLOCK_DEVICES
$(lsblk --list --noheadings --paths --output NAME "$TARGET_DISK")
BLOCK_DEVICES

aura_ui_progress "Step 1 of 5: Rechecking the selected disk and preparing the partition layout."
if ! aura_ui_is_dialog; then
    echo
    echo "Installing Aura OS to $TARGET_DISK..."
fi

# UEFI uses an ESP + root. Legacy BIOS uses the GPT BIOS Boot Partition
# required by GRUB i386-pc plus the same ext4 root filesystem.
wipefs --all --force "$TARGET_DISK"
if [ "$BOOT_MODE" = legacy-bios ]; then
    sfdisk --wipe always --wipe-partitions always "$TARGET_DISK" <<'PARTITIONS'
label: gpt
unit: sectors
,2M,21686148-6449-6E6F-744E-656564454649
,,L
PARTITIONS
else
    sfdisk --wipe always --wipe-partitions always "$TARGET_DISK" <<'PARTITIONS'
label: gpt
unit: sectors
,512M,U
,,L
PARTITIONS
fi
blockdev --rereadpt "$TARGET_DISK" || true
udevadm settle --timeout=30 || true
aura_ui_progress "Step 2 of 5: Creating and formatting the Aura system partitions."

partition_for_number() {
    lsblk --list --noheadings --paths --output NAME,PARTN "$TARGET_DISK" |
        awk -v wanted="$1" '$2 == wanted { print $1; exit }'
}

ESP_PART=""
ROOT_PART=""
attempt=0
while [ "$attempt" -lt 30 ]; do
    if [ "$BOOT_MODE" = legacy-bios ]; then
        ROOT_PART="$(partition_for_number 2)"
    else
        ESP_PART="$(partition_for_number 1)"
        ROOT_PART="$(partition_for_number 2)"
    fi
    [ -n "$ROOT_PART" ] && {
        [ "$BOOT_MODE" = legacy-bios ] || [ -n "$ESP_PART" ]
    } && break
    attempt=$((attempt + 1))
    sleep 1
done
[ -b "$ROOT_PART" ] || fail "root partition was not created or discovered."
if [ "$BOOT_MODE" != legacy-bios ]; then
    [ -b "$ESP_PART" ] || fail "EFI partition was not created or discovered."
    mkfs.fat -F 32 -n AURA_EFI "$ESP_PART"
    ESP_UUID="$(blkid -s UUID -o value "$ESP_PART")"
    [ -n "$ESP_UUID" ] || fail "could not read the new EFI filesystem UUID."
fi

# Keep 1% of ext4 blocks reserved for privileged recovery when root is full.
mkfs.ext4 -F -m 1 -L AURA_ROOTFS "$ROOT_PART"
ROOT_UUID="$(blkid -s UUID -o value "$ROOT_PART")"
[ -n "$ROOT_UUID" ] || fail "could not read the new root filesystem UUID."
mount -t ext4 "$ROOT_PART" "$ROOT_MNT"
ROOT_MOUNTED=1
aura_ui_progress "Step 3 of 5: Copying the offline Aura OS system files."
tar --numeric-owner --xattrs --acls --same-owner \
    -xzf "$ROOTFS_ARCHIVE" -C "$ROOT_MNT"

mkdir -p "$ROOT_MNT/boot" "$ROOT_MNT/etc" "$ROOT_MNT/boot/grub"
if [ "$BOOT_MODE" = legacy-bios ]; then
    cat > "$ROOT_MNT/etc/fstab" <<EOF
UUID=$ROOT_UUID / ext4 defaults,noatime,errors=remount-ro 0 1
EOF
else
    mkdir -p "$ESP_MNT"
    mount -t vfat -o umask=0077 "$ESP_PART" "$ESP_MNT"
    ESP_MOUNTED=1
    cat > "$ROOT_MNT/etc/fstab" <<EOF
UUID=$ROOT_UUID / ext4 defaults,noatime,errors=remount-ro 0 1
UUID=$ESP_UUID /boot/efi vfat umask=0077 0 2
EOF
fi

cat > "$ROOT_MNT/etc/default/grub" <<'EOF'
GRUB_DEFAULT=saved
GRUB_TIMEOUT=5
GRUB_DISTRIBUTOR="Aura OS"
GRUB_CMDLINE_LINUX="aura.rootfs=1"
GRUB_CMDLINE_LINUX_DEFAULT=""
EOF

aura_ui_progress "Step 4 of 5: Installing and configuring the bootloader."
# Secure Boot media carries a GRUB EFI executable whose core image already
# embeds the GPG trust key and an enforcement policy. Never run grub-install
# over that signed image: doing so would replace it with an unsigned loader.
EFI_DIR="$ESP_MNT/EFI/BOOT"
mkdir -p "$ROOT_MNT/etc/aura-kernel"
if [ "$BOOT_MODE" != legacy-bios ]; then
    mkdir -p "$EFI_DIR"
fi
SECURE_BOOT_MEDIA=0
if [ -s "$MEDIA_ROOT/secureboot/aura-uefi-db.cer" ]; then
    SECURE_BOOT_MEDIA=1
fi
if [ "$BOOT_MODE" = legacy-bios ]; then
    [ "$SECURE_BOOT_MEDIA" -eq 0 ] ||
        fail "UEFI Secure Boot payloads must not be used in Legacy BIOS mode."
    grub-install \
        --target=i386-pc \
        --boot-directory="$ROOT_MNT/boot" \
        --recheck \
        "$TARGET_DISK"
elif [ "$SECURE_BOOT_MEDIA" -eq 1 ] &&
   { [ "$ARCH" = x86_64 ] || [ "$ARCH" = aarch64 ]; }; then
    SIGNED_GRUB_IMAGE="$MEDIA_ROOT/boot/aura-grub-$ARCH.efi"
    SIGNED_GRUB_CONFIG="$MEDIA_ROOT/boot/aura-grub-$ARCH.cfg"
    [ -s "$SIGNED_GRUB_IMAGE" ] || fail "signed installed GRUB image is missing for $ARCH."
    [ -s "$SIGNED_GRUB_CONFIG" ] && [ -s "$SIGNED_GRUB_CONFIG.sig" ] ||
        fail "signed installed GRUB menu or detached signature is missing for $ARCH."
    install -m 0644 "$SIGNED_GRUB_IMAGE" "$EFI_DIR/$EFI_LOADER"
    mkdir -p "$ROOT_MNT/boot/grub"
    install -m 0644 "$SIGNED_GRUB_CONFIG" "$ROOT_MNT/boot/grub/aura-grub.cfg"
    install -m 0644 "$SIGNED_GRUB_CONFIG.sig" "$ROOT_MNT/boot/grub/aura-grub.cfg.sig"
    : > "$ROOT_MNT/etc/aura-kernel/secureboot"
    chmod 0644 "$ROOT_MNT/etc/aura-kernel/secureboot"
else
    # The RISC-V firmware path remains outside the installed Secure Boot
    # claim; keep the existing native GRUB installation path there.
    grub-install \
        --target="$GRUB_TARGET" \
        --efi-directory="$ESP_MNT" \
        --boot-directory="$ROOT_MNT/boot" \
        --bootloader-id=Aura \
        --no-nvram \
        --removable \
        --recheck \
        "$TARGET_DISK"
fi

# Persist architecture and the exact GRUB command line before installing the
# versioned packages. The signed GRUB config uses the stable root filesystem
# label and probes its UUID at boot, avoiding mutable unsigned grub.cfg files.
printf '%s\n' "$ARCH" > "$ROOT_MNT/etc/aura-kernel/architecture"
printf '%s\n' "$KERNEL_CMDLINE" > "$ROOT_MNT/etc/aura-kernel/cmdline"
chmod 0644 "$ROOT_MNT/etc/aura-kernel/architecture" "$ROOT_MNT/etc/aura-kernel/cmdline"

if [ "$BOOT_MODE" != legacy-bios ]; then
    [ -s "$EFI_DIR/$EFI_LOADER" ] ||
        fail "GRUB did not create the UEFI fallback loader $EFI_LOADER."
fi

# Install the signed versioned image package and lifecycle meta package into
# the matching target root. The post-install hook writes the initial GRUB menu.
install -m 0644 "$KERNEL_IMAGE_PACKAGE" "$ROOT_MNT/tmp/aura-kernel-image-$ARCH.deb"
install -m 0644 "$KERNEL_META_PACKAGE" "$ROOT_MNT/tmp/aura-kernel-$ARCH.deb"
aura_ui_progress "Step 5 of 5: Installing the verified kernel packages and finalizing."
chroot "$ROOT_MNT" /usr/bin/dpkg -i \
    "/tmp/aura-kernel-image-$ARCH.deb" "/tmp/aura-kernel-$ARCH.deb"
rm -f "$ROOT_MNT/tmp/aura-kernel-image-$ARCH.deb" "$ROOT_MNT/tmp/aura-kernel-$ARCH.deb"


mkdir -p "$ROOT_MNT/var/lib/aura"
{
    printf 'format=1\n'
    printf 'architecture=%s\n' "$ARCH"
    printf 'debian_suite=trixie\n'
    printf 'target_disk=%s\n' "$TARGET_DISK"
    printf 'root_partition=%s\n' "$ROOT_PART"
    printf 'root_uuid=%s\n' "$ROOT_UUID"
    if [ "$BOOT_MODE" = legacy-bios ]; then
        printf 'boot_mode=legacy-bios\n'
        printf 'efi_partition=none\n'
        printf 'efi_uuid=none\n'
        printf 'efi_loader=none\n'
    else
        printf 'boot_mode=uefi\n'
        printf 'efi_partition=%s\n' "$ESP_PART"
        printf 'efi_uuid=%s\n' "$ESP_UUID"
        printf 'efi_loader=EFI/BOOT/%s\n' "$EFI_LOADER"
    fi
    printf 'recovery_target=aura-recovery.target\n'
    printf 'kernel_package=aura-kernel\n'
    kernel_version="$(cat "$ROOT_MNT/usr/share/aura-kernel/current-version")"
    printf 'kernel_package_version=%s\n' "$kernel_version"
    if grep -q '^AURA_INITRAMFS_MODE=embedded$' "$ROOT_MNT/usr/share/aura-kernel/$kernel_version.conf"; then
        printf 'initramfs_mode=embedded-in-kernel\n'
    else
        printf 'initramfs_mode=external\n'
    fi
} > "$ROOT_MNT/var/lib/aura/install-manifest"
chmod 0600 "$ROOT_MNT/var/lib/aura/install-manifest"

sync
if [ "$ESP_MOUNTED" -eq 1 ]; then
    umount "$ESP_MNT"
    ESP_MOUNTED=0
fi
umount "$ROOT_MNT"
ROOT_MOUNTED=0
sync

echo
echo "AURA_INSTALL_COMPLETE"
if aura_ui_is_dialog; then
    aura_ui_message "Installation complete" \
        "Aura OS was installed successfully on $TARGET_DISK.\n\n1. Power off the computer.\n2. Remove the USB drive or DVD.\n3. Turn the computer on and boot from the installed disk.\n\nThe first boot will guide you through creating your local administrator account."
else
    echo "[Aura OS] Installation completed successfully."
    echo "Power off, remove the installer media, then boot from the installed disk."
    printf 'Press Enter to power off: '
    IFS= read -r _
fi
sync
poweroff --force --force
echo "[Aura OS] ERROR: poweroff command returned unexpectedly."
exec /bin/sh
