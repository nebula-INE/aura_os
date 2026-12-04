# Physical reference-device validation

## Current status

The Recovery Center and its backup, verification, restore, and diagnostics flows
have passed the three-architecture QEMU installer workflow. This is emulator
evidence only. No physical x86-64, AArch64, or RV64GC reference device has
been validated yet.

The Offline Rescue Recovery Center now includes **Collect a read-only hardware
report**. It records CPU/firmware identity, PCI and USB vendor/product IDs,
storage model/transport/size, network interface names and drivers, input
device names, display connector state, and available ALSA cards. It excludes
disk UUIDs, device serial numbers, MAC/IP addresses, Wi-Fi credentials,
environment variables, user files, and kernel logs. The text report and
SHA-256 sidecar are written only to verified `/run` tmpfs and disappear at
shutdown. Review both files before copying or sharing them.

## Safety gates

- Use an official release ISO whose detached signature and checksum have been
  verified with a public key obtained independently of the ISO. Ordinary PR
  and branch CI artifacts use ephemeral signing keys and are test artifacts,
  not trusted release media.
- Writing an ISO to a USB device destroys the selected USB device's existing
  partition table and contents. Verify the whole-device path, model, and size
  immediately before running the write command.
- Choosing **I / Install** is destructive: the installer repartitions and
  overwrites the selected whole disk. For physical testing, use a dedicated
  disposable test machine or a disk containing no data you need. Disconnect
  other non-test disks where practical.
- Backup destination media must be a separate physical device from the Aura
  root and EFI disks. The wizard refuses shared ancestry, mounted, read-only,
  or Aura-labelled destinations; it does not format a destination.
- Restore overwrites the selected Aura installation. Only test it against a
  disposable installation whose original root UUID and architecture match
  the backup. Keep the backup disk physically separate.
- Keep Secure Boot disabled for the current physical test campaign. The
  installed owner-key Secure Boot chain is not yet validated on physical
  reference hardware; do not infer Secure Boot support from ordinary UEFI
  boot success.

## Stage A — prepare and boot the rescue USB (non-destructive)

### 1. Verify the ISO

Use the release's separately distributed public key and sidecars. Do not use
an ephemeral CI key or accept a fingerprint that is available only beside
the downloaded ISO.

```sh
openssl pkeyutl -verify -pubin -inkey aura-release-public-key.pem \
  -rawin -in aura-os-x86_64-uefi.iso.sha256 \
  -sigfile aura-os-x86_64-uefi.iso.sha256.sig
sha256sum --check aura-os-x86_64-uefi.iso.sha256
```

Replace the example ISO and key filenames with the exact files for the target
architecture. The signature command must report `Signature Verified
Successfully` and the checksum must report `OK` before writing the USB.

### 2. Identify and write the USB

On Linux, first inspect disks and identify the **whole removable USB disk**
(not a partition). Prefer a stable `/dev/disk/by-id/usb-*` path:

```sh
lsblk -o NAME,PATH,MODEL,SIZE,TRAN,RM,MOUNTPOINTS
```

After manually setting `USB_DISK` to the verified whole-device path, recheck
the value and then write the ISO:

```sh
USB_DISK=/dev/disk/by-id/usb-REPLACE_WITH_THE_CONFIRMED_DEVICE
test -b "$USB_DISK"
lsblk -o PATH,MODEL,SIZE,TRAN,RM,MOUNTPOINTS "$USB_DISK"
# Manually unmount every mounted partition listed under this USB device.
# Example only; replace the partition path with the one shown by lsblk.
sudo umount /dev/sdX1
sudo dd if=aura-os-x86_64-uefi.iso of="$USB_DISK" bs=4M status=progress conv=fsync
sync
```

On macOS, use `diskutil list` to identify the whole USB disk (for example,
`/dev/diskN`), unmount all of its mounted partitions with `diskutil unmountDisk`,
and write to the raw whole-disk device:

```sh
diskutil list
diskutil unmountDisk /dev/diskN
sudo dd if=aura-os-x86_64-uefi.iso of=/dev/rdiskN bs=4m
sync
diskutil eject /dev/diskN
```

Do not paste these placeholders unchanged. Selecting the computer's internal
disk instead of the USB device will destroy its data.

### 3. Boot into Offline Rescue

1. Connect the USB to the target machine and open its one-time UEFI boot menu.
2. Select the USB's UEFI entry. For this development validation campaign,
   leave firmware Secure Boot disabled.
3. At the Aura boot-mode prompt, choose **R / Rescue**. Do not choose
   **I / Install** during Stage A.
4. In Recovery Center, choose **1 — Inspect installed system and storage**.
   Confirm the detected Aura root is mounted read-only with `noload` or its
   ext4 `norecovery` alias, and the EFI filesystem is read-only.
5. Choose **7 — Collect a read-only hardware report**. Record the printed
   report path and checksum path. Both are under `/run/aura-hardware-*`.
6. Choose **5 — Create an offline diagnostic report** only when needed; it
   can include additional system identifiers. Review its privacy notice.
7. Test the built-in keyboard, USB ports, storage visibility, display output,
   Ethernet/Wi-Fi detection, and audio output without starting installation.
8. Use **8 — Power off** when finished.

The hardware report is intentionally temporary. Copy it to separately
identified removable media only after checking the destination's device path
and physical-disk ancestry; otherwise capture the relevant lines through a
serial console or photograph the screen. Never copy it onto the installed Aura
root or EFI filesystem.

## Stage B — backup and restore on a disposable test installation

This stage intentionally exercises destructive workflows. Do not run it on a
computer or installation containing data you need.

### 1. Prepare the test system

1. Use a dedicated test machine or a clearly identified disposable target disk.
   Disconnect other internal data disks if practical.
2. Boot the verified USB and choose **I / Install** only after confirming the
   selected whole disk is the disposable test disk. The installer erases it.
3. Complete installation and boot the new Aura system once.
4. Create a marker that will be captured in the backup:

```sh
sudo install -d -m 0755 /var/lib/aura
printf 'before-backup\n' | sudo tee /var/lib/aura/physical-recovery-test-marker
sudo sync
```

5. Shut down Aura OS. Prepare a second, physically separate USB disk with an
   existing ext4 filesystem and no data you need. Formatting that second test
   USB is also destructive; verify its path independently before formatting.

### 2. Create and verify a backup

1. Boot from the rescue USB and choose **R / Rescue**.
2. In Recovery Center choose **2 — Create a system backup**.
3. Select the installed root and the ext4 filesystem on the separate backup
   USB. Confirm the displayed source and destination model/path carefully.
4. Complete both typed confirmations. The source must remain read-only; the
   backup tool must not format the destination.
5. Return to Recovery Center and choose **3 — Verify an existing backup**.
   Select the same target installation and backup set. Verification must
   finish successfully without writing to either disk.

### 3. Prove the restore path

1. Boot the disposable Aura installation normally and change the marker:

```sh
printf 'after-backup-change\n' | sudo tee /var/lib/aura/physical-recovery-test-marker
sudo sync
```

2. Shut down and boot the rescue USB again.
3. In Recovery Center choose **4 — Restore a system backup**. Select the
   original test installation and the same backup set.
4. Check the displayed device path, original root UUID, and architecture.
   Complete both typed confirmations only after confirming that this is the
   disposable test installation. Restore overwrites it.
5. Boot the installed system and verify that the marker contains
   `before-backup`. Confirm that the restored system reaches its login prompt
   and can shut down cleanly.
6. Record any warnings, failed steps, device resets, or unexpected writes.

Do not mark backup/restore as physically validated if any step was skipped,
the backup device shared ancestry with the source, or the restored system did
not boot and pass the marker check.

## Test record template

Copy this section into a dated test report for each physical device:

- Device vendor/model and hardware revision:
- CPU/SoC and RAM:
- Architecture and Aura ISO version/checksum:
- Firmware vendor/version; UEFI settings; Secure Boot state:
- Storage controller and target disk model:
- USB controller and keyboard/mouse model:
- Display/GPU and connector tested:
- Ethernet/Wi-Fi chipset and connection result:
- Audio device and playback result:
- Kernel release and hardware-report SHA-256:
- Rescue USB boot: PASS / FAIL / NOT RUN
- Read-only root and EFI mount checks: PASS / FAIL / NOT RUN
- Hardware inventory report generation: PASS / FAIL / NOT RUN
- Backup to separate physical device: PASS / FAIL / NOT RUN
- Backup verification: PASS / FAIL / NOT RUN
- Restore and marker recovery: PASS / FAIL / NOT RUN
- Normal boot, input, display, networking, audio, shutdown:
- Known limitations and attached evidence:
- Test date and operator:

Physical support status in `hardware/compatibility-matrix.json` must remain
`not_tested` until a named device and hardware revision complete the relevant
boot and usable-device tests with a dated report. QEMU success and a generated
inventory report are not physical support evidence.

## Related references

- [Hardware compatibility matrix](hardware-compatibility.md)
- [Aura Recovery Center](recovery-center.md)
- [Installation media and safety](installation-media.md)