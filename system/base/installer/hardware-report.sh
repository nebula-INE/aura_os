#!/bin/sh
# Read-only hardware inventory for physical Aura OS validation.
# Output is deliberately restricted to the rescue/OS RAM filesystem.
set -eu

PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
export PATH
LC_ALL=C
export LC_ALL
umask 077

OUT_DIR=/run
PROC_ROOT=/proc
SYS_ROOT=/sys

fail() {
    printf '[Aura hardware report] ERROR: %s\n' "$*" >&2
    exit 1
}

for command_name in date findmnt lsblk sha256sum mkdir sed grep cat readlink tr uname; do
    command -v "$command_name" >/dev/null 2>&1 ||
        fail "required command is unavailable: $command_name"
done

# Never fall back to a persistent directory: reports may contain device IDs
# and firmware details, and the Recovery Center must not write to source disks.
RUN_FS="$(findmnt -n -o FSTYPE --mountpoint "$OUT_DIR" 2>/dev/null || true)"
[ "$RUN_FS" = "tmpfs" ] ||
    fail "$OUT_DIR is not a verified tmpfs mount; refusing to write a report."

STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
REPORT_DIR="$OUT_DIR/aura-hardware-$STAMP-$$"
mkdir -m 0700 "$REPORT_DIR" ||
    fail "could not create a unique private report directory under $OUT_DIR."
REPORT="$REPORT_DIR/hardware-report.txt"
CHECKSUM="$REPORT.sha256"

cleanup_incomplete() {
    if [ ! -s "$REPORT" ] || [ ! -s "$CHECKSUM" ]; then
        rm -f "$REPORT" "$CHECKSUM" 2>/dev/null || true
        rm -rf "$REPORT_DIR" 2>/dev/null || true
    fi
}
trap cleanup_incomplete 0
trap 'exit 1' HUP INT TERM

cat > "$REPORT" <<'HEADER'
Aura OS physical hardware inventory
===================================

Collection mode: read-only inventory; no block device is modified.
This report excludes disk serial numbers, filesystem UUIDs, MAC addresses,
IP addresses, Wi-Fi credentials, user files, environment variables, and logs.
Review all collected hardware and firmware details before sharing this file.
The report is stored in /run (tmpfs) and is lost at shutdown.

HEADER

section() {
    printf '\n## %s\n' "$1" >> "$REPORT"
}

capture_text() {
    label=$1
    source=$2
    limit=$3
    section "$label"
    if [ -r "$source" ]; then
        sed -n "1,${limit}p" "$source" >> "$REPORT" 2>&1 || true
    else
        printf '(not available)\n' >> "$REPORT"
    fi
}

capture_filtered() {
    label=$1
    source=$2
    expression=$3
    section "$label"
    if [ -r "$source" ]; then
        grep -Ei "$expression" "$source" | sed -n '1,120p' >> "$REPORT" 2>&1 || true
    else
        printf '(not available)\n' >> "$REPORT"
    fi
}

section "System"
{
    printf 'Architecture: '
    uname -m
    printf 'Kernel: '
    uname -sr
    printf 'Collection time (UTC): '
    date -u '+%Y-%m-%dT%H:%M:%SZ'
    if [ -d "$SYS_ROOT/firmware/efi" ]; then
        printf 'Boot firmware: UEFI\n'
    else
        printf 'Boot firmware: UEFI sysfs interface not detected\n'
    fi
} >> "$REPORT" 2>&1

capture_filtered "CPU summary" "$PROC_ROOT/cpuinfo" '^(processor|model name|hardware|model|cpu architecture|isa|hart|vendor_id)[[:space:]]*:'
capture_text "Memory summary" "$PROC_ROOT/meminfo" 12

section "DMI / system firmware (serial numbers excluded)"
for property in sys_vendor product_name product_version board_vendor board_name board_version bios_vendor bios_version bios_date; do
    property_file="$SYS_ROOT/class/dmi/id/$property"
    if [ -r "$property_file" ]; then
        printf '%s: ' "$property"
        sed -n '1p' "$property_file"
    fi
done >> "$REPORT" 2>&1

section "Device tree identity"
for property in model compatible; do
    property_file="$PROC_ROOT/device-tree/$property"
    if [ -r "$property_file" ]; then
        printf '%s: ' "$property"
        tr '\000' ' ' < "$property_file" 2>/dev/null || true
        printf '\n'
    else
        printf '%s: (not available)\n' "$property"
    fi
done >> "$REPORT" 2>&1

section "Block storage (no UUIDs or serial numbers)"
lsblk --noheadings --output KNAME,TYPE,SIZE,TRAN,VENDOR,MODEL,RO 2>&1 |
    sed -n '1,160p' >> "$REPORT" || true

section "Mounted filesystem types (mount paths and options excluded)"
findmnt --noheadings --output FSTYPE 2>&1 |
    sed -n '1,160p' >> "$REPORT" || true

section "USB devices (serial numbers excluded)"
usb_count=0
for device in "$SYS_ROOT"/bus/usb/devices/*; do
    [ -d "$device" ] || continue
    vendor_file="$device/idVendor"
    product_file="$device/idProduct"
    [ -r "$vendor_file" ] && [ -r "$product_file" ] || continue
    usb_count=$((usb_count + 1))
    printf '%s vendor=%s product=%s' "${device##*/}" "$(cat "$vendor_file")" "$(cat "$product_file")" >> "$REPORT"
    for property in manufacturer product; do
        if [ -r "$device/$property" ]; then
            value="$(cat "$device/$property" 2>/dev/null || true)"
            printf ' %s=%s' "$property" "$value" >> "$REPORT"
        fi
    done
    printf '\n' >> "$REPORT"
done
[ "$usb_count" -gt 0 ] || printf '(no USB device descriptors found)\n' >> "$REPORT"

section "PCI devices"
pci_count=0
for device in "$SYS_ROOT"/bus/pci/devices/*; do
    [ -d "$device" ] || continue
    [ -r "$device/vendor" ] && [ -r "$device/device" ] || continue
    pci_count=$((pci_count + 1))
    vendor="$(cat "$device/vendor")"
    product="$(cat "$device/device")"
    class="$(cat "$device/class" 2>/dev/null || true)"
    driver="unbound"
    if [ -L "$device/driver" ]; then
        driver_path="$(readlink "$device/driver" 2>/dev/null || true)"
        driver="${driver_path##*/}"
    fi
    printf '%s vendor=%s device=%s class=%s driver=%s\n' "${device##*/}" "$vendor" "$product" "$class" "$driver" >> "$REPORT"
done
[ "$pci_count" -gt 0 ] || printf '(no PCI devices found or platform uses another bus)\n' >> "$REPORT"

section "Network interfaces (addresses and credentials excluded)"
net_count=0
for device in "$SYS_ROOT"/class/net/*; do
    [ -d "$device" ] || continue
    net_count=$((net_count + 1))
    name="${device##*/}"
    state="$(cat "$device/operstate" 2>/dev/null || printf 'unknown')"
    driver="unknown"
    if [ -L "$device/device/driver" ]; then
        driver_path="$(readlink "$device/device/driver" 2>/dev/null || true)"
        driver="${driver_path##*/}"
    fi
    printf '%s state=%s driver=%s\n' "$name" "$state" "$driver" >> "$REPORT"
done
[ "$net_count" -gt 0 ] || printf '(no network interfaces found)\n' >> "$REPORT"

section "Input devices"
input_count=0
for device in "$SYS_ROOT"/class/input/input*; do
    [ -d "$device" ] || continue
    input_count=$((input_count + 1))
    name="$(cat "$device/name" 2>/dev/null || printf 'unnamed')"
    printf '%s %s\n' "${device##*/}" "$name" >> "$REPORT"
done
[ "$input_count" -gt 0 ] || printf '(no input devices found)\n' >> "$REPORT"

section "Display connectors"
display_count=0
for connector in "$SYS_ROOT"/class/drm/card*-*/status; do
    [ -r "$connector" ] || continue
    display_count=$((display_count + 1))
    printf '%s: %s\n' "${connector%/status}" "$(cat "$connector")" >> "$REPORT"
done
[ "$display_count" -gt 0 ] || printf '(no DRM connector status found)\n' >> "$REPORT"

capture_text "ALSA sound cards" "$PROC_ROOT/asound/cards" 80
capture_text "Kernel version details" "$PROC_ROOT/version" 4

(
    cd "$REPORT_DIR"
    sha256sum "hardware-report.txt" > "hardware-report.txt.sha256"
)

printf 'AURA_HARDWARE_REPORT_READY path=%s checksum=%s\n' "$REPORT" "$CHECKSUM"
