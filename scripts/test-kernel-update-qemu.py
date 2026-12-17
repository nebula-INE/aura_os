#!/usr/bin/env python3
"""Exercise a signed APT kernel upgrade and first boot in an installed QEMU guest."""

from __future__ import annotations

import argparse
import base64
import functools
import http.server
import os
import re
import runpy
import shlex
import subprocess
import sys
import threading
import time
from pathlib import Path

import pexpect

from kernel_update_secureboot import QemuMonitor, rewrite_failure_menu


ROOT = Path(__file__).resolve().parents[1]
USERNAME = "auraci"
PASSWORD = "Aura-CI-Only-2026!"


def require_file(path: Path, description: str) -> None:
    if not path.is_file() or path.stat().st_size == 0:
        raise RuntimeError(f"required {description} is missing or empty: {path}")


def signed_failure_menu(architecture: str, log_dir: Path) -> tuple[str, str]:
    """Create a throwaway signed menu with a failing current entry for recovery testing."""
    menu_source = ROOT / "build" / "grub-secureboot" / architecture / "aura-grub.cfg"
    require_file(menu_source, "built signed GRUB menu")
    signing_home = os.environ.get("AURA_GRUB_SIGNING_GNUPGHOME", "")
    signing_key = os.environ.get("AURA_GRUB_SIGNING_KEY_ID", "")
    public_key = Path(os.environ.get("AURA_GRUB_PUBLIC_KEY_FILE", ""))
    if not signing_home or not signing_key:
        raise RuntimeError("GRUB CI signing identity is required for the Secure Boot recovery test")
    require_file(public_key, "GRUB signature verification public key")

    menu_path = log_dir / f"aura-{architecture}-secureboot-failure-menu.cfg"
    signature_path = log_dir / f"aura-{architecture}-secureboot-failure-menu.cfg.sig"
    menu_path.write_text(
        rewrite_failure_menu(menu_source.read_text(encoding="utf-8")),
        encoding="utf-8",
    )
    subprocess.run(
        [
            "gpg", "--batch", "--yes", "--homedir", signing_home,
            "--digest-algo", "SHA256", "--local-user", signing_key,
            "--detach-sign", "--output", str(signature_path), str(menu_path),
        ],
        check=True,
    )
    subprocess.run(
        ["gpgv", "--keyring", str(public_key), str(signature_path), str(menu_path)],
        check=True,
    )
    return (
        base64.b64encode(menu_path.read_bytes()).decode("ascii"),
        base64.b64encode(signature_path.read_bytes()).decode("ascii"),
    )


def firmware_vars(architecture: str, secure_boot: bool) -> Path:
    if secure_boot:
        value = os.environ.get("AURA_QEMU_SECURE_BOOT_VARS_FILE", "")
        if not value:
            raise RuntimeError("AURA_QEMU_SECURE_BOOT_VARS_FILE is required for Secure Boot")
        path = Path(value)
    elif architecture == "x86_64":
        path = Path(os.environ.get("OVMF_VARS", "/usr/share/OVMF/OVMF_VARS_4M.fd"))
    elif architecture == "aarch64":
        path = Path(os.environ.get("AAVMF_VARS", "/usr/share/AAVMF/AAVMF_VARS.fd"))
    else:
        path = Path(
            os.environ.get(
                "RISCV_EFI_VARS", "/usr/share/qemu-efi-riscv64/RISCV_VIRT_VARS.fd"
            )
        )
    require_file(path, "QEMU UEFI variables template")
    return path


def login(child: pexpect.spawn, *, timeout: int = 360) -> None:
    child.expect("AURA_ROOT_DEVICE_MATCHED", timeout=timeout)
    child.expect(r"login:\s*", timeout=120)
    child.sendline(USERNAME)
    child.expect(r"Password:\s*", timeout=60)
    child.sendline(PASSWORD)
    child.expect(r"[$#] ", timeout=90)


def _disable_terminal_echo(child: pexpect.spawn) -> None:
    child.sendline("stty -echo")
    child.expect(r"[$#] ", timeout=30)


def _restore_terminal_echo(child: pexpect.spawn) -> None:
    child.sendline("stty echo")
    child.expect(r"[$#] ", timeout=30)


def run_sudo_script(
    child: pexpect.spawn,
    script: str,
    marker: str,
    *,
    timeout: int,
) -> None:
    # Disable line echo before sending the command: otherwise pexpect can
    # mistake the marker embedded in the echoed command for script output.
    _disable_terminal_echo(child)
    command = (
        "sudo -k && sudo -S -p 'AURA_KERNEL_UPDATE_SUDO_PASSWORD:' "
        "sh -eu -c "
        + shlex.quote(script)
        + f"; status=$?; printf '\\n{marker}:%s\\n' \"$status\""
    )
    child.sendline(command)
    child.expect("AURA_KERNEL_UPDATE_SUDO_PASSWORD:", timeout=30)
    child.sendline(PASSWORD)
    child.expect(rf"{re.escape(marker)}:(\d+)", timeout=timeout)
    status = int(child.match.group(1))
    child.expect(r"[$#] ", timeout=60)
    _restore_terminal_echo(child)
    if status != 0:
        raise RuntimeError(f"guest script failed with exit status {status}: {marker}")


def write_guest_base64_file(
    child: pexpect.spawn,
    destination: str,
    payload: str,
) -> None:
    """Transfer a base64 file via an unprivileged TTY staging file.

    The payload is first written by the logged-in test user to /tmp. A separate
    sudo command then decodes it into /boot atomically. Keeping the payload
    stream outside sudo avoids sudo -S competing with the base64 decoder for
    the same PTY stdin, which can stall on consecutive transfers.
    """
    if not payload or re.fullmatch(r"[A-Za-z0-9+/=]+", payload) is None:
        raise ValueError("guest file payload must be non-empty base64 text")

    staged_path = f"/tmp/aura-kernel-update-{os.getpid()}-{Path(destination).name}.b64"
    quoted_staged = shlex.quote(staged_path)
    quoted_destination = shlex.quote(destination)
    quoted_destination_tmp = shlex.quote(f"{destination}.tmp")

    _disable_terminal_echo(child)
    child.sendline(f"umask 077; cat > {quoted_staged}")
    # Keep every line far below the usual 4096-byte canonical TTY limit.
    for offset in range(0, len(payload), 76):
        child.sendline(payload[offset : offset + 76])
    child.sendcontrol("d")
    child.expect(r"[$#] ", timeout=60)
    _restore_terminal_echo(child)

    install_script = f"""set -eu
staged={quoted_staged}
destination_tmp={quoted_destination_tmp}
trap 'rm -f "$staged" "$destination_tmp"' EXIT HUP INT TERM
test -s "$staged"
base64 --decode "$staged" > "$destination_tmp"
chmod 0644 "$destination_tmp"
mv -f "$destination_tmp" {quoted_destination}
rm -f "$staged"
trap - EXIT HUP INT TERM
"""
    run_sudo_script(
        child,
        install_script,
        "AURA_BASE64_FILE_WRITTEN",
        timeout=90,
    )

def start_repository_server(repository: Path) -> tuple[http.server.ThreadingHTTPServer, int]:
    class QuietHandler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args: object, **kwargs: object) -> None:
            super().__init__(*args, directory=str(repository), **kwargs)

        def log_message(self, _format: str, *_args: object) -> None:
            pass

    server = http.server.ThreadingHTTPServer(("0.0.0.0", 0), QuietHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, int(server.server_address[1])


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--arch", required=True, choices=("x86_64", "aarch64", "riscv64"))
    parser.add_argument("--disk", type=Path, required=True)
    parser.add_argument("--repository", type=Path, required=True)
    parser.add_argument(
        "--secure-boot",
        action="store_true",
        help="boot the installed guest with the enrolled QEMU Secure Boot identity",
    )
    parser.add_argument(
        "--failure-injection",
        action="store_true",
        help=(
            "after a signed APT upgrade, force the non-Secure-Boot one-shot candidate "
            "to fail or exercise real Secure Boot GRUB fallback selection"
        ),
    )
    args = parser.parse_args()

    if args.secure_boot and args.arch == "riscv64":
        parser.error("installed-system Secure Boot is not supported for riscv64")
    disk = args.disk.resolve()
    repository = args.repository.resolve()
    require_file(disk, "installed Aura QEMU disk")
    require_file(repository / "aura-kernel-archive-keyring.gpg", "disposable dearmored APT trust key")
    require_file(repository / "dists/stable/InRelease", "signed APT InRelease metadata")
    require_file(repository / "KERNEL-RELEASE.txt", "candidate kernel release metadata")
    require_file(repository / "KERNEL-PACKAGE-VERSION.txt", "candidate package version metadata")
    candidate_release = (repository / "KERNEL-RELEASE.txt").read_text(encoding="ascii").strip()
    candidate_package_version = (
        repository / "KERNEL-PACKAGE-VERSION.txt"
    ).read_text(encoding="ascii").strip()
    trust_key_b64 = base64.b64encode(
        (repository / "aura-kernel-archive-keyring.gpg").read_bytes()
    ).decode("ascii")
    if not candidate_release or not candidate_package_version:
        raise RuntimeError("candidate package metadata is empty")

    harness = runpy.run_path(
        str(ROOT / "scripts/test-installer-qemu.py"),
        run_name="aura_kernel_update_harness",
    )
    spawn_qemu = harness["spawn_qemu"]
    report_serial_log_tail = harness["report_serial_log_tail"]
    log_dir: Path = harness["LOG_DIR"]
    log_dir.mkdir(parents=True, exist_ok=True)

    server, port = start_repository_server(repository)
    try:
        stage_log = log_dir / f"aura-{args.arch}-apt-kernel-update-stage.log"
        vars_template = firmware_vars(args.arch, args.secure_boot)
        child = spawn_qemu(
            args.arch,
            disk,
            vars_template,
            iso=None,
            log_path=stage_log,
            timeout=480,
            secure_boot=args.secure_boot,
        )
        try:
            login(child)
            deb_arch = {"x86_64": "amd64", "aarch64": "arm64", "riscv64": "riscv64"}[
                args.arch
            ]
            update_script = f"""set -eu
export DEBIAN_FRONTEND=noninteractive
repo_url='http://10.0.2.2:{port}'
backup=/run/aura-kernel-update-apt-backup
mkdir -p "$backup"
restore_sources() {{
  for saved in "$backup"/*; do
    [ -f "$saved" ] || continue
    mv "$saved" "/etc/apt/sources.list.d/$(basename "$saved")"
  done
  if [ -f "$backup/sources.list" ]; then
    mv "$backup/sources.list" /etc/apt/sources.list
  fi
  rm -rf "$backup"
}}
trap restore_sources EXIT HUP INT TERM
if [ -f /etc/apt/sources.list ]; then
  mv /etc/apt/sources.list "$backup/sources.list"
fi
for source in /etc/apt/sources.list.d/*.list /etc/apt/sources.list.d/*.sources; do
  [ -f "$source" ] || continue
  mv "$source" "$backup/$(basename "$source")"
done
printf '%s' {shlex.quote(trust_key_b64)} | base64 --decode > /usr/share/keyrings/aura-kernel-update-test.gpg
chmod 0644 /usr/share/keyrings/aura-kernel-update-test.gpg
printf 'deb [arch={deb_arch} signed-by=/usr/share/keyrings/aura-kernel-update-test.gpg] %s stable main\\n' "$repo_url" > /etc/apt/sources.list.d/aura-kernel-update-test.list
apt-get update -o Acquire::AllowInsecureRepositories=false -o APT::Get::AllowUnauthenticated=false
apt-get upgrade --yes --with-new-pkgs
old_version="$(cat /var/lib/aura-kernel/known-good)"
new_version="$(cat /usr/share/aura-kernel/current-version)"
test -n "$old_version" && test -n "$new_version"
test "$new_version" = {shlex.quote(candidate_release)}
test "$new_version" != "$old_version"
test "$(cat /var/lib/aura-kernel/pending)" = "$new_version"
test -s "/boot/vmlinuz-aura-$new_version"
dpkg-query -W "aura-kernel-image-$new_version" >/dev/null
test "$(dpkg-query -W -f='${{Version}}' aura-kernel)" = {shlex.quote(candidate_package_version)}
if [ "{args.arch}" != riscv64 ]; then
  test -s "/boot/aura-initramfs-$new_version.cpio.gz"
fi
rm -f /etc/apt/sources.list.d/aura-kernel-update-test.list
restore_sources
trap - EXIT HUP INT TERM
echo "AURA_KERNEL_APT_UPDATE_STAGED old=$old_version new=$new_version"
"""
            run_sudo_script(
                child,
                update_script,
                "AURA_KERNEL_APT_UPDATE_STAGED",
                timeout=900,
            )
            if args.failure_injection:
                if args.secure_boot:
                    # Keep the candidate in the current slot, but install a validly
                    # signed test menu whose current entry requests a nonexistent
                    # root UUID. The fallback entry remains byte-for-byte unchanged.
                    menu_payload, signature_payload = signed_failure_menu(args.arch, log_dir)
                    write_guest_base64_file(
                        child, "/boot/grub/aura-grub.cfg.new", menu_payload
                    )
                    write_guest_base64_file(
                        child, "/boot/grub/aura-grub.cfg.sig.new", signature_payload
                    )
                    failure_script = f"""set -eu
candidate={shlex.quote(candidate_release)}
old="$(cat /var/lib/aura-kernel/known-good)"
test -n "$old" && test "$old" != "$candidate"
test "$(cat /var/lib/aura-kernel/pending)" = "$candidate"
test -s /boot/vmlinuz-aura-current
test -s /boot/vmlinuz-aura-current.sig
test -s /boot/aura-initramfs-current.cpio.gz
test -s /boot/aura-initramfs-current.cpio.gz.sig
test -s /boot/vmlinuz-aura-fallback
test -s /boot/vmlinuz-aura-fallback.sig
test -s /boot/aura-initramfs-fallback.cpio.gz
test -s /boot/aura-initramfs-fallback.cpio.gz.sig
gpgv --keyring /usr/share/aura-kernel/trust/grub-trusted-key.gpg /boot/vmlinuz-aura-current.sig /boot/vmlinuz-aura-current >/dev/null
gpgv --keyring /usr/share/aura-kernel/trust/grub-trusted-key.gpg /boot/aura-initramfs-current.cpio.gz.sig /boot/aura-initramfs-current.cpio.gz >/dev/null
gpgv --keyring /usr/share/aura-kernel/trust/grub-trusted-key.gpg /boot/vmlinuz-aura-fallback.sig /boot/vmlinuz-aura-fallback >/dev/null
gpgv --keyring /usr/share/aura-kernel/trust/grub-trusted-key.gpg /boot/aura-initramfs-fallback.cpio.gz.sig /boot/aura-initramfs-fallback.cpio.gz >/dev/null
test -s /boot/grub/aura-grub.cfg.new
test -s /boot/grub/aura-grub.cfg.sig.new
gpgv --keyring /usr/share/aura-kernel/trust/grub-trusted-key.gpg /boot/grub/aura-grub.cfg.sig.new /boot/grub/aura-grub.cfg.new >/dev/null
grep -Fq 'set timeout=120' /boot/grub/aura-grub.cfg.new
grep -Fq 'root=UUID=00000000-0000-4000-8000-000000000000' /boot/grub/aura-grub.cfg.new
mv -f /boot/grub/aura-grub.cfg.new /boot/grub/aura-grub.cfg
mv -f /boot/grub/aura-grub.cfg.sig.new /boot/grub/aura-grub.cfg.sig
grep -Fq 'set timeout=120' /boot/grub/aura-grub.cfg
grep -Fq 'root=UUID=00000000-0000-4000-8000-000000000000' /boot/grub/aura-grub.cfg
sync
if [ -e /boot/grub/grubenv ]; then
  sha256sum /boot/grub/grubenv | awk '{{print $1}}'
else
  printf 'absent\\n'
fi > /var/lib/aura-kernel/secureboot-grubenv-before
chmod 0600 /var/lib/aura-kernel/secureboot-grubenv-before
echo AURA_KERNEL_SECUREBOOT_FAILURE_MENU_STAGED
"""
                    marker = "AURA_KERNEL_SECUREBOOT_FAILURE_MENU_STAGED"
                else:
                    # The one-shot candidate entry is still queued by package
                    # activation. Give only that entry an invalid root UUID;
                    # the saved GRUB default remains the known-good kernel.
                    failure_script = f"""set -eu
source_candidate={shlex.quote(candidate_release)}
old="$(cat /var/lib/aura-kernel/known-good)"
test -n "$old" && test "$old" != "$source_candidate"
test "$(cat /var/lib/aura-kernel/pending)" = "$source_candidate"
# Reuse the real APT-installed kernel payload but stage it under a temporary
# release identity. This follows the already-proven installed rollback path.
candidate="$source_candidate-rollback-test"
source_config="/usr/share/aura-kernel/$source_candidate.conf"
test -s "$source_config"
arch="$(sed -n 's/^AURA_KERNEL_ARCH=//p' "$source_config")"
mode="$(sed -n 's/^AURA_INITRAMFS_MODE=//p' "$source_config")"
modules="$(sed -n 's/^AURA_KERNEL_MODULES=//p' "$source_config")"
test -n "$arch" && test -n "$mode" && test -n "$modules"
cp "/boot/vmlinuz-aura-$source_candidate" "/boot/vmlinuz-aura-$candidate"
if [ "$mode" = external ]; then
  cp "/boot/aura-initramfs-$source_candidate.cpio.gz" "/boot/aura-initramfs-$candidate.cpio.gz"
fi
printf 'AURA_KERNEL_ARCH=%s\\nAURA_INITRAMFS_MODE=%s\\nAURA_KERNEL_MODULES=%s\\n' \\
  "$arch" "$mode" "$modules" > "/usr/share/aura-kernel/$candidate.conf"
printf '%s\\n' "$candidate" > /usr/share/aura-kernel/current-version
/usr/lib/aura-kernel/activate-kernel
root_uuid="$(findmnt -n -o UUID /)"
bad_uuid=00000000-0000-4000-8000-000000000000
test "$root_uuid" != "$bad_uuid"
sed -i "/menuentry 'Aura OS ($candidate)' --id 'aura-$candidate' {{/,/^}}/ s/root=UUID=$root_uuid/root=UUID=$bad_uuid/" /boot/grub/grub.cfg
grep -A 6 -F "menuentry 'Aura OS ($candidate)' --id 'aura-$candidate' {{" /boot/grub/grub.cfg | grep -F "root=UUID=$bad_uuid" >/dev/null
grub_state="$(grub-editenv /boot/grub/grubenv list)"
printf '%s\\n' "$grub_state" | grep -Fx "saved_entry=aura-$old" >/dev/null
printf '%s\\n' "$grub_state" | grep -Fx "next_entry=aura-$candidate" >/dev/null
cmp -s "/boot/vmlinuz-aura-$candidate" "/boot/vmlinuz-aura-$source_candidate"
echo AURA_KERNEL_APT_CANDIDATE_FAILURE_INJECTED
"""
                    marker = "AURA_KERNEL_APT_CANDIDATE_FAILURE_INJECTED"
                run_sudo_script(child, failure_script, marker, timeout=90)
            child.sendline(
                "sudo -S -p 'AURA_KERNEL_UPDATE_REBOOT_PASSWORD:' systemctl reboot"
            )
            child.expect("AURA_KERNEL_UPDATE_REBOOT_PASSWORD:", timeout=30)
            child.sendline(PASSWORD)
            child.expect(pexpect.EOF, timeout=180)
            child.close()
            if child.exitstatus not in (0, None):
                raise RuntimeError(
                    f"{args.arch} QEMU did not stop after the staged kernel update; see {stage_log}"
                )
        except Exception:
            if child.logfile:
                child.logfile.flush()
            child.close(force=True)
            report_serial_log_tail(stage_log)
            raise
        finally:
            if child.logfile:
                child.logfile.close()

        if args.failure_injection:
            if args.secure_boot:
                # Boot the validly signed candidate through the real installed
                # GRUB menu and prove its root lookup fails. After a reset, inject
                # Down, Down, Enter to choose the signed fallback menu entry.
                failure_log = log_dir / f"aura-{args.arch}-secureboot-grub-menu-recovery.log"
                monitor_socket = Path(os.environ.get("RUNNER_TEMP", "/tmp")) / f"aura-{args.arch}-{os.getpid()}.monitor"
                monitor_socket.unlink(missing_ok=True)
                failed_child = spawn_qemu(
                    args.arch,
                    disk,
                    vars_template,
                    iso=None,
                    log_path=failure_log,
                    timeout=480,
                    secure_boot=True,
                    monitor_socket=monitor_socket,
                )
                monitor = None
                try:
                    monitor = QemuMonitor(monitor_socket)
                    # The signed test menu defaults to the deliberately broken
                    # current entry. Let GRUB's timeout select it automatically;
                    # sending Enter here can race slow OVMF/AAVMF startup.
                    failed_boot_result = failed_child.expect(
                        [
                            "ERROR: no ext4 block device matched root=UUID after 10 seconds",
                            "aura-os login:",
                            "Kernel panic",
                            pexpect.EOF,
                        ],
                        timeout=240,
                    )
                    if failed_boot_result != 0:
                        reasons = {
                            1: "unexpectedly reached the login prompt",
                            2: "panicked instead of reporting the invalid root UUID",
                            3: "exited before reporting the invalid root UUID",
                        }
                        if failed_boot_result == 1:
                            # Preserve the unexpected successful boot as evidence.
                            # The serial log now records the exact kernel command
                            # line, mounted root UUID, signed menu contents and EFI
                            # boot entries so we can distinguish a stale menu from
                            # a firmware boot-path bypass.
                            failed_child.sendline(USERNAME)
                            failed_child.expect(r"Password:\s*", timeout=60)
                            failed_child.sendline(PASSWORD)
                            failed_child.expect(r"[$#] ", timeout=90)
                            diagnostic_script = """set -eu
echo AURA_SECUREBOOT_UNEXPECTED_LOGIN_DIAGNOSTICS_BEGIN
echo "--- running kernel ---"
uname -a
echo "--- actual kernel command line ---"
cat /proc/cmdline
echo "--- mounted root filesystem ---"
findmnt -n -o SOURCE,FSTYPE,UUID /
echo "--- installed signed GRUB menu ---"
sed -n '1,180p' /boot/grub/aura-grub.cfg
echo "--- installed menu signature ---"
gpgv --keyring /usr/share/aura-kernel/trust/grub-trusted-key.gpg /boot/grub/aura-grub.cfg.sig /boot/grub/aura-grub.cfg
echo "--- expected failure argument ---"
grep -F 'root=UUID=00000000-0000-4000-8000-000000000000' /boot/grub/aura-grub.cfg || true
echo "--- EFI boot entries ---"
if command -v efibootmgr >/dev/null 2>&1; then efibootmgr -v || true; else echo efibootmgr-unavailable; fi
echo "--- EFI loader files ---"
find /boot/efi/EFI -maxdepth 3 -type f -printf '%p\\n' 2>/dev/null | sort || true
echo AURA_SECUREBOOT_UNEXPECTED_LOGIN_DIAGNOSTICS_END
"""
                            run_sudo_script(
                                failed_child,
                                diagnostic_script,
                                "AURA_SECUREBOOT_UNEXPECTED_LOGIN_DIAGNOSTICS_END",
                                timeout=60,
                            )
                        raise RuntimeError(
                            f"{args.arch} Secure Boot failure injection "
                            f"{reasons[failed_boot_result]}; diagnostic guest state "
                            f"was captured in {failure_log}"
                        )
                    # The deliberately invalid root UUID makes the initramfs
                    # terminate. With QEMU's -no-reboot policy, some firmware
                    # targets exit the VM instead of remaining available for a
                    # monitor reset. Always start a clean guest process for the
                    # fallback selection; this also avoids sending keys to a
                    # dead monitor after an initramfs panic.
                    monitor.close()
                    monitor = None
                    if failed_child.isalive():
                        failed_child.close(force=True)
                    if failed_child.logfile:
                        failed_child.logfile.close()
                    fallback_log = log_dir / f"aura-{args.arch}-secureboot-grub-fallback.log"
                    fallback_monitor_socket = (
                        Path(os.environ.get("RUNNER_TEMP", "/tmp"))
                        / f"aura-{args.arch}-{os.getpid()}-fallback.monitor"
                    )
                    fallback_monitor_socket.unlink(missing_ok=True)
                    failed_child = spawn_qemu(
                        args.arch,
                        disk,
                        vars_template,
                        iso=None,
                        log_path=fallback_log,
                        timeout=480,
                        secure_boot=True,
                        monitor_socket=fallback_monitor_socket,
                    )
                    monitor = QemuMonitor(fallback_monitor_socket)
                    # Give AAVMF time to enumerate the USB keyboard and reach
                    # the signed GRUB menu. Its 120-second timeout leaves ample
                    # time to navigate even on a slow TCG runner.
                    time.sleep(60)
                    monitor.command("sendkey down")
                    time.sleep(0.25)
                    monitor.command("sendkey down")
                    time.sleep(0.25)
                    monitor.command("sendkey ret")
                    login(failed_child)
                    verify_script = f"""set -eu
candidate={shlex.quote(candidate_release)}
old="$(cat /var/lib/aura-kernel/known-good)"
test -n "$old" && test "$old" != "$candidate"
test "$(uname -r)" = "$old"
test ! -e /var/lib/aura-kernel/pending
test "$(cat /usr/share/aura-kernel/current-version)" = "$candidate"
cmp -s /boot/vmlinuz-aura-current "/boot/vmlinuz-aura-$old"
cmp -s /boot/vmlinuz-aura-current.sig "/boot/vmlinuz-aura-$old.sig"
cmp -s /boot/aura-initramfs-current.cpio.gz "/boot/aura-initramfs-$old.cpio.gz"
cmp -s /boot/aura-initramfs-current.cpio.gz.sig "/boot/aura-initramfs-$old.cpio.gz.sig"
gpgv --keyring /usr/share/aura-kernel/trust/grub-trusted-key.gpg /boot/grub/aura-grub.cfg.sig /boot/grub/aura-grub.cfg >/dev/null
gpgv --keyring /usr/share/aura-kernel/trust/grub-trusted-key.gpg /boot/vmlinuz-aura-current.sig /boot/vmlinuz-aura-current >/dev/null
gpgv --keyring /usr/share/aura-kernel/trust/grub-trusted-key.gpg /boot/aura-initramfs-current.cpio.gz.sig /boot/aura-initramfs-current.cpio.gz >/dev/null
before="$(cat /var/lib/aura-kernel/secureboot-grubenv-before)"
if [ -e /boot/grub/grubenv ]; then
  after="$(sha256sum /boot/grub/grubenv | awk '{{print $1}}')"
else
  after=absent
fi
test "$before" = "$after"
echo "AURA_KERNEL_SECUREBOOT_GRUB_MENU_FALLBACK_CONFIRMED running=$(uname -r) known_good=$old candidate=$candidate"
"""
                    run_sudo_script(
                        failed_child,
                        verify_script,
                        "AURA_KERNEL_SECUREBOOT_GRUB_MENU_FALLBACK_CONFIRMED",
                        timeout=120,
                    )
                    failed_child.sendline(
                        "sudo -S -p 'AURA_KERNEL_UPDATE_POWER_OFF_PASSWORD:' poweroff --force --force"
                    )
                    failed_child.expect("AURA_KERNEL_UPDATE_POWER_OFF_PASSWORD:", timeout=30)
                    failed_child.sendline(PASSWORD)
                    failed_child.expect(pexpect.EOF, timeout=120)
                    failed_child.close()
                    if failed_child.exitstatus not in (0, None):
                        raise RuntimeError(
                            f"{args.arch} Secure Boot fallback QEMU did not power off; "
                            f"see {failure_log}"
                        )
                except Exception:
                    if failed_child.logfile:
                        failed_child.logfile.flush()
                    failed_child.close(force=True)
                    report_serial_log_tail(failure_log)
                    raise
                finally:
                    if monitor is not None:
                        monitor.close()
                    if failed_child.logfile:
                        failed_child.logfile.close()

                print(
                    f"Aura {args.arch}: candidate boot failure was observed under "
                    "firmware Secure Boot; the actual GRUB fallback menu entry was "
                    "selected with keyboard input and confirmed the known-good kernel."
                )
                return 0

            if not args.secure_boot:
                failed_log = log_dir / f"aura-{args.arch}-apt-kernel-rollback-failed.log"
                failed_child = spawn_qemu(
                    args.arch,
                    disk,
                    vars_template,
                    iso=None,
                    log_path=failed_log,
                    timeout=240,
                    secure_boot=False,
                )
                try:
                    failed_result = failed_child.expect(
                        [
                            "ERROR: no ext4 block device matched root=UUID after 10 seconds",
                            "aura-os login:",
                            "Kernel panic",
                            pexpect.EOF,
                        ],
                        timeout=220,
                    )
                    if failed_result == 0:
                        # The failed initramfs stopped at the expected root lookup error.
                        # A fresh QEMU process below must then boot the saved known-good slot.
                        failed_child.close(force=True)
                    elif failed_result == 1:
                        # Some firmware/GRUB configurations immediately continue to the
                        # saved known-good slot after the one-shot candidate fails. Prove
                        # that the login prompt belongs to that known-good kernel.
                        failed_child.sendline(USERNAME)
                        failed_child.expect(r"Password:\s*", timeout=60)
                        failed_child.sendline(PASSWORD)
                        failed_child.expect(r"[$#] ", timeout=90)
                        run_sudo_script(
                            failed_child,
                            """set -eu
known_good="$(cat /var/lib/aura-kernel/known-good)"
test -n "$known_good"
test "$(uname -r)" = "$known_good"
test ! -e /var/lib/aura-kernel/pending
echo AURA_KERNEL_APT_AUTOMATIC_FALLBACK_CONFIRMED
""",
                            "AURA_KERNEL_APT_AUTOMATIC_FALLBACK_CONFIRMED",
                            timeout=60,
                        )
                        failed_child.sendline(
                            "sudo -S -p 'AURA_KERNEL_UPDATE_POWEROFF_PASSWORD:' poweroff --force --force"
                        )
                        failed_child.expect("AURA_KERNEL_UPDATE_POWEROFF_PASSWORD:", timeout=30)
                        failed_child.sendline(PASSWORD)
                        failed_child.expect(pexpect.EOF, timeout=120)
                        failed_child.close()
                        if failed_child.exitstatus not in (0, None):
                            raise RuntimeError(
                                f"{args.arch} QEMU did not power off after automatic rollback; "
                                f"see {failed_log}"
                            )
                    else:
                        raise RuntimeError(
                            f"{args.arch} deliberately broken candidate did not fail "
                            f"through the expected root-UUID path or recover to login "
                            f"(result {failed_result}); see {failed_log}"
                        )
                except Exception:
                    if failed_child.logfile:
                        failed_child.logfile.flush()
                    failed_child.close(force=True)
                    report_serial_log_tail(failed_log)
                    raise
                finally:
                    if failed_child.logfile:
                        failed_child.logfile.close()

            fallback_log = log_dir / f"aura-{args.arch}-apt-kernel-rollback-fallback.log"
            fallback_child = spawn_qemu(
                args.arch,
                disk,
                vars_template,
                iso=None,
                log_path=fallback_log,
                timeout=480,
                secure_boot=args.secure_boot,
            )
            try:
                login(fallback_child)
                verify_script = f"""set -eu
candidate={shlex.quote(candidate_release)}
old="$(cat /var/lib/aura-kernel/known-good)"
test -n "$old" && test "$old" != "$candidate"
test "$(uname -r)" = "$old"
test ! -e /var/lib/aura-kernel/pending
test -s "/boot/vmlinuz-aura-$candidate"
dpkg-query -W "aura-kernel-image-$candidate" >/dev/null
test "$(dpkg-query -W -f='${{Version}}' aura-kernel)" = {shlex.quote(candidate_package_version)}
if [ "{int(args.secure_boot)}" = 1 ]; then
  test "$(cat /usr/share/aura-kernel/current-version)" = "$candidate"
  cmp -s /boot/vmlinuz-aura-current "/boot/vmlinuz-aura-$old"
  cmp -s /boot/vmlinuz-aura-current.sig "/boot/vmlinuz-aura-$old.sig"
  cmp -s /boot/aura-initramfs-current.cpio.gz "/boot/aura-initramfs-$old.cpio.gz"
  cmp -s /boot/aura-initramfs-current.cpio.gz.sig "/boot/aura-initramfs-$old.cpio.gz.sig"
  gpgv --keyring /usr/share/aura-kernel/trust/grub-trusted-key.gpg /boot/vmlinuz-aura-current.sig /boot/vmlinuz-aura-current >/dev/null
  gpgv --keyring /usr/share/aura-kernel/trust/grub-trusted-key.gpg /boot/aura-initramfs-current.cpio.gz.sig /boot/aura-initramfs-current.cpio.gz >/dev/null
else
  rollback_candidate="$candidate-rollback-test"
  test "$(cat /usr/share/aura-kernel/current-version)" = "$rollback_candidate"
  test -s "/boot/vmlinuz-aura-$rollback_candidate"
  cmp -s "/boot/vmlinuz-aura-$rollback_candidate" "/boot/vmlinuz-aura-$candidate"
  grub_state="$(grub-editenv /boot/grub/grubenv list)"
  printf '%s\\n' "$grub_state" | grep -Fx "saved_entry=aura-$old" >/dev/null
  next_entry="$(printf '%s\\n' "$grub_state" | sed -n 's/^next_entry=//p')"
  if [ -n "$next_entry" ]; then
    echo "GRUB did not consume the failed one-shot candidate entry" >&2
    exit 1
  fi
  rm -f "/boot/vmlinuz-aura-$rollback_candidate" \\
    "/boot/aura-initramfs-$rollback_candidate.cpio.gz" \\
    "/usr/share/aura-kernel/$rollback_candidate.conf"
  printf '%s\\n' "$candidate" > /usr/share/aura-kernel/current-version
  /usr/lib/aura-kernel/update-grub-menu
  test "$(cat /usr/share/aura-kernel/current-version)" = "$candidate"
fi
echo "AURA_KERNEL_APT_ROLLBACK_CONFIRMED running=$(uname -r) known_good=$old candidate=$candidate"
"""
                run_sudo_script(
                    fallback_child,
                    verify_script,
                    "AURA_KERNEL_APT_ROLLBACK_CONFIRMED",
                    timeout=120,
                )
                fallback_child.sendline(
                    "sudo -S -p 'AURA_KERNEL_UPDATE_POWER_OFF_PASSWORD:' poweroff --force --force"
                )
                fallback_child.expect("AURA_KERNEL_UPDATE_POWER_OFF_PASSWORD:", timeout=30)
                fallback_child.sendline(PASSWORD)
                fallback_child.expect(pexpect.EOF, timeout=120)
                fallback_child.close()
                if fallback_child.exitstatus not in (0, None):
                    raise RuntimeError(
                        f"{args.arch} fallback QEMU did not shut down after rollback confirmation; "
                        f"see {fallback_log}"
                    )
            except Exception:
                if fallback_child.logfile:
                    fallback_child.logfile.flush()
                fallback_child.close(force=True)
                report_serial_log_tail(fallback_log)
                raise
            finally:
                if fallback_child.logfile:
                    fallback_child.logfile.close()

            print(
                f"Aura {args.arch}: signed APT candidate {candidate_release} was not promoted; "
                "the previously confirmed kernel booted and recovery state was checked."
            )
            return 0

        boot_log = log_dir / f"aura-{args.arch}-apt-kernel-update-boot.log"
        boot_child = spawn_qemu(
            args.arch,
            disk,
            vars_template,
            iso=None,
            log_path=boot_log,
            timeout=480,
            secure_boot=args.secure_boot,
        )
        try:
            login(boot_child)
            verify_script = f"""set -eu
candidate={shlex.quote(candidate_release)}
test "$(uname -r)" = "$candidate"
test "$(cat /usr/share/aura-kernel/current-version)" = "$candidate"
test "$(cat /var/lib/aura-kernel/known-good)" = "$candidate"
test ! -e /var/lib/aura-kernel/pending
test -s "/boot/vmlinuz-aura-$candidate"
dpkg-query -W "aura-kernel-image-$candidate" >/dev/null
test "$(dpkg-query -W -f='${{Version}}' aura-kernel)" = {shlex.quote(candidate_package_version)}
echo "AURA_KERNEL_APT_UPDATE_BOOT_CONFIRMED kernel=$(uname -r)"
"""
            run_sudo_script(
                boot_child,
                verify_script,
                "AURA_KERNEL_APT_UPDATE_BOOT_CONFIRMED",
                timeout=90,
            )
            boot_child.sendline(
                "sudo -S -p 'AURA_KERNEL_UPDATE_POWER_OFF_PASSWORD:' poweroff --force --force"
            )
            boot_child.expect("AURA_KERNEL_UPDATE_POWER_OFF_PASSWORD:", timeout=30)
            boot_child.sendline(PASSWORD)
            boot_child.expect(pexpect.EOF, timeout=120)
            boot_child.close()
            if boot_child.exitstatus not in (0, None):
                raise RuntimeError(
                    f"{args.arch} QEMU did not shut down after confirming the updated kernel; "
                    f"see {boot_log}"
                )
        except Exception:
            if boot_child.logfile:
                boot_child.logfile.flush()
            boot_child.close(force=True)
            report_serial_log_tail(boot_log)
            raise
        finally:
            if boot_child.logfile:
                boot_child.logfile.close()
    finally:
        server.shutdown()
        server.server_close()

    print(
        f"Aura {args.arch}: signed apt-get update/upgrade installed "
        f"{candidate_release} and the first boot confirmed it."
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, RuntimeError, pexpect.ExceptionPexpect, subprocess.CalledProcessError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        raise SystemExit(1)
