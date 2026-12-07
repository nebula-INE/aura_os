# Aura OS hardware compatibility matrix

## What this matrix means

Aura OS targets x86-64, AArch64, and RISC-V RV64GC, but architecture support is
not the same as device support. The machine-readable source of truth is
[`hardware/compatibility-matrix.json`](../hardware/compatibility-matrix.json).
It records QEMU profiles, tested capabilities, open validation, physical
reference devices, and component-level gaps. Run:

```sh
python3 scripts/validate-hardware-compatibility.py
python3 -m unittest discover -s tests -p 'test_hardware_compatibility.py' -v
```

The validator requires evidence for every QEMU-validated claim, rejects
capabilities that reference unknown profiles, and prevents a physical-support
claim without at least one named reference device. Updating a status requires
updating its evidence in the same change.

## Status definitions

| Status | Meaning |
|---|---|
| `qemu_validated` | The named QEMU profile passed the listed test. This does not imply physical hardware support. |
| `qemu_only` | The component has only been exercised as a virtual device. |
| `under_review` | Implementation or validation is in an open pull request; it is not yet a main-branch capability claim. |
| `not_tested` | There is no sufficient test evidence. |
| `physical_validated` / physical status `validated` | A named physical device and hardware revision completed the recorded validation plan. |

A successful build proves build support only. A QEMU boot proves the stated
emulator and firmware path only. Neither proves that a laptop, motherboard,
development board, GPU, Wi-Fi adapter, audio device, or suspend/resume path
works. Headless compositor startup is not equivalent to a usable graphical
session on a display.

## Current architecture profiles

### x86-64

- **Early boot:** QEMU `q35`, `qemu64`, TCG, 1 GiB RAM, two vCPUs,
  OVMF UEFI, GRUB removable-media path, serial console `ttyS0`.
- **Persistent root:** QEMU `q35`, `qemu64`, TCG, 2 GiB RAM, direct Linux
  kernel loader, virtio block and network devices. This specific integration
  test does not exercise UEFI.
- **UEFI ISO:** OVMF, QEMU `q35`, `qemu64`, 1 GiB RAM, two vCPUs, virtual
  CD-ROM boot.

### AArch64

- **Early boot:** QEMU `virt`, `cortex-a57`, TCG, 1 GiB RAM, two vCPUs,
  direct Linux Image loader, PL011 console `ttyAMA0`. This specific smoke
  test does not exercise UEFI.
- **UEFI ISO:** AAVMF, `virt,gic-version=3`, `cortex-a57`, 1 GiB RAM,
  two vCPUs, virtual SCSI CD-ROM.
- **Persistent root:** QEMU `virt`, `cortex-a57`, TCG, 2 GiB RAM,
  direct Linux loader, virtio block/network devices.

### RISC-V RV64GC

- **Early boot:** QEMU `virt`, `rv64`, TCG, 1 GiB RAM, two vCPUs,
  QEMU's default OpenSBI firmware, generated device tree, 16550 UART
  `ttyS0`.
- **UEFI ISO:** EDK2 RISC-V UEFI, QEMU `virt` with pflash and ACPI disabled,
  `rv64`, 2 GiB RAM, two vCPUs, virtual SCSI CD-ROM.
- **Persistent root:** QEMU `virt`, `rv64`, TCG, 2 GiB RAM,
  OpenSBI default firmware, direct Linux Image loader, virtio block/network.

## What is validated

The current main-branch QEMU coverage includes:

- Kernel and initramfs first-userspace smoke tests for all three targets.
- UEFI bootable ISO smoke tests for x86-64, AArch64, and RV64GC.
- Persistent ext4 root discovery by UUID and Debian userspace/systemd boot.
- First administrator creation, serial-console login, sudo, and repeat boot.
- QEMU virtual-network checks for DHCPv4, default route, IPv6 link-local,
  DNS resolution, and systemd-timesyncd service activation.

Network tests use QEMU user-mode networking and virtio NICs. They do not
validate physical Ethernet controllers, Wi-Fi chips, regulatory behavior,
radio firmware, or actual NTP offset/accuracy. The current tests also do not
validate graphics acceleration, a physical display, USB hotplug, audio
hardware, battery reporting, suspend, or resume.

## Open validation

Install-to-disk, installed-system boot, and Offline Rescue integration pass
the three-architecture QEMU installer workflow, including Recovery Center
diagnostics, backup, backup verification, cancelled restore, and restore.
These capabilities are recorded as `qemu_validated`. PR #41 adds a hardware
inventory report and corresponding QEMU exercise; its new report-generation
validation is still pending CI. All of this is emulator evidence and does not
imply physical USB boot or peripheral support.

No physical reference device is yet marked as validated for any of the three
architectures. Before making a device-support claim, choose an exact device
and revision, record firmware versions and configuration, and test storage,
input, graphics, network, audio, power, update, and recovery workflows.
RV64GC needs an explicit board and firmware baseline; QEMU `virt` is not a
substitute for choosing that board.

## Adding a physical reference device

A physical entry should include at least:

1. Vendor, product/model, board revision, CPU/SoC, and RAM configuration.
2. Firmware name/version, boot mode, firmware settings, and device-tree or ACPI
   identity where applicable.
3. Storage controller/device, graphics/display, USB/input, Ethernet/Wi-Fi,
   audio, and power-management results.
4. Aura image/release, kernel release/configuration, test date, test operator,
   and logs or reproducible test procedure.
5. Known limitations and which workflows were not tested.

Only move an architecture's physical status to `validated` after a named
reference device passes the documented tests. Keep unsupported peripherals
listed as not tested even when another device on the same CPU architecture
works.
