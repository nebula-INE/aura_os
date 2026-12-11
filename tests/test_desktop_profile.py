from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from install_desktop_profile import DESKTOP_PACKAGES, install_desktop_profile  # noqa: E402
from test_base_rootfs import make_rootfs  # noqa: E402
from verify_base_rootfs import validate_rootfs  # noqa: E402


class DesktopProfileTests(unittest.TestCase):
    def make_desktop_rootfs(self, root: Path) -> None:
        make_rootfs(root)
        status = root / "var/lib/dpkg/status"
        paragraphs = [
            f"Package: {name}\nStatus: install ok installed"
            for name in sorted(DESKTOP_PACKAGES)
        ]
        status.write_text(
            status.read_text(encoding="utf-8").rstrip()
            + "\n\n" + "\n\n".join(paragraphs) + "\n",
            encoding="utf-8",
        )
        systemd = root / "usr/lib/systemd/system"
        (systemd / "graphical.target").write_text(
            "[Unit]\nDescription=Graphical target\n", encoding="utf-8"
        )
        (systemd / "greetd.service").write_text(
            "[Service]\nExecStart=/usr/sbin/greetd\n", encoding="utf-8"
        )
        (systemd / "iwd.service").write_text(
            "[Service]\nExecStart=/usr/libexec/iwd\n", encoding="utf-8"
        )

    def test_package_manifest_matches_profile(self) -> None:
        manifest = ROOT / "system/desktop/packages.txt"
        packages = {
            line.strip() for line in manifest.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        }
        self.assertEqual(packages, DESKTOP_PACKAGES)

    def test_installs_session_and_graphical_login(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "rootfs"
            root.mkdir()
            self.make_desktop_rootfs(root)
            install_desktop_profile(root, ROOT)

            default = root / "etc/systemd/system/default.target"
            self.assertEqual(default.readlink().as_posix(),
                             "/usr/lib/systemd/system/graphical.target")
            greetd_link = root / "etc/systemd/system/graphical.target.wants/greetd.service"
            self.assertEqual(greetd_link.readlink().as_posix(),
                             "/usr/lib/systemd/system/greetd.service")
            iwd_link = root / "etc/systemd/system/multi-user.target.wants/iwd.service"
            self.assertEqual(iwd_link.readlink().as_posix(),
                             "/usr/lib/systemd/system/iwd.service")
            self.assertTrue((root / "usr/share/wayland-sessions/aura.desktop").is_file())
            self.assertTrue((root / "usr/lib/aura/desktop/session").stat().st_mode & 0o111)
            shell = root / "usr/bin/aura-shell"
            self.assertTrue(shell.is_file())
            self.assertTrue(shell.stat().st_mode & 0o111)
            shell_text = shell.read_text(encoding="utf-8")
            compile(shell_text, str(shell), "exec")
            for component in (
                '("/usr/lib/aura/desktop/aura-wallpaper",)',
                '("waybar",)',
                '("lxqt-policykit-agent",)',
            ):
                self.assertIn(component, shell_text)
            power_entry = root / "usr/share/applications/aura-power.desktop"
            self.assertTrue(power_entry.is_file())
            self.assertIn("Exec=aura-shell power", power_entry.read_text(encoding="utf-8"))
            display_helper = root / "usr/lib/aura/desktop/aura-display"
            self.assertTrue(display_helper.is_file())
            self.assertTrue(display_helper.stat().st_mode & 0o111)
            compile(display_helper.read_text(encoding="utf-8"), str(display_helper), "exec")
            self.assertTrue((root / "etc/xdg/labwc/autostart").stat().st_mode & 0o111)

            for relative in (
                "usr/bin/aura-launcher",
                "usr/bin/aura-settings",
                "usr/lib/aura/desktop/aura-wallpaper",
            ):
                program = root / relative
                self.assertTrue(program.is_file(), relative)
                self.assertTrue(program.stat().st_mode & 0o111, relative)
                subprocess.run(["sh", "-n", str(program)], check=True)

            iwd_config = (root / "etc/iwd/main.conf").read_text(encoding="utf-8")
            self.assertIn("EnableNetworkConfiguration=false", iwd_config)
            wireless_config = (root / "etc/systemd/network/30-wireless.network").read_text(encoding="utf-8")
            for setting in ("Type=wlan", "WLANInterfaceType=station", "DHCP=yes",
                            "IPv6AcceptRA=yes", "LinkLocalAddressing=ipv6"):
                self.assertIn(setting, wireless_config)

            settings_entry = root / "usr/share/applications/aura-settings.desktop"
            settings_text = settings_entry.read_text(encoding="utf-8")
            self.assertIn("Name=Aura Settings", settings_text)
            self.assertIn("Exec=aura-settings", settings_text)
            self.assertIn("Terminal=false", settings_text)
            settings_script = (ROOT / "system/desktop/bin/aura-settings").read_text(encoding="utf-8")
            self.assertIn("Manage Wi-Fi", settings_script)
            self.assertIn("iwctl", settings_script)
            self.assertIn('save_display_profile "$output"', settings_script)
            autostart_script = (ROOT / "system/desktop/defaults/labwc/autostart").read_text(encoding="utf-8")
            self.assertIn("aura-shell start", autostart_script)
            self.assertNotIn("waybar >/dev/null", autostart_script)
            subprocess.run(["sh", "-n", str(ROOT / "system/desktop/bin/aura-settings")], check=True)
            subprocess.run(["sh", "-n", str(ROOT / "system/desktop/bin/aura-launcher")], check=True)

            rc_root = ET.parse(root / "etc/xdg/labwc/rc.xml").getroot()
            keybinds = {
                node.attrib.get("key")
                for node in rc_root.findall("./keyboard/keybind")
            }
            self.assertIn("W-S-q", keybinds)
            self.assertIn("W-d", keybinds)
            self.assertIn("W-S-p", keybinds)
            self.assertIn("W-F10", keybinds)
            self.assertIn('command="aura-settings"', (root / "etc/xdg/labwc/rc.xml").read_text(encoding="utf-8"))
            self.assertNotIn("W-Shift-q", keybinds)
            waybar = json.loads((root / "etc/xdg/waybar/config").read_text())
            self.assertIn("clock", waybar["modules-center"])
            self.assertIn("network", waybar["modules-right"])
            self.assertEqual(waybar["custom/aura"]["on-click"], "aura-shell launcher")
            self.assertEqual(waybar["custom/aura"]["on-click-right"], "aura-shell power")
            greetd = (root / "etc/greetd/config.toml").read_text()
            self.assertIn("tuigreet", greetd)
            self.assertIn("/usr/lib/aura/desktop/session", greetd)

            subprocess.run(["sh", "-n", str(root / "usr/lib/aura/desktop/session")], check=True)
            subprocess.run(["sh", "-n", str(root / "etc/xdg/labwc/autostart")], check=True)
            result = validate_rootfs(root, "x86_64", desktop_profile=True)
            self.assertTrue(result["desktop_installed"])
            self.assertEqual(result["desktop_profile"], "labwc-wayland")

    def test_installation_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "rootfs"
            root.mkdir()
            self.make_desktop_rootfs(root)
            install_desktop_profile(root, ROOT)
            install_desktop_profile(root, ROOT)
            self.assertTrue((root / "etc/systemd/system/default.target").is_symlink())

    def test_rejects_missing_packages_before_copying_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "rootfs"
            root.mkdir()
            self.make_desktop_rootfs(root)
            status = root / "var/lib/dpkg/status"
            status.write_text(
                status.read_text().replace(
                    "Package: labwc\nStatus: install ok installed\n\n", ""
                ),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "labwc"):
                install_desktop_profile(root, ROOT)
            self.assertFalse((root / "etc/greetd/config.toml").exists())

    def test_rejects_non_debian_rootfs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "rootfs"
            (root / "etc").mkdir(parents=True)
            (root / "etc/os-release").write_text("ID=alpine\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Debian root filesystem"):
                install_desktop_profile(root, ROOT)

    def test_rejects_host_root(self) -> None:
        with self.assertRaisesRegex(ValueError, "host root filesystem"):
            install_desktop_profile(Path("/"), ROOT)


if __name__ == "__main__":
    unittest.main()
