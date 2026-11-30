# ADR 0023: Enforce signatures for installed GRUB, kernels, and initramfs

- **Status:** Build, package, and installation path implemented for x86-64 and AArch64; firmware-on runtime validation remains open
- **Date:** 2026-11-30
- **Scope:** Installed UEFI GRUB, versioned kernel, and external initramfs verification

## Context

ADR 0021 established a dedicated RSA/X.509 Authenticode identity for EFI executables. ADR 0022 added Authenticode signatures for installed EFI-stub kernels and strict Linux module signature enforcement. An installed bootloader still has to authenticate the kernel and initramfs it loads; signing those files without a verifier in the bootloader does not protect the boot handoff.

## Decision

1. Use an owner-signed GRUB EFI image for x86-64 (x86_64-efi) and AArch64 (arm64-efi). Build the GRUB core image with a version-matched GRUB 2.14 toolchain, using Debian unstable packages pinned to 2.14-5: amd64 `grub2-common` and `grub-efi-amd64-bin`, plus the arm64 `grub-efi-arm64-bin` module package when building AArch64. The build runs in an ephemeral Debian container; the installed Debian 13 userspace is not upgraded and does not supply these core-image modules.
2. Embed the dedicated OpenPGP public key into the GRUB core image using `grub-mkimage --pubkey`. The embedded configuration is only a bootstrap: it sets `check_signatures=enforce`, locates the `AURA_ROOTFS` volume, and loads `/boot/grub/aura-grub.cfg` through the `configfile` module. The external menu is separately GPG-signed with the dedicated GRUB key and installed with its detached `.sig` sidecar. GRUB verifies that signature before parsing any menu entries; unsigned mutable `/boot/grub/grub.cfg` is not part of this path.
3. Set `check_signatures=enforce` in the embedded bootstrap and build the core image with `--disable-cli`. This disables the interactive command line, menu editing, and rescue mode; the separately signed menu exposes only the normal, Recovery Mode, and fallback entries. The target rootfs GRUB 2.12 and the Ubuntu 24.04 host GRUB do not provide this build option, so silently falling back to a weaker configuration is prohibited. The tool and target modules, including `configfile`, must use the same pinned GRUB version.
4. Sign every versioned installed kernel image and external initramfs with GPG detached signatures (.sig) using the dedicated GRUB OpenPGP identity. Verify those signatures with gpgv while building the Debian kernel image package. GRUB then verifies each file automatically when the embedded menu loads it.
5. Keep the OpenPGP GRUB identity separate from the UEFI Authenticode identity, the Ed25519 installer-manifest identity, and the OpenPGP APT repository identity. Tagged releases require:
   - Secret: AURA_GRUB_SIGNING_PRIVATE_KEY_ASC
   - Variables: AURA_GRUB_SIGNING_PUBLIC_KEY_ASC, AURA_GRUB_SIGNING_FINGERPRINT
   PR and branch CI use an isolated ephemeral RSA-3072 key.
6. Authenticode-sign the generated GRUB EFI image with the dedicated UEFI identity. Include the EFI image, external menu, and detached menu signature in the Ed25519-signed installer payload manifest. During installation, copy the prebuilt EFI executable into the fallback ESP path and the signed menu pair into `/boot/grub/aura-grub.cfg`; do not run grub-install over the signed EFI image. The GRUB public key is already included in the signed kernel image package under `/usr/share/aura-kernel/secureboot/`.
7. Maintain stable signed boot aliases:
   - /boot/vmlinuz-aura-current and its .sig
   - /boot/vmlinuz-aura-fallback and its .sig
   - matching aura-initramfs-current.cpio.gz and fallback initramfs aliases with .sig sidecars on x86-64/AArch64.
   The kernel package activation hook updates these aliases only from versioned files whose signatures exist.
8. The signed external menu offers normal and Recovery Mode entries for both current and fallback kernels. Package activation verifies the menu and current/fallback kernel/initramfs sidecars with the packaged public key before changing aliases. Because mutable grubenv state is not allowed in this signature-enforced path, a failed candidate is recovered by selecting the signed fallback entry. After the fallback boots successfully, the boot-confirmation service promotes it to the current alias and clears the pending state. The non-Secure-Boot path retains the existing GRUB one-shot update flow.
9. Keep RISC-V RV64GC outside this installed-GRUB enforcement claim until the selected firmware and GRUB path have a separately validated Secure Boot runtime. Its current install path remains unchanged by this ADR.

## Trust boundary and limitations

The UEFI firmware must trust the X.509 certificate that signed the installed GRUB EFI executable. The GRUB core image then trusts the embedded OpenPGP key and verifies the signed kernel and initramfs. Linux separately enforces its embedded module-signing certificate through CONFIG_MODULE_SIG_FORCE.

The build and install pipeline can validate signatures offline, and QEMU can exercise GRUB's file-signature enforcement with firmware Secure Boot disabled. That does not prove the firmware accepted the installed GRUB under Secure Boot. Firmware db enrollment, Secure Boot enabled QEMU runs, physical reference-device tests, key rotation, revocation, rescue behavior, and production release-key provisioning remain gates. Do not advertise installed-system Secure Boot as production-supported until those gates pass.

The secure GRUB path currently uses manual fallback selection rather than an automatic firmware watchdog. A kernel that hangs requires a reset and selection of the signed fallback entry. An OS booting a fallback kernel restores it as the current alias after the confirmation service runs.

## Verification reference

GNU GRUB documents that --pubkey embeds an initial trusted public key in core.img, enables check_signatures=enforce, and causes subsequent file loads to verify GPG-style detached signatures. See the [GNU GRUB security manual](https://www.gnu.org/software/grub/manual/grub.html#Using-digital-signatures).
