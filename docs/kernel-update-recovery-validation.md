# Kernel update and recovery validation

- **Status:** Core lifecycle checks and signed-repository APT upgrade resolution are covered by automated tests; installed-guest repository updates and firmware-level Secure Boot fallback remain open.
- **Scope:** APT/dpkg kernel updates, known-good retention, candidate confirmation, and recovery across x86-64, AArch64, and RV64GC.
- **Date:** 2026-12-04

## What is covered

### Signed APT repository and upgrade resolution

`tests/test_kernel_apt_repository.py` builds a disposable OpenPGP-signed APT repository with architecture-filtered package indexes and a pinned `Signed-By` keyring. It checks:

- The repository's `InRelease` can be authenticated with the pinned public key.
- A local APT source can refresh package indexes.
- An installed package status containing the previous kernel image and `aura-kernel` resolves an `apt-get upgrade --download-only` to the newer signed package version.
- The upgrade plan includes both the image and lifecycle meta-package and does not schedule package removals. Because this fixture intentionally republishes the same kernel release with a new Debian package revision, it does not assert retention of a prior, separately versioned kernel image.

The upgrade fixture uses a repackaged test version of the same kernel release. It validates APT authentication and dependency resolution; it does **not** execute dpkg maintainer scripts, replace a running kernel, or prove that a new kernel boots.

### Package lifecycle and non-Secure-Boot recovery

`tests/test_kernel_lifecycle.py` covers candidate staging, preservation of the known-good version, boot confirmation only when `uname -r` matches the pending version, and protection against removing pending/known-good/last kernel packages.

The installer QEMU flow already exercises the non-Secure-Boot failed-candidate path on RV64GC: a deliberately broken one-shot entry fails root UUID discovery, then the known-good kernel boots and the failed state is cleaned up. QEMU evidence remains emulator evidence, not physical hardware validation.

### Signed Secure Boot preflight and manual fallback

For x86-64 and AArch64, installed GRUB verifies signed aliases and intentionally avoids mutable `grubenv`. The update and fallback scripts now authenticate the signed external GRUB menu and relevant versioned kernel/initramfs source files **before** replacing the `current` or `fallback` aliases.

Failure-injection tests cover:
- Rejection of an invalid known-good kernel signature during update activation, while preserving the existing current kernel/initramfs aliases and not creating a pending candidate.
- Rejection of an invalid fallback initramfs signature during manual fallback promotion, while preserving current aliases and retaining the pending candidate for investigation/recovery.
- Successful manual fallback promotion after the selected known-good kernel is reported as the running release.

The unit tests use a controllable `gpgv` stub to inject verification failures. Cryptographic signature verification itself is separately covered by `tests/test_grub_signature_enforcement.py` and the signed boot-file tests. These lifecycle tests do not claim that QEMU firmware Secure Boot has exercised the full installed manual-selection path.

## Remaining release gates

1. Build two distinct, bootable kernel releases for each target and publish them to a disposable signed APT repository using a CI-only signing key.
2. Install the first version into a disposable Aura guest, execute a real `apt-get update && apt-get upgrade` inside the guest, and verify that dpkg runs the package hooks and stages the candidate.
3. Boot and confirm the new release; inject a failed non-Secure-Boot candidate and verify known-good recovery on x86-64, AArch64, and RV64GC.
4. With Secure Boot enabled in QEMU on x86-64 and AArch64, stage a signed candidate that cannot complete boot, explicitly select the signed fallback entry, and verify that fallback promotion updates the current alias without using mutable `grubenv`.
5. Keep production publication disabled until the production APT signing key, independently published fingerprint, repository hosting, key rotation/revocation procedure, and recovery process are established.
6. Keep physical-device and firmware-owner-key enrollment claims separate from QEMU evidence. No Secure Boot support claim is made for RV64GC.

## Commands

Run the focused unit suites from the repository root:

```sh
python3 -m unittest discover -s tests -p 'test_kernel_lifecycle.py' -v
python3 -m unittest discover -s tests -p 'test_kernel_apt_repository.py' -v
python3 -m unittest discover -s tests -p 'test_grub_signature_enforcement.py' -v
```

The full installer workflow also compiles the installer QEMU harness and runs install/boot/recovery integration tests for all three architectures.
