# Aura OS installation media and boot validation

Aura OS builds separate UEFI ISO images for x86-64, AArch64, and RV64GC. A separate x86-64-only Legacy BIOS installer ISO is also being added. The repository contains these boot paths:

- **Boot-validation prototype** — the original small initramfs menu used by the already-passed UEFI boot matrix.
- **Installable-media implementation** — a Debian 13 installer initramfs, target-native Debian rootfs archive, installed-system kernel/initramfs payload, GPT/ESP/root deployment, and a QEMU install-then-boot test. The implementation is under review and is not a released installer until the new Actions matrix passes.

## Architecture and payloads

| Architecture | ISO filename | UEFI fallback loader | QEMU firmware |
|---|---|---|---|
| x86-64 | aura-os-x86_64-uefi.iso | EFI/BOOT/BOOTX64.EFI | OVMF |
| AArch64 | aura-os-aarch64-uefi.iso | EFI/BOOT/BOOTAA64.EFI | AAVMF |
| RV64GC | aura-os-riscv64-uefi.iso | EFI/BOOT/BOOTRISCV64.EFI | EDK2 RISC-V via QEMU virt firmware |

The installable ISO keeps the installation environment separate from the installed OS payload:

- The EFI El Torito FAT32 image contains the architecture's Linux EFI-stub installer kernel.
- The kernel embeds a target-native Debian 13 initramfs which runs the installer from RAM.
- The ISO9660 data area contains a target-native Debian 13 rootfs archive, the kernel intended for the installed system, and the persistent-root initramfs payload.
- A signed Ed25519 manifest covers the rootfs archive, installed kernel, persistent-root initramfs, and EFI boot image. The installer validates this signature and all payload hashes before showing either Install or Offline Rescue.
- The completed ISO also has a detached Ed25519 signature over its SHA-256 checksum file. Users must verify this detached signature with a public key obtained through a separately trusted channel before booting.
- x86-64 and AArch64 load the persistent-root initramfs separately through GRUB. RV64GC embeds the small persistent-root /init into its installed kernel because the tested RISC-V UEFI path did not deliver the external initrd to Linux.
- The installed system boots through its own ESP and GRUB fallback loader; it does not need the installation ISO after installation.
- On x86-64 and AArch64 Secure Boot preview media, the signed manifest covers a firmware-signed GRUB EFI executable plus a separate GPG-signed menu and its detached signature. The GRUB core embeds the OpenPGP public key and a minimal bootstrap that enforces signatures before loading the menu with `configfile`. The signed kernel image package also carries the verification key and GPG-signed installed kernel/initramfs files. RISC-V keeps its existing GRUB path and is not part of this installed-chain preview.

## Guided installation interface

After choosing Install, the user can select the graphical installer (recommended), the full-screen keyboard-driven console interface, or plain-text mode. On systems with a DRM/KMS graphics device and at least 768 MiB of available memory, the installer starts a single-application Wayland session with Cage and presents GTK dialogs through Zenity. The graphical flow includes the welcome screen, disk picker (device path, capacity, model, and transport), target/layout review, both typed safety confirmations, step notifications, errors, and completion instructions. The GUI packages are assembled as a separate installer-only overlay in the in-memory initramfs; they are not added to the installed Aura OS root filesystem. If the display device, seat service, or memory requirement is unavailable, the installer falls back to the console wizard and then plain text. Serial QEMU tests continue to exercise the text path.

The recommended path uses the standard whole-disk layout below. The installer does not yet offer custom partition sizing or partition preservation; those must not be implied by the guided UI.

## Disk layout and safety

The initial installation layout is intentionally small and explicit:

1. GPT partition table.
2. 512 MiB FAT32 EFI System Partition, filesystem label `AURA_EFI`.
3. One ext4 root partition using the remaining disk space, filesystem label `AURA_ROOTFS`. The filesystem reserves 1% of ext4 blocks for privileged recovery and uses `errors=remount-ro` in `/etc/fstab` so detected ext4 errors remount root read-only.

The installer lists eligible whole disks and does not choose a target automatically. It excludes the installer medium and its block-device ancestry, disks with mounted descendants, read-only disks, disks with active swap on a descendant partition, disks or partitions held by device-mapper/LVM/RAID/multipath consumers, and disks smaller than 4 GiB. The device identity, mount state, swap state, holder state, read-only flag, and minimum size are checked again after the two confirmations immediately before the first write. In guided mode, the user chooses a disk from a full-screen picker and types the exact `ERASE /dev/...` phrase and then `INSTALL AURA`; the text mode retains the equivalent numbered selection.

**All existing data on the confirmed target disk is destroyed.** The installer does not provide a partition-preservation mode, encryption, LVM, separate home/data/swap partitions, or rollback. Do not test on a disk containing data you need.

## Installable-media build and QEMU test

The `Aura installable UEFI media` workflow builds each target independently. Its steps include:

1. Build and validate the upstream Linux kernel and persistent-root initramfs.
2. Bootstrap and validate the Debian 13 (trixie) base rootfs, including architecture-matched GRUB EFI modules, the `grub2-common` package providing `grub-install`, and FAT formatting tools.
3. Create the separate in-memory installer rootfs/initramfs, build an architecture-matched Cage/Zenity GUI package overlay for that installer only, and build the installer EFI-stub kernel.
4. Build a separate installed-system EFI-stub kernel. GRUB supplies the root UUID and boot arguments; x86-64/AArch64 load the persistent initramfs with GRUB, while RV64GC carries the small persistent-root /init embedded in the kernel to avoid the external-initrd handoff failure observed in the RISC-V QEMU profile.
5. For x86-64 and AArch64, build an owner-signed GRUB EFI image with its OpenPGP key embedded and mandatory file-signature verification. Keep the embedded configuration limited to signature enforcement, root discovery, and loading the signed external menu. Sign that menu, the installed versioned kernel, and external initramfs; install the menu/signature pair under `/boot/grub` and install the prebuilt GRUB EFI image without overwriting it with grub-install.
6. Build the installable ISO, sign its payload manifest and detached ISO checksum, and record the signing mode, public key, El Torito report, and provenance.
7. Attach the ISO and a disposable second disk to QEMU, perform the interactive install, shut down, remove the ISO, and boot from the installed disk.
8. Verify root UUID discovery against `/etc/fstab` and the installation manifest, ESP UUID and installed fallback loader, systemd, first administrator creation, serial login, sudo, DHCP/default route/DNS, signed current/fallback aliases, and clean shutdown. Rootfs, installed-kernel, persistent-initramfs, and signed GRUB payloads are verified before target-disk selection.

Per-architecture artifacts retain the ISO, checksums, rootfs, installer initramfs, kernel provenance, and QEMU logs. Passing the existing prototype ISO workflow does not imply that the new installer workflow has passed.

## Existing boot-only prototype

The original `Aura multi-architecture UEFI ISO boot` workflow passed all three QEMU UEFI boot jobs on 2026-11-21 in [Actions run #33](https://github.com/nebula-INE/aura_os/actions/runs/44902232448). Those artifacts remain boot-validation prototypes; the old images contain no installer and do not write disks.

## Local prerequisites

The CI workflow uses Ubuntu 24.04 and installs these categories of tools: build-essential, Linux kernel dependencies, mmdebstrap, qemu-user-static/binfmt support, dosfstools, mtools, xorriso, per-architecture cross compilers, QEMU, and architecture-matched UEFI firmware.

A local installable build is resource-intensive and must use the same target-native rootfs and kernel sequence as the workflow. The exact commands are maintained in `.github/workflows/installer-iso.yml`; prefer running that workflow rather than assembling payloads manually.

## Signed-media verification

For a downloaded installable ISO, obtain the Aura release public key from a
separately trusted location and compare the printed DER/SPKI fingerprint with
the value distributed through the published release channel. Do not trust a
key merely because it is included beside the ISO or inside the ISO itself.

```sh
openssl pkey -pubin -in aura-os-x86_64-uefi.iso.pub -outform DER | sha256sum
```
Compare the printed value with the ISO's `aura-os-x86_64-uefi.iso.pub.fingerprint`
sidecar and an independently published value before trusting the signature.


```sh
openssl pkeyutl -verify -pubin -inkey aura-os-x86_64-uefi.iso.pub \
  -rawin -in aura-os-x86_64-uefi.iso.sha256 \
  -sigfile aura-os-x86_64-uefi.iso.sha256.sig
sha256sum --check aura-os-x86_64-uefi.iso.sha256
```

PR and ordinary branch CI use an ephemeral key to exercise signing and
verification; those artifacts are test-only and are not trusted release
media. A version-tagged release build requires the persistent
`AURA_RELEASE_PRIVATE_KEY_PEM` GitHub Secret and matching
`AURA_RELEASE_PUBLIC_KEY_PEM` repository variable. It fails closed when
either is missing or the key pair does not match.

The installer verifies the payload manifest after the EFI-stub installer
kernel has started. This does not authenticate the EFI-stub kernel before
execution; external verification of the detached ISO signature is therefore
required before boot. For x86-64 and AArch64, the installable preview now
contains an Authenticode-signed installed GRUB image with an embedded
OpenPGP verification key, and signed kernel/initramfs payloads (ADR 0023).
However, Secure Boot enabled with an enrolled owner key has not yet been
validated on QEMU or physical reference hardware. Keep Secure Boot disabled
after installation until that runtime milestone passes. RISC-V remains
outside the installed-GRUB signature-enforcement scope.

## Support boundary

The installer workflow validates three UEFI QEMU firmware profiles, but does not
claim compatibility with every PC, ARM board, or RISC-V board. A separate
**x86-64 Legacy BIOS** ISO is built as
`aura-os-x86_64-bios.iso`; it uses a GRUB `i386-pc` El Torito boot image and
is tested under QEMU/SeaBIOS through the installer-ready prompt.

When the installer is started in Legacy BIOS mode, it creates a GPT disk with
a 2 MiB BIOS Boot Partition and an ext4 root partition. It installs GRUB
`i386-pc` to the target disk. It does not create or mount an EFI System
Partition. The existing UEFI path retains its GPT + 512 MiB FAT32 ESP + ext4
layout.

Legacy BIOS support is limited to x86-64. AArch64 and RV64GC remain on their
existing firmware paths. Secure Boot remains UEFI-only and is never enabled
or claimed for Legacy BIOS. The BIOS ISO currently has a SeaBIOS boot smoke
test; install-to-disk followed by an installed-disk BIOS boot, and physical
hardware validation, remain separate validation gates. Wi-Fi, graphics/
desktop support, encryption, published signed APT kernel updates, and
automatic recovery from a hard kernel hang also retain their existing
limitations.


## Installed-system Recovery Mode

The installed GRUB configuration provides a separate **Aura OS (Recovery
Mode)** entry using `systemd.unit=aura-recovery.target`. It starts a minimal
systemd target, local user sessions, and an authenticated console getty; the
normal multi-user target and wired networking services are not started. The
existing root UUID and architecture-specific initramfs handoff are preserved.

This is not an offline recovery image. The installed root filesystem is
mounted normally, and the target does not attempt filesystem or bootloader
repair. A separate offline rescue environment remains a follow-up milestone.
See [Recovery Mode](recovery-mode.md) and ADR 0012.


## Versioned kernel packages and boot fallback

The installable ISO includes two architecture-matched Debian packages in its
Ed25519-signed payload manifest: the versioned kernel image package and the
aura-kernel lifecycle package. The installer verifies the complete signed
manifest before disk enumeration and installs both packages into the target
root with dpkg. The packages create versioned files under /boot. On non-Secure-Boot installations,
the existing GRUB menu and one-boot grubenv selection continue to provide the
candidate/known-good flow. On x86-64/AArch64 Secure Boot preview installations,
the signed GRUB core loads a separately signed menu from
`/boot/grub/aura-grub.cfg` and verifies the menu, current/fallback kernel,
and external initramfs signatures. Kernel package activation uses the public
key included in the signed kernel image package to verify each pair before
changing stable aliases. The exact kernel release is taken from the
built kernel's make kernelrelease output.

On first boot, the confirmation service records the running release as the
initial known-good kernel. Secure-Boot preview updates do not write mutable
grubenv state: the user selects the signed fallback entry if the candidate
fails. Once the fallback reaches userspace, the confirmation service restores
it as the current alias and clears the pending state. A kernel that hard-hangs
still requires a reset and manual fallback selection; no watchdog is claimed.

This change does not yet publish a signed Aura APT repository. The kernel
packages are installed from the signed ISO, but apt upgrade cannot yet
download Aura kernel releases. Repository signing, publication, and a QEMU
failure-injection test for candidate fallback remain follow-up work. See
ADR 0016.

## Offline Rescue choice

The installable ISO presents a boot-mode prompt after validating its media.
Press **I** (or Enter) to continue to the destructive installer, or **R** to
enter the inspection-only offline rescue shell. Rescue mode is started from
the in-memory Debian 13 initramfs and does not call the installer.

In rescue mode, **AURA_ROOTFS** ext4 filesystems are mounted using
**ro,noload,nodev,nosuid,noexec**, and **AURA_EFI** filesystems are mounted
read-only. The target disk image is checked before and after the QEMU rescue
test to ensure the rescue boot did not modify it. No repair command runs
automatically. See [Offline Rescue Mode](recovery-mode.md#offline-rescue-mode).


### Offline diagnostics

From the rescue shell, run `sh /usr/lib/aura/installer/diagnose.sh` to create
an owner-only diagnostic archive for one selected, already-mounted root
filesystem. The collector verifies ext4, read-only, and `noload` mount
options, collects static OS/package/fstab/boot/systemd metadata, and does not
chroot or execute any target-system binaries. It does not modify mounts or
disks. Journal contents are excluded unless `--include-journal` is explicitly
given. The archive and SHA-256 sidecar are stored only in the installer's
`/run` tmpfs; they disappear at shutdown. Review the privacy notice before
copying the report to separate media. See [Aura OS diagnostics](diagnostics.md).

## Offline rescue backup

From the Offline Rescue shell, run
sh /usr/lib/aura/installer/backup.sh. Select the installed root volume
and a separate, unmounted ext4 backup filesystem. The wizard checks that the
destination does not share a physical disk with the source, never formats
the destination, requires two explicit confirmations, and keeps the source
mounted read-only. Completed root and optional EFI archives are accompanied
by SHA-256 checksums and a manifest under AuraOS-backups/. A separate restore
wizard is documented below; filesystem repair remains out of scope.


## Restoring from a backup

Offline Rescue can restore a verified AuraOS backup using
`/usr/lib/aura/installer/restore.sh`. The initial implementation accepts only
the original root UUID and matching CPU architecture recorded in the backup
manifest. It does not repartition, format filesystems, rewrite UUIDs, or repair
the bootloader. The backup filesystem remains read-only, must be ext4, and
must be on a separate physical device from both target filesystems. The
restore wizard requires two confirmations and stages the archives before
replacing the existing root/EFI contents. A restore is destructive; maintain
an independent backup and verify recovery procedures before relying on it.


Before a destructive restore, operators can run
`sh /usr/lib/aura/installer/restore.sh --verify-only` from Offline Rescue.
This verifies the selected backup against the selected target root UUID and
architecture, including archive SHA-256, gzip and tar integrity, without
mounting the target or backup read-write. A successful verification does not
guarantee the physical storage will remain healthy during restore.

## Draft GitHub releases

A version tag (`v*`) starts the three-architecture installer build. After every
architecture has passed install-to-disk and post-install QEMU validation, and
the signed kernel APT repository has been published successfully, the workflow
creates a **draft** GitHub Release. A failed architecture or failed APT
publication prevents that draft from being created.

The draft contains one ISO for each of x86-64, AArch64, and RV64GC, together
with its SHA-256 file, detached Ed25519 signature, public key, public-key
fingerprint, build provenance, and El Torito inspection report. Before
publishing, the workflow independently rechecks all three detached signatures,
checksums, and fingerprint sidecars.

The release is deliberately left as a draft for human review. The public
fingerprint must be obtained and checked through a trusted channel separate
from the release assets. Review the physical-device support gaps and the
architecture limitations before publication. In particular, the installed
owner-key Secure Boot path is QEMU-validated for x86-64 and AArch64; the
equivalent installed RISC-V Secure Boot path is not yet supported. Do not
describe QEMU validation as universal hardware compatibility.

To verify one downloaded image, replace the architecture name as appropriate:

```sh
openssl pkeyutl -verify -pubin \
  -inkey aura-os-x86_64-uefi.iso.pub \
  -rawin -in aura-os-x86_64-uefi.iso.sha256 \
  -sigfile aura-os-x86_64-uefi.iso.sha256.sig
sha256sum --check aura-os-x86_64-uefi.iso.sha256
```

Then calculate the public-key fingerprint and compare it with the independently
published value, not merely the fingerprint file distributed beside the ISO:

```sh
openssl pkey -pubin -in aura-os-x86_64-uefi.iso.pub -outform DER | sha256sum
```
