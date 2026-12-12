"""Helpers for exercising the installed Secure Boot GRUB menu in QEMU."""

from __future__ import annotations

import socket
import time
from pathlib import Path


INVALID_ROOT_UUID = "00000000-0000-4000-8000-000000000000"


def rewrite_failure_menu(menu: str) -> str:
    """Make only the current entry fail root discovery and leave time to navigate."""
    timeout_line = "set timeout=5"
    if menu.count(timeout_line) != 1:
        raise ValueError("expected exactly one five-second GRUB menu timeout")
    menu = menu.replace(timeout_line, "set timeout=45", 1)

    entry_start = menu.find("menuentry 'Aura OS (current)'")
    if entry_start < 0:
        raise ValueError("signed GRUB menu has no current entry")
    entry_end = menu.find("\n}", entry_start)
    if entry_end < 0:
        raise ValueError("signed GRUB current entry is not terminated")
    current_entry = menu[entry_start:entry_end]
    probe_line = "    probe --set=root_uuid --fs-uuid ($root)"
    if current_entry.count(probe_line) != 1:
        raise ValueError("current entry does not contain the expected root UUID probe")
    root_argument = "root=UUID=$root_uuid"
    if current_entry.count(root_argument) != 1:
        raise ValueError("current entry does not contain exactly one root UUID kernel argument")
    # Change the actual linux command-line token. A GRUB variable assignment
    # after probe is not a reliable way to override a value expanded for a
    # menuentry body, so the failure must be explicit in the signed menu text.
    current_entry = current_entry.replace(
        root_argument,
        f"root=UUID={INVALID_ROOT_UUID}",
        1,
    )
    return menu[:entry_start] + current_entry + menu[entry_end:]


class QemuMonitor:
    """Keep one QEMU human-monitor connection for deterministic key injection."""

    def __init__(self, socket_path: Path, *, timeout: int = 60) -> None:
        self.socket_path = socket_path
        self.connection: socket.socket | None = None
        deadline = time.monotonic() + timeout
        while True:
            connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            connection.settimeout(10)
            try:
                connection.connect(str(socket_path))
            except OSError:
                connection.close()
                if time.monotonic() >= deadline:
                    raise RuntimeError(
                        f"could not connect to QEMU monitor socket: {socket_path}"
                    )
                time.sleep(0.25)
            else:
                self.connection = connection
                break
        self._read_prompt()

    def _read_prompt(self) -> bytes:
        if self.connection is None:
            raise RuntimeError("QEMU monitor is not connected")
        response = bytearray()
        while b"(qemu)" not in response:
            chunk = self.connection.recv(4096)
            if not chunk:
                raise RuntimeError("QEMU monitor disconnected")
            response.extend(chunk)
        return bytes(response)

    def command(self, command: str) -> bytes:
        if self.connection is None:
            raise RuntimeError("QEMU monitor is not connected")
        self.connection.sendall(command.encode("ascii") + b"\n")
        response = self._read_prompt()
        if b"unknown command" in response.lower():
            raise RuntimeError(f"QEMU monitor rejected command: {command}")
        return response

    def close(self) -> None:
        if self.connection is not None:
            self.connection.close()
            self.connection = None
        try:
            self.socket_path.unlink()
        except FileNotFoundError:
            pass
