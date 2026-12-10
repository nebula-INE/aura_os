# ADR 0016: APT-managed kernel packages and boot update policy

- **Status:** Versioned packages, signed APT repository builder/client trust, and tag-gated publication workflow implemented; production publication and full rollback qualification remain gated
- **Date:** 2026-12-01
- **Scope:** Installed kernel delivery, authenticated updates, and known-good recovery across x86-64, AArch64, and RV64GC

## Context

The original installer copied a fixed kernel payload to `/boot/vmlinuz-aura`
and wrote a hand-maintained GRUB configuration. That kernel was not owned by
dpkg, so package lifecycle, update ordering, and retention of a known-good
kernel could not be managed consistently.

## Decision

Use Debian **APT/dpkg packages** for installed kernel delivery. Do not
introduce an A/B root filesystem as the first update mechanism.

The package contract is:

1. Build an architecture-native image package named
   `aura-kernel-image-<kernel-release>` and an architecture-independent
   lifecycle meta package named `aura-kernel`. The image package version is
   derived from the exact `make kernelrelease` output, not only the upstream
   source tag.
2. Keep the kernel image and its matching persistent-root initramfs together.
   x86-64 and AArch64 ship a versioned external initramfs; RV64GC retains its
   embedded persistent-root `/init` behavior.
3. Install versioned files under `/boot`; never overwrite the currently
   running kernel in place. Retain older image packages as fallback candidates.
4. Generate GRUB entries from validated installed version metadata. Each
   version gets a normal entry and a Recovery Mode entry, both using the
   installed root UUID and architecture-specific command line.
5. On a non-Secure-Boot installation, package activation saves the previous
   known-good kernel as the default and selects the new candidate for one boot
   through GRUB's `next_entry`. On a fresh installation, the first kernel is
   the initial default.
6. In the installed signature-enforced GRUB path for x86-64/AArch64, do not
   rely on mutable `grubenv`. Keep signed `current` and `fallback` aliases
   and the separately signed GRUB menu. Fallback selection is manual by design;
   after the fallback kernel boots, the confirmation service promotes it to
   the current alias and clears the pending candidate. ADR 0023 defines this
   trust boundary. RV64GC remains on the non-Secure-Boot one-shot path.
7. A boot-confirmation service records a candidate as known-good only when
   `uname -r` matches the pending kernel release. The image package removal
   hook refuses to remove the pending, known-good, or last installed kernel
   unless an explicit unsafe-removal override is supplied.
8. Publish kernel packages through a signed APT repository. Authenticated
   `InRelease`/`Release.gpg` metadata is the publisher trust boundary;
   package hashes alone are not publisher authentication. The APT repository
   identity must remain separate from installer-media, UEFI Authenticode, and
   installed-GRUB signing identities.

## Update lifecycle

The installer ISO carries the architecture-matched Debian packages in its
signed payload manifest and installs them into the target with dpkg. The
package maintainer scripts generate the initial GRUB menu and stage the
first-boot confirmation state.

For repository-based updates, `apt update` authenticates the repository
metadata using the dedicated `Signed-By` keyring; `apt upgrade` then installs
the new image and meta packages. On non-Secure-Boot installs, package
activation requests a one-time candidate boot. On signature-enforced installed
GRUB, package activation updates the signed aliases and retains the signed
manual fallback entry instead of modifying mutable GRUB environment state.
The previous image remains installed until the candidate has been confirmed.

## Current implementation boundary

Implemented in the package and APT repository work:

- Architecture-specific image/meta package generation for x86-64, AArch64,
  and RV64GC.
- Exact kernel release metadata and matching initramfs/module payloads.
- Installer manifest entries and dpkg installation into the target root.
- Validated kernel metadata, versioned GRUB entries, Recovery Mode entries,
  known-good state, and package-removal guards.
- Signed APT repository builder with architecture-filtered Packages indexes,
  `Release`, `InRelease`, and detached `Release.gpg`.
- A dedicated APT client keyring and Deb822 `Signed-By` source restricted to
  the target architecture and HTTPS.
- Tag-gated GitHub Pages publishing that retains older package versions.
- Unit tests for package metadata, repository signatures, architecture
  filtering, wrong-key rejection, local `apt-get update`, and rootfs source
  validation.

Still gated:

- First production publication requires the dedicated APT signing Secret,
  public-key/fingerprint Variables, and GitHub Pages deployment from the
  `gh-pages` branch.
- The installed-guest QEMU workflow now stages a real signed APT update on
  a separate test disk and validates recovery on all three architectures.
  RV64GC stages a temporary rollback-test identity copied from the APT-built
  kernel payload, injects a bad root UUID into that one-shot entry, and checks
  automatic boot of the saved known-good kernel. Secure-Boot x86-64/AArch64
  boots the signed fallback pair through the current alias and validates
  signature-checked promotion; interactive GRUB menu selection and a true
  candidate boot failure under firmware Secure Boot remain open.
- A firmware or hardware watchdog for a kernel that hangs without rebooting
  is not implemented. The non-Secure-Boot one-shot selection falls back after
  a failed boot returns/restarts; a hard hang still requires reset. The signed
  GRUB path requires the user to select the signed fallback entry after reset.
- Production support on physical devices is not claimed by QEMU validation.
  Firmware key enrollment, physical reference-device testing, key rotation,
  revocation, rescue behavior, and production release-key provisioning remain
  separate gates.

## Security and rollback requirements

- Keep the APT repository signing key separate from installer-media,
  UEFI Authenticode, and GRUB OpenPGP identities.
- Reject packages whose Debian architecture does not match the installed OS.
- Treat kernel and initramfs as one versioned pair.
- Keep the previous known-good image until the new candidate is confirmed.
- Never garbage-collect the only bootable kernel.
- Exercise successful repository update, candidate activation, failure,
  fallback selection, and cleanup only after health confirmation on each
  supported boot path.
- Do not describe manual signed fallback as automatic rollback or as a
  watchdog-protected recovery guarantee.

A/B root filesystem updates may be reconsidered later if package-based
kernel/rootfs updates cannot meet a measured atomicity or rollback requirement.
The initial implementation should avoid two competing update mechanisms.
