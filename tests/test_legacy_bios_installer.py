from __future__ import annotations

import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class LegacyBiosInstallerTests(unittest.TestCase):
    def read(self, relative: str) -> str:
        return (ROOT / relative).read_text(encoding="utf-8")

    def test_bios_iso_is_x86_64_only_and_contains_signed_installer_payloads(self) -> None:
        builder = self.read("scripts/build-bios-installer-iso.sh")
        self.assertIn('[[ "$TARGET_ARCH" == "x86_64" ]] ||', builder)
        self.assertIn("grub-mkrescue", builder)
        self.assertIn("boot/aura-legacy-bios.marker", builder)
        self.assertIn("rootfs/aura-base-x86_64.tar.gz", builder)
        self.assertIn("boot/vmlinuz-aura-installer", builder)
        self.assertIn("boot/aura-installer-initramfs-x86_64.cpio.gz", builder)
        self.assertIn("aura-payloads.sha256.sig", builder)
        self.assertIn("aura-os-x86_64-bios.iso", builder)
        self.assertNotIn("aarch64", builder)
        self.assertNotIn("riscv64", builder)

    def test_media_verifier_accepts_only_the_exact_bios_manifest_shape(self) -> None:
        verifier = self.read("system/base/installer/verify-media.sh")
        self.assertIn("LEGACY_BIOS_MARKER=", verifier)
        self.assertIn('LEGACY_BIOS_PRESENT=1', verifier)
        self.assertIn('legacy_bios == 1 ? 6', verifier)
        self.assertIn('legacy_bios == 1 && secureboot_expected == 1', verifier)
        self.assertIn('seen_bios_marker != 1', verifier)
        self.assertIn('seen_esp != 1', verifier)

    def test_installer_uses_bios_boot_partition_without_changing_uefi_layout(self) -> None:
        installer = self.read("system/base/installer/install.sh")
        self.assertIn('if [ ! -d /sys/firmware/efi ]; then', installer)
        self.assertIn('BOOT_MODE=legacy-bios', installer)
        self.assertIn('--target=i386-pc', installer)
        self.assertIn('21686148-6449-6E6F-744E-656564454649', installer)
        self.assertIn(',512M,U', installer)
        self.assertIn('mkfs.fat -F 32 -n AURA_EFI', installer)
        self.assertIn('UUID=$ROOT_UUID / ext4 defaults,noatime,errors=remount-ro 0 1', installer)
        self.assertIn('if [ "$BOOT_MODE" != legacy-bios ]; then', installer)
        self.assertIn('boot_mode=legacy-bios', installer)
        self.assertIn('boot_mode=uefi', installer)

    def test_x86_64_rootfs_contains_grub_bios_modules(self) -> None:
        builder = self.read("scripts/build-base-rootfs.sh")
        self.assertIn('PACKAGES+=(grub-pc-bin)', builder)
        self.assertIn('if [[ "$TARGET_ARCH" == "x86_64" ]]', builder)

    def test_ci_builds_and_boots_bios_iso_only_on_x86_64(self) -> None:
        workflow = self.read(".github/workflows/installer-iso.yml")
        self.assertIn("scripts/build-bios-installer-iso.sh", workflow)
        self.assertIn("scripts/test-legacy-bios-iso-qemu.py", workflow)
        self.assertIn("if: matrix.target_arch == 'x86_64'", workflow)
        bios_test = self.read("scripts/test-legacy-bios-iso-qemu.py")
        self.assertIn("qemu-system-x86_64", bios_test)
        self.assertIn('"pc,accel=tcg"', bios_test)
        self.assertIn("SeaBIOS", bios_test)


if __name__ == "__main__":
    unittest.main()
