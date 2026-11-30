# ADR 0022: Sign installed EFI kernels and enforce kernel-module signatures

- **Status:** Implemented as a build/package stage; firmware-to-userspace enforcement remains open
- **Date:** 2026-11-30
- **Scope:** Signing of versioned installed kernels and their loadable modules on x86-64, AArch64, and RV64GC

## Context

ADR 0021 established a dedicated RSA-3072 X.509 identity for EFI-stub Authenticode signatures on boot media. The installed kernel is a separate EFI-stub build packaged as a versioned Debian package, and its module tree is packaged alongside it. Signing only the installer kernel leaves the installed kernel and module artifacts without equivalent provenance.

A signed kernel alone is not an end-to-end Secure Boot chain. Firmware must first authenticate the installed bootloader, and that bootloader must enforce signatures on every executable it loads. In this repository the installed GRUB chain and the external initramfs are not yet authenticated or runtime-tested.

## Decision

1. Reuse the dedicated UEFI Secure Boot certificate from ADR 0021 for the installed EFI-stub kernel and the kernel's module-signing identity. Do not reuse the Ed25519 installer-manifest or OpenPGP APT-repository keys.
2. Build a private-key-plus-certificate PEM bundle in a runner-owned temporary directory and configure the installed-kernel build with:
   - `CONFIG_MODULE_SIG=y`
   - `CONFIG_MODULE_SIG_ALL=y`
   - `CONFIG_MODULE_SIG_FORCE=y`
   - `CONFIG_MODULE_SIG_SHA256=y`
   - `CONFIG_MODULE_SIG_KEY=<temporary PEM bundle>`
3. Let the kernel's `modules_install` stage sign modules after the configured strip step. Do not strip or otherwise mutate modules after their signature is appended.
4. Verify every installed module with `modinfo`: its signer must match the certificate Common Name, its signature identifier must be PKCS#7, and its hash algorithm must be SHA-256. Record the verified module paths and certificate fingerprint in a report.
5. Sign the installed EFI-stub kernel with `sbsign` using the same key/certificate and verify it with `sbverify --cert`.
6. Include only the public DER certificate, kernel-signature report, module-signature report, and fingerprinted metadata in the versioned kernel image package. Never include the private key or temporary PEM bundle in the package, ISO, or uploaded build artifacts.
7. Make the installable-media CI build the installed kernel in this signed mode for all three target architectures. CI uses its ephemeral key; tagged releases continue to require the explicitly configured release identity and fingerprint.

## Enforcement boundary

`CONFIG_MODULE_SIG_FORCE=y` makes the built kernel reject unsigned modules and modules signed by an untrusted key. This policy applies even when firmware Secure Boot is disabled. Third-party or locally built modules must therefore be signed by a trusted module-signing identity before they can be loaded.

This stage does **not** enable Secure Boot for an installed Aura system. The installed GRUB EFI executable, GRUB's verification policy, the external initramfs, GRUB configuration, and the complete firmware-to-kernel handoff are not yet authenticated as a chain. The installer must continue to document that Secure Boot is to be disabled before the first installed-system boot. The public certificate being present on disk is not equivalent to enrollment in firmware db or MOK.

Offline signature verification in CI is not firmware runtime validation. No RISC-V firmware acceptance is claimed.

## Required next milestones

1. Select and implement a maintained installed bootloader trust model (for example, a supported shim/MOK chain or an owner-signed GRUB that enforces verification).
2. Authenticate the installed GRUB executable, configuration policy, kernel, and external initramfs; fail closed if any required signature is absent or invalid.
3. Integrate signed APT kernel updates and one-boot rollback with key availability, key rotation, revocation, and recovery procedures.
4. Add enrolled-key QEMU firmware tests for x86-64 and AArch64, followed by tests on physical reference devices. Keep RISC-V firmware acceptance a separate gate.
5. Do not advertise installed-system Secure Boot support until the full chain has passed those tests.

## Verification reference

The module-signing configuration and the warning that signed modules must not be modified after signing follow the Linux kernel's [module-signing documentation](https://docs.kernel.org/admin-guide/module-signing.html).
