# ADR 0022: Sign installed EFI kernels and enforce kernel-module signatures

- **Status:** Installed kernel and module signing implemented; GRUB file-verification handoff is defined in ADR 0023; firmware-on runtime validation remains open
- **Date:** 2026-11-30
- **Scope:** Signing of versioned installed kernels and their loadable modules on x86-64, AArch64, and RV64GC

## Context

ADR 0021 established a dedicated RSA-3072 X.509 identity for EFI-stub Authenticode signatures on boot media. The installed kernel is a separate EFI-stub build packaged as a versioned Debian package, and its module tree is packaged alongside it. Signing only the installer kernel leaves the installed kernel and module artifacts without equivalent provenance.

A signed kernel alone is not an end-to-end Secure Boot chain. Firmware must authenticate the installed bootloader, and that bootloader must enforce signatures on every file it loads. ADR 0023 defines the installed GRUB trust chain and adds detached signatures for the external initramfs; firmware-on runtime validation remains a separate gate.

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

Together with ADR 0023, this stage provides a build/install path for an Authenticode-signed GRUB EFI image which embeds a GPG verification key, plus signed installed kernels and initramfs files. It still does **not** establish production Secure Boot support: firmware acceptance of the installed GRUB with the owner certificate enrolled has not yet been validated on QEMU or physical reference hardware. The installer must continue to document that Secure Boot is to be disabled before the first installed-system boot until that runtime gate passes. The public certificate being present on disk is not equivalent to enrollment in firmware db or MOK.

Offline signature verification in CI is not firmware runtime validation. No RISC-V firmware acceptance is claimed.

## Required next milestones

1. Complete and validate the owner-signed GRUB path specified in ADR 0023, including strict file-signature enforcement and the current/fallback boot alias workflow.
2. Add enrolled-key QEMU firmware tests for x86-64 and AArch64, followed by tests on physical reference devices. Keep RISC-V firmware acceptance a separate gate.
3. Integrate signed APT kernel updates and manual fallback recovery with key availability, key rotation, revocation, and rescue procedures.
4. Do not advertise installed-system Secure Boot support until the full chain has passed firmware-on and physical-device tests.

## Verification reference

The module-signing configuration and the warning that signed modules must not be modified after signing follow the Linux kernel's [module-signing documentation](https://docs.kernel.org/admin-guide/module-signing.html).
