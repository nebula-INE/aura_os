from __future__ import annotations

import importlib.machinery
import importlib.util
import subprocess
import unittest
from pathlib import Path
from unittest.mock import call, patch

ROOT = Path(__file__).resolve().parents[1]
SHELL_PATH = ROOT / "system/desktop/bin/aura-shell"
LOADER = importlib.machinery.SourceFileLoader("aura_shell", str(SHELL_PATH))
SPEC = importlib.util.spec_from_loader("aura_shell", LOADER)
assert SPEC is not None and SPEC.loader is not None
aura_shell = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(aura_shell)


class AuraShellTests(unittest.TestCase):
    def test_launcher_executes_wofi_with_fuzzy_application_search(self) -> None:
        with (
            patch.object(aura_shell.shutil, "which", return_value="/usr/bin/wofi"),
            patch.object(aura_shell.os, "execv") as execv,
        ):
            aura_shell.open_launcher(("--width", "640"))
        execv.assert_called_once_with(
            "/usr/bin/wofi",
            ["/usr/bin/wofi", "--show", "drun", "--prompt", "Search Aura",
             "--insensitive", "--matching", "fuzzy", "--width", "640"],
        )

    def test_launcher_reports_missing_wofi(self) -> None:
        with patch.object(aura_shell.shutil, "which", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "Wofi is not installed"):
                aura_shell.open_launcher()

    def test_launcher_passes_unknown_options_through_to_wofi(self) -> None:
        with patch.object(aura_shell, "open_launcher", return_value=0) as launcher:
            self.assertEqual(aura_shell.main(["launcher", "--width", "640"]), 0)
        launcher.assert_called_once_with(["--width", "640"])

    def test_choose_uses_only_the_supplied_menu_options(self) -> None:
        completed = subprocess.CompletedProcess(["wofi"], 0, stdout="Restart\n", stderr="")
        with (
            patch.object(aura_shell.shutil, "which", return_value="/usr/bin/wofi"),
            patch.object(aura_shell.subprocess, "run", return_value=completed) as runner,
        ):
            selected = aura_shell.choose(("Lock screen", "Restart"), "Aura Power")
        self.assertEqual(selected, "Restart")
        self.assertEqual(runner.call_args.args[0], [
            "/usr/bin/wofi", "--dmenu", "--prompt", "Aura Power",
            "--insensitive", "--matching", "fuzzy",
        ])
        self.assertEqual(runner.call_args.kwargs["input"], "Lock screen\nRestart\n")
        self.assertFalse(runner.call_args.kwargs.get("shell", False))

    def test_unrecognized_menu_output_is_ignored(self) -> None:
        completed = subprocess.CompletedProcess(["wofi"], 0, stdout="systemctl poweroff\n", stderr="")
        with (
            patch.object(aura_shell.shutil, "which", return_value="/usr/bin/wofi"),
            patch.object(aura_shell.subprocess, "run", return_value=completed),
        ):
            self.assertIsNone(aura_shell.choose(("Lock screen", "Shut down"), "Aura Power"))

    def test_cancelled_restart_does_not_run_system_command(self) -> None:
        with (
            patch.object(aura_shell, "choose", side_effect=("Restart", "Cancel")),
            patch.object(aura_shell.subprocess, "run") as runner,
        ):
            self.assertEqual(aura_shell.power_menu(), 0)
        runner.assert_not_called()

    def test_restart_requires_explicit_confirmation(self) -> None:
        completed = subprocess.CompletedProcess(["systemctl", "reboot"], 0)
        with (
            patch.object(aura_shell, "choose", side_effect=("Restart", "Confirm restart")),
            patch.object(aura_shell.subprocess, "run", return_value=completed) as runner,
        ):
            self.assertEqual(aura_shell.power_menu(), 0)
        runner.assert_called_once_with(("systemctl", "reboot"), check=False)

    def test_lock_screen_does_not_offer_or_execute_poweroff(self) -> None:
        completed = subprocess.CompletedProcess(["swaylock"], 0)
        with (
            patch.object(aura_shell, "choose", return_value="Lock screen") as choose,
            patch.object(aura_shell.subprocess, "run", return_value=completed) as runner,
        ):
            self.assertEqual(aura_shell.power_menu(), 0)
        choose.assert_called_once_with(tuple(aura_shell.POWER_ACTIONS), "Aura Power")
        runner.assert_called_once_with(("swaylock",), check=False)

    def test_session_startup_runs_optional_steps_in_order(self) -> None:
        with (
            patch.object(aura_shell, "_run_optional") as run_optional,
            patch.object(aura_shell, "_spawn_optional") as spawn_optional,
        ):
            self.assertEqual(aura_shell.start_session(), 0)
        self.assertEqual(run_optional.call_args_list[0].args[0][:2], (
            "dbus-update-activation-environment", "--systemd",
        ))
        self.assertEqual(run_optional.call_args_list[1].args[0], (
            "/usr/lib/aura/desktop/aura-display", "restore", "--wait", "5",
        ))
        self.assertEqual(spawn_optional.call_args_list, [
            call(("/usr/lib/aura/desktop/aura-wallpaper",)),
            call(("waybar",)),
            call(("lxqt-policykit-agent",)),
        ])
        self.assertEqual(run_optional.call_args_list[2].args[0], (
            "systemctl", "--user", "start", *aura_shell.AUDIO_UNITS,
        ))

    def test_missing_optional_process_does_not_abort_session_setup(self) -> None:
        with (
            patch.object(aura_shell, "_run_optional") as run_optional,
            patch.object(
                aura_shell.subprocess,
                "Popen",
                side_effect=[FileNotFoundError("wallpaper"), None, None],
            ) as spawn_optional,
        ):
            self.assertEqual(aura_shell.start_session(), 0)
        self.assertEqual(spawn_optional.call_count, 3)
        self.assertEqual(run_optional.call_count, 3)


if __name__ == "__main__":
    unittest.main()
