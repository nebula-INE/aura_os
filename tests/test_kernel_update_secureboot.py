from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from kernel_update_secureboot import (  # noqa: E402
    FAILURE_MENU_TIMEOUT,
    INVALID_ROOT_UUID,
    rewrite_failure_menu,
)


class SecureBootFailureMenuTests(unittest.TestCase):
    def setUp(self) -> None:
        self.menu = """set timeout=5
set default=0
menuentry 'Aura OS (current)' --unrestricted {
    search --no-floppy --label AURA_ROOTFS --set=root
    probe --set=root_uuid --fs-uuid ($root)
    linux /boot/vmlinuz-aura-current root=UUID=$root_uuid aura.rootfs=1 console=ttyS0,115200n8
    initrd /boot/aura-initramfs-current.cpio.gz
}
menuentry 'Aura OS (fallback)' --unrestricted {
    search --no-floppy --label AURA_ROOTFS --set=root
    probe --set=root_uuid --fs-uuid ($root)
    linux /boot/vmlinuz-aura-fallback root=UUID=$root_uuid aura.rootfs=1 console=ttyS0,115200n8
    initrd /boot/aura-initramfs-fallback.cpio.gz
}
"""

    def test_only_current_entry_is_made_unbootable(self) -> None:
        result = rewrite_failure_menu(self.menu)
        current, fallback = result.split("menuentry 'Aura OS (fallback)'", 1)
        self.assertIn(f"set timeout={FAILURE_MENU_TIMEOUT}", result)
        self.assertIn("probe --set=root_uuid --fs-uuid ($root)", current)
        self.assertIn(f"root=UUID={INVALID_ROOT_UUID}", current)
        self.assertNotIn("root=UUID=$root_uuid", current)
        self.assertNotIn("set root_uuid=", current)
        self.assertNotIn(INVALID_ROOT_UUID, fallback)
        self.assertIn("root=UUID=$root_uuid", fallback)
        self.assertIn("vmlinuz-aura-fallback", fallback)
        self.assertIn("aura-initramfs-fallback.cpio.gz", fallback)

    def test_rejects_menu_without_current_entry(self) -> None:
        with self.assertRaisesRegex(ValueError, "no current entry"):
            rewrite_failure_menu("set timeout=5\nmenuentry 'Other' {\n}\n")

    def test_rejects_unexpected_current_entry_layout(self) -> None:
        menu = self.menu.replace(
            "probe --set=root_uuid --fs-uuid ($root)",
            "search --fs-uuid --set=root",
            1,
        )
        with self.assertRaisesRegex(ValueError, "root UUID probe"):
            rewrite_failure_menu(menu)

    def test_rejects_current_entry_without_kernel_root_uuid_argument(self) -> None:
        menu = self.menu.replace("root=UUID=$root_uuid", "root=/dev/vda", 1)
        with self.assertRaisesRegex(ValueError, "root UUID kernel argument"):
            rewrite_failure_menu(menu)

    def test_rejects_unexpected_timeout(self) -> None:
        with self.assertRaisesRegex(ValueError, "timeout"):
            rewrite_failure_menu(self.menu.replace("set timeout=5", "set timeout=0"))


if __name__ == "__main__":
    unittest.main()
