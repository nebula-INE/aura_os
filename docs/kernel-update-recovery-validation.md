# Kernel update and recovery validation

- **Status:** The three-architecture installed-guest APT update test is wired into CI; its result must remain pending until that workflow completes. Firmware-level Secure Boot manual-fallback validation remains open.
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

### Installed-guest signed APT update (CI integration)

The installer workflow now builds a second kernel release for each architecture
using an isolated output directory and the suffix
`-zz-aura-ci-update`. It packages that real kernel image and its matching
initramfs/module payload separately from the version installed by the ISO.
x86-64 and AArch64 candidate boot files use the same UEFI and GRUB signing
identities as the installed image; the disposable APT repository has its own
per-job Ed25519 signing key.

For each architecture, CI creates a one-architecture APT repository containing
the candidate image and matching `aura-kernel` meta package. The Release and
InRelease metadata are signed. QEMU exposes the repository to the installed
guest through the host-side user network; the guest trusts it only through a
temporary `Signed-By` keyring. The test temporarily isolates the guest's other
APT sources, executes a real `apt-get update` and
`apt-get upgrade --with-new-pkgs`, and restores the original source files
before rebooting.

The guest checks that dpkg installed the new versioned image package, the
package maintainer hooks staged the candidate, and the pending version matches
the candidate metadata. It then reboots from the installed disk and verifies
that `uname -r`, `known-good`, and the installed package all identify the
candidate while `pending` has been cleared by the first-boot confirmation
service. This checks the complete successful update path rather than only APT's
download-only dependency solver.

The workflow enforces QEMU Secure Boot for x86-64 and AArch64. RV64GC is tested
through its current UEFI boot path without claiming Secure Boot support. This
new scenario verifies successful APT update and first-boot confirmation; it
does not yet inject a failed candidate into the same APT-updated installation.
The existing runtime failed-candidate test remains separate, and firmware-level
Secure Boot manual fallback is still a release gate.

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

1. Confirm the new installed-guest APT update workflow passes on x86-64, AArch64, and RV64GC; retain the workflow logs and run ID as evidence.
2. Inject a failed candidate after a real APT update and validate automatic/manual known-good recovery on all supported boot paths. Keep the existing RISC-V runtime rollback result distinct from Secure Boot manual-fallback evidence.
3. With Secure Boot enforced in QEMU on x86-64 and AArch64, stage a signed candidate that cannot complete boot, explicitly select the signed fallback entry, and verify fallback promotion without mutable `grubenv`.
4. Keep production publication disabled until the production APT signing key, independently published fingerprint, repository hosting, key rotation/revocation procedure, and recovery process are established.
5. Keep physical-device and firmware-owner-key enrollment claims separate from QEMU evidence. No Secure Boot support claim is made for RV64GC.

## Commands

Run the focused unit suites from the repository root:

```sh
python3 -m unittest discover -s tests -p 'test_kernel_lifecycle.py' -v
python3 -m unittest discover -s tests -p 'test_kernel_update_repository.py' -v
python3 -m unittest discover -s tests -p 'test_kernel_apt_repository.py' -v
python3 -m unittest discover -s tests -p 'test_grub_signature_enforcement.py' -v
```

The full installer workflow also compiles the installer QEMU harness and runs install/boot/recovery integration tests for all three architectures.
