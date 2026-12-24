# ADR 0024: x86-64-only Legacy BIOS support

- Status: Proposed; implementation and CI validation in progress
- Date: 2026-12-24
- Owners: Aura OS maintainers

## Context

Aura OS currently builds UEFI installation media for x86-64, AArch64, and
RISC-V RV64GC. UEFI is the primary boot path and remains required for the
existing Secure Boot design. Some older x86-64 PCs and virtual machines expose
only a legacy PC BIOS interface.

Adding a legacy BIOS path to every architecture would add firmware-specific
complexity without a useful compatibility target for AArch64 or RV64GC.

## Decision

- Add Legacy BIOS support only for x86-64.
- Keep the current UEFI media, installation layout, boot chain, and Secure Boot
  implementation unchanged.
- Build a separate `aura-os-x86_64-bios.iso` using GRUB `i386-pc` and a BIOS
  El Torito boot entry. Do not combine it with the UEFI ISO in this milestone.
- In a Legacy BIOS boot, install to GPT with a 2 MiB BIOS Boot Partition
  (GRUB BIOS Boot GUID) and an ext4 root partition. Install GRUB `i386-pc`
  to the target disk's boot area. Do not create an EFI System Partition.
- Keep AArch64 and RV64GC on their existing UEFI/device-tree boot paths.
- Secure Boot remains UEFI-only. A Legacy BIOS boot must not include or claim
  the UEFI Secure Boot chain.

## Validation and support boundary

- Build and inspect the x86-64 BIOS El Torito ISO.
- Boot it under QEMU/SeaBIOS and verify the signed installer media reaches
  the installer-ready prompt.
- Preserve the existing three-architecture UEFI tests.
- Do not claim installed-disk BIOS boot support until a separate install,
  ISO-removal, and reboot test passes.
- Physical hardware compatibility remains unclaimed until tested on a
  named reference PC.

## Consequences

The x86-64 Debian base image includes GRUB's `i386-pc` modules in addition
to its existing EFI GRUB modules. BIOS and UEFI media have separate build
and validation paths. The installer detects firmware mode and selects the
matching disk layout and GRUB target. This adds some x86-64-specific branches,
but avoids affecting the other architectures or the UEFI Secure Boot chain.
