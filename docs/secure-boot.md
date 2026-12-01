# Aura OS Secure Boot (development preview)

## Current implementation

Aura has three separate signing identities with different responsibilities:

- A dedicated RSA/X.509 certificate signs EFI applications using UEFI Authenticode.
- A dedicated OpenPGP key is embedded in the installed x86-64/AArch64 GRUB core image and signs installed kernels and external initramfs files.
- The Ed25519 installer key signs the installer payload manifest and detached ISO checksum. The APT repository keeps its own OpenPGP identity.

The install-media EFI-stub image and the installed EFI-stub kernel are Authenticode-signed. The installed kernel also carries the module-signing certificate, enables strict module-signature enforcement, and ships with a report of its signed modules. Unsigned third-party or locally built modules will not load unless signed by a trusted module-signing identity.

For x86-64 and AArch64, the installer media now carries an Authenticode-signed GRUB EFI image. The GRUB core image embeds the dedicated OpenPGP public key and is built with mandatory detached-signature verification. Its embedded configuration is a minimal bootstrap that enables signature enforcement and loads a separately GPG-signed menu from `/boot/grub/aura-grub.cfg`. The installer payload manifest authenticates the EFI image, menu, and detached menu signature. Versioned installed kernel and external initramfs files have GPG .sig sidecars. Kernel package activation verifies these signatures and copies the signed current and fallback file pairs into stable boot aliases. The signed menu offers normal and Recovery Mode entries for both. The standalone GRUB EFI core is built with Debian unstable GRUB 2.14-5 packages in an ephemeral container, with tool and architecture-specific modules (including `configfile`) pinned to the same version. This is required because the Debian 13 rootfs and Ubuntu 24.04 CI host GRUB packages do not provide `grub-mkimage --disable-cli`; the flag also disables rescue mode, not just interactive menu editing. The installed Debian 13 userspace remains unchanged.

This is a substantially extended trust chain, but it is still a **development preview, not production Secure Boot support**. CI validates the signing artifacts and can test GRUB's file verification while firmware Secure Boot is disabled. It has not yet proved firmware acceptance with an owner certificate enrolled and Secure Boot enabled on QEMU and physical reference systems. Until that runtime gate passes, disable Secure Boot before the first installed-system boot.

RISC-V RV64GC remains outside the installed-GRUB signature-enforcement scope. Its current firmware/GRUB path is not claimed to support installed-system Secure Boot.

## Signing identities and release configuration

The UEFI signing identity is separate from the installer-manifest, APT repository, and GRUB file-signing identities.

Tagged releases require:

- Secret: AURA_UEFI_SECURE_BOOT_PRIVATE_KEY_PEM
- Variables: AURA_UEFI_SECURE_BOOT_CERT_PEM, AURA_UEFI_SECURE_BOOT_CERT_SHA256
- Secret: AURA_GRUB_SIGNING_PRIVATE_KEY_ASC
- Variables: AURA_GRUB_SIGNING_PUBLIC_KEY_ASC, AURA_GRUB_SIGNING_FINGERPRINT

The GRUB OpenPGP signing key must be an RSA-3072 key dedicated to Aura's boot files. Its fingerprint must be published through an independently trusted release channel. PR and branch CI use throwaway signing identities and their artifacts must never be represented as trusted release media.

The following identities remain separate:

- Ed25519 installer manifest key (AURA_RELEASE_PRIVATE_KEY_PEM / AURA_RELEASE_PUBLIC_KEY_PEM)
- OpenPGP APT repository key
- UEFI Authenticode certificate
- GRUB OpenPGP detached-file signing key

Do not reuse one private key for multiple roles.

## Installed boot-chain behavior

For x86-64 and AArch64, the chain is designed as follows:

1. UEFI verifies the Authenticode signature on the installed GRUB EFI application against the firmware's authorized database.
2. The signed GRUB core image contains the trusted OpenPGP key and a bootstrap that enables mandatory signature checking, locates the root filesystem, and loads the detached-signature-authenticated `/boot/grub/aura-grub.cfg`. Mutable unsigned grub.cfg is not used by this boot path.
3. GRUB verifies the detached GPG signature of its external menu, the selected versioned kernel, and, on x86-64/AArch64, its external initramfs before parsing or loading them.
4. Linux enforces kernel-module signatures using the X.509 key embedded in the kernel.

The kernel update hook verifies the signed menu and maintains current and fallback signed aliases. In this enforced path, mutable grubenv one-shot selection is intentionally not used. If the candidate kernel does not boot, select the signed fallback entry from the GRUB menu after restarting the machine. When the fallback reaches userspace, the confirmation service makes it the current alias and clears the pending update state. A kernel that hard-hangs still requires a reset and manual fallback selection.

For RISC-V, the installer continues to use its existing GRUB installation path and does not create the secure-boot marker. Do not enroll the preview certificate expecting a verified installed RISC-V boot chain.

## Firmware enrollment

Only use a test machine or virtual machine whose firmware exposes a supported owner-managed Secure Boot key database workflow.

1. Obtain the DER certificate (aura-uefi-db.cer) and its SHA-256 fingerprint from the trusted release artifacts/channel.
2. Calculate the certificate fingerprint locally and compare it with the independently published value before using it.
3. In firmware Setup, use the vendor's custom Secure Boot key-management interface to add the certificate to the authorized image-signature database (db). Do not replace the Platform Key (PK) or Key Exchange Keys (KEK) and do not clear existing keys as a shortcut.
4. Do not leave Secure Boot enabled after installation until Aura's enrolled-key runtime validation milestone has passed for the exact architecture and firmware profile being used.

If the firmware cannot safely append an owner certificate to db, do not force enrollment or switch the machine into an unsupported key state. A certificate present in the installed filesystem is not equivalent to firmware enrollment.

## Architecture status

| Architecture | Installed GRUB/kernel file-signature build | Secure Boot firmware runtime |
|---|---|---|
| x86-64 | Authenticode-signed GRUB; embedded OpenPGP key; signed external menu and kernel/initramfs | Not yet validated with an enrolled owner key |
| AArch64 | Authenticode-signed GRUB; embedded OpenPGP key; signed external menu and kernel/initramfs | Not yet validated with an enrolled owner key |
| RISC-V RV64GC | Offline EFI-stub signing only; installed GRUB chain not covered | Not claimed; firmware acceptance remains unverified |

See ADR 0021, ADR 0022, and ADR 0023 for the trust boundaries and remaining validation work.
