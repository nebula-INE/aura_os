# Aura OS Recovery Center

## Overview

The installer ISO's Offline Rescue mode opens the Aura Recovery Center after
it has inventoried block devices and mounted any detected Aura filesystems.
The Recovery Center is the common text-based entry point for safe inspection,
backup, backup verification, restore, and diagnostics.

The Recovery Center is part of the installer initramfs environment. It is
available before the installed system has booted and does not depend on the
installed system's userspace.

## Menu

1. **Inspect installed system and storage** — displays the detected Aura root
   filesystems, their mount source/type/options, available installation
   metadata, block devices, and current mounts.
2. **Create a system backup** — starts the existing external backup wizard.
   It only writes to a separate, existing, unmounted ext4 filesystem after
   validating device ancestry and requiring two typed confirmations.
3. **Verify an existing backup** — invokes the restore tool in
   `--verify-only` mode. It checks the manifest, architecture and source UUID,
   archive integrity, and SHA-256 values without writing to the target or
   backup media.
4. **Restore a system backup** — invokes the existing UUID-bound restore
   wizard. Restore is destructive, is restricted to the original installation,
   and requires device-specific and final typed confirmation.
5. **Create an offline diagnostic report** — inspects one selected, already
   mounted Aura root filesystem. The source must remain ext4, read-only, and
   protected from journal replay. The report and checksum are written only to
   the installer's verified `/run` tmpfs and disappear at shutdown.
6. **Open advanced rescue shell** — provides a shell for administrators who
   need the underlying read-only inspection commands.
7. **Collect a read-only hardware report** — records non-secret hardware inventory to a private directory under verified `/run` tmpfs. The report excludes disk UUIDs, device serial numbers, network addresses, credentials, and kernel logs; it disappears at shutdown. Review it before sharing.
8. **Power off** — requires the exact phrase `POWER OFF` before shutdown.

After each completed or cancelled tool, the menu returns to the Recovery
Center. A failed tool reports its exit status and does not cause the menu to
continue with another action automatically.

## Safety boundaries

- Detected Aura root filesystems are mounted with ext4 `ro,noload`; the rescue
  flow verifies that the mount is read-only and that journal replay suppression
  is visible as `noload` or its `norecovery` alias.
- EFI system partitions are mounted read-only.
- The hardware inventory action only reads `/proc` and `/sys` plus read-only `lsblk`/`findmnt` metadata; it writes a text report and SHA-256 sidecar only to verified `/run` tmpfs.
- The Recovery Center itself does not format disks, repair filesystems, rewrite
  bootloaders, reset credentials, install packages, or change installed-system
  configuration.
- Backup destination selection rejects the Aura root/EFI volumes, mounted
  filesystems, read-only devices, and devices that share physical ancestry with
  the source installation.
- Restore retains the existing UUID, architecture, archive-integrity, device
  ancestry, staging, and two-confirmation checks. A backup from another
  installation is not treated as a supported migration path.
- Diagnostic reports may contain hostnames, device identifiers, filesystem
  UUIDs, package names, boot configuration, and—only when explicitly enabled—
  journal entries. Review the privacy notice before copying or sharing a
  report.

## QEMU validation

The installer QEMU workflow exercises the Recovery Center on x86-64, AArch64,
and RV64GC. It enters the menu from Offline Rescue, creates a diagnostic
report, creates a backup on a separate ext4 virtual disk, verifies a backup,
cancels a restore when the final confirmation is deliberately incorrect, and
performs a restore after simulated root and EFI payload damage. For the
hardware report, the QEMU harness waits for a short, path-free completion
marker and discovers the report from inside the guest under `/run` (rather
than parsing a potentially wrapped path from the serial console). It verifies
that the report remains on tmpfs, directory/file permissions are private, the
SHA-256 sidecar verifies, and common UUID, MAC, IPv4, and user mount-path
patterns are absent. The workflow checks that source and backup images are not modified by
read-only inspection or verification.

QEMU coverage is emulator evidence. Physical USB storage, device firmware,
real-world removable-media behavior, and the safety of every possible
hardware topology still require reference-device validation.

## Current limitations

The Recovery Center currently provides safe inspection, backup, verification,
restore, and diagnostics. Automated filesystem repair, bootloader recreation,
encryption recovery, credential recovery, and graphical recovery are not
implemented by this menu. Do not infer support for those operations from the
presence of the Recovery Center.

## Physical-device validation

Recovery Center's QEMU integration tests do not validate real firmware, USB controllers, removable-media behavior, or physical peripherals. Follow the staged [physical reference-device validation procedure](physical-device-validation.md) before making any hardware-support claim. The first stage boots into Rescue only and does not install or restore a system.
