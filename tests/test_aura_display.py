from __future__ import annotations

import json
import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import aura_display  # noqa: E402


WLR_OUTPUTS = """\
DP-1 "Aura test monitor"
  Enabled: yes
  Modes:
    1920x1080 px, 60.000000 Hz (current, preferred)
    1280x720 px, 60.000000 Hz
  Position: 0,0
  Transform: 90
  Scale: 1.250000
HDMI-A-1 "Disconnected output"
  Enabled: no
  Modes:
  Position: 0,0
  Transform: normal
  Scale: 1.000000
"""


class AuraDisplayTests(unittest.TestCase):
    def test_parse_outputs_extracts_current_mode_scale_and_transform(self) -> None:
        parsed = aura_display.parse_outputs(WLR_OUTPUTS)
        self.assertTrue(parsed["DP-1"]["enabled"])
        self.assertEqual(parsed["DP-1"]["mode"], "1920x1080@60Hz")
        self.assertEqual(parsed["DP-1"]["modes"], [
            "1920x1080@60Hz", "1280x720@60Hz",
        ])
        self.assertEqual(parsed["DP-1"]["scale"], 1.25)
        self.assertEqual(parsed["DP-1"]["transform"], "90")
        self.assertFalse(parsed["HDMI-A-1"]["enabled"])

    def test_save_writes_private_validated_profile(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            with patch.dict(os.environ, {"XDG_CONFIG_HOME": temporary}):
                completed = subprocess.CompletedProcess(
                    ["wlr-randr"], 0, stdout=WLR_OUTPUTS, stderr=""
                )
                with patch.object(aura_display.subprocess, "run", return_value=completed):
                    profile = aura_display.save_output("DP-1")
                path = Path(temporary) / "aura" / "displays.json"
                payload = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(profile, {
                    "mode": "1920x1080@60Hz", "scale": 1.25, "transform": "90",
                })
                self.assertEqual(payload["version"], 1)
                self.assertEqual(payload["outputs"]["DP-1"], profile)
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
                self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)

    def test_restore_applies_only_connected_profiles_and_skips_unavailable_mode(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            with patch.dict(os.environ, {"XDG_CONFIG_HOME": temporary, "PATH": os.environ["PATH"]}):
                path = Path(temporary) / "aura" / "displays.json"
                aura_display.write_profiles({
                    "DP-1": {
                        "mode": "2560x1440@144Hz",
                        "scale": 1.5,
                        "transform": "normal",
                    },
                    "HDMI-A-1": {
                        "mode": "1920x1080@60Hz",
                        "scale": 1.0,
                        "transform": "normal",
                    },
                }, path)
                query = subprocess.CompletedProcess(
                    ["wlr-randr"], 0, stdout=WLR_OUTPUTS, stderr=""
                )
                apply = subprocess.CompletedProcess(
                    ["wlr-randr"], 0, stdout="", stderr=""
                )
                with patch.object(
                    aura_display.subprocess, "run", side_effect=[query, apply]
                ) as runner:
                    restored = aura_display.restore_profiles(wait_seconds=0)
                self.assertEqual(restored, ["DP-1"])
                command = runner.call_args_list[1].args[0]
                self.assertEqual(command[:3], ["wlr-randr", "--output", "DP-1"])
                self.assertNotIn("--mode", command)
                self.assertIn("--scale", command)
                self.assertEqual(command[-1], "normal")

    def test_damaged_settings_fail_closed_without_running_display_commands(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            with patch.dict(os.environ, {"XDG_CONFIG_HOME": temporary}):
                path = Path(temporary) / "aura" / "displays.json"
                path.parent.mkdir()
                path.write_text("{broken", encoding="utf-8")
                with patch.object(aura_display.subprocess, "run") as runner:
                    self.assertEqual(aura_display.restore_profiles(wait_seconds=0), [])
                runner.assert_not_called()

    def test_invalid_profiles_are_not_written(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "aura" / "displays.json"
            aura_display.write_profiles({
                "DP-1": {"mode": "not-a-mode", "scale": 99, "transform": "execute"},
                "../bad": {"mode": "1920x1080@60Hz", "scale": 1, "transform": "normal"},
            }, path)
            payload = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(payload["outputs"], {})

    def test_symlinked_settings_file_is_not_followed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            outside = root / "outside.json"
            outside.write_text('{"version":1,"outputs":{}}', encoding="utf-8")
            directory = root / "aura"
            directory.mkdir()
            (directory / "displays.json").symlink_to(outside)
            self.assertEqual(aura_display.load_profiles(directory / "displays.json"), {})


if __name__ == "__main__":
    unittest.main()
