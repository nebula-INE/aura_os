#!/usr/bin/env python3
"""Persist and restore per-user Wayland output settings for Aura OS."""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

CONFIG_VERSION = 1
OUTPUT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
MODE_RE = re.compile(r"^(\d{2,5}x\d{2,5})@(\d+(?:\.\d+)?)Hz$")
MODE_LINE_RE = re.compile(
    r"^\s*(\d{2,5}x\d{2,5})\s+px,\s*"
    r"(\d+(?:\.\d+)?)\s+Hz(?:\s+\(([^)]*)\))?\s*$"
)
SCALE_RE = re.compile(r"^\s*Scale:\s*(\d+(?:\.\d+)?)\s*$")
TRANSFORM_RE = re.compile(r"^\s*Transform:\s*([A-Za-z0-9-]+)\s*$")
TRANSFORMS = {
    "normal", "90", "180", "270",
    "flipped", "flipped-90", "flipped-180", "flipped-270",
}


def config_path() -> Path:
    """Return the current user's private Aura display-profile path."""
    configured = os.environ.get("XDG_CONFIG_HOME", "")
    base = Path(configured).expanduser() if configured else Path.home() / ".config"
    if not base.is_absolute():
        base = Path.home() / ".config"
    return base / "aura" / "displays.json"


def _valid_profile(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    mode = value.get("mode")
    scale = value.get("scale")
    transform = value.get("transform")
    if not isinstance(mode, str) or not MODE_RE.fullmatch(mode):
        return None
    if isinstance(scale, bool) or not isinstance(scale, (int, float)):
        return None
    scale = float(scale)
    if not math.isfinite(scale) or not 0.5 <= scale <= 3.0:
        return None
    if not isinstance(transform, str) or transform not in TRANSFORMS:
        return None
    return {"mode": mode, "scale": scale, "transform": transform}


def load_profiles(path: Path | None = None) -> dict[str, dict[str, Any]]:
    """Load valid output profiles; damaged or unsafe files fail closed."""
    target = path or config_path()
    directory = target.parent
    if directory.is_symlink() or target.is_symlink():
        print("Aura Display: ignoring a symlinked settings path.", file=sys.stderr)
        return {}
    try:
        info = target.stat()
    except FileNotFoundError:
        return {}
    except OSError as exc:
        print(f"Aura Display: cannot inspect settings: {exc}", file=sys.stderr)
        return {}
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
        print("Aura Display: ignoring a non-regular or non-owned settings file.", file=sys.stderr)
        return {}
    if info.st_size > 65536:
        print("Aura Display: ignoring an oversized settings file.", file=sys.stderr)
        return {}
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        print(f"Aura Display: settings are damaged; defaults will be used ({exc}).", file=sys.stderr)
        return {}
    if not isinstance(payload, dict) or payload.get("version") != CONFIG_VERSION:
        print("Aura Display: unsupported settings version; defaults will be used.", file=sys.stderr)
        return {}
    raw_outputs = payload.get("outputs")
    if not isinstance(raw_outputs, dict):
        print("Aura Display: invalid output settings; defaults will be used.", file=sys.stderr)
        return {}
    result: dict[str, dict[str, Any]] = {}
    for name, value in raw_outputs.items():
        if not isinstance(name, str) or not OUTPUT_NAME_RE.fullmatch(name):
            continue
        profile = _valid_profile(value)
        if profile is not None:
            result[name] = profile
    return result


def write_profiles(
    profiles: dict[str, dict[str, Any]], path: Path | None = None
) -> None:
    """Atomically write a validated profile file with owner-only permissions."""
    target = path or config_path()
    directory = target.parent
    if directory.is_symlink():
        raise ValueError("refusing to write settings through a symlinked directory")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError("Aura settings directory is not a real directory")
    os.chmod(directory, 0o700)
    if target.is_symlink():
        raise ValueError("refusing to replace a symlinked display settings file")
    if target.exists():
        info = target.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            raise ValueError("refusing to replace a non-owned display settings file")

    validated: dict[str, dict[str, Any]] = {}
    for name, value in profiles.items():
        if not isinstance(name, str) or not OUTPUT_NAME_RE.fullmatch(name):
            continue
        profile = _valid_profile(value)
        if profile is not None:
            validated[name] = profile
    payload = {"version": CONFIG_VERSION, "outputs": validated}
    fd, temporary_name = tempfile.mkstemp(
        prefix=".displays.", suffix=".tmp", dir=directory
    )
    temporary = Path(temporary_name)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def _rate_text(value: str) -> str:
    try:
        normalized = format(Decimal(value).normalize(), "f")
    except InvalidOperation as exc:
        raise ValueError(f"invalid display refresh rate: {value}") from exc
    if "." in normalized:
        normalized = normalized.rstrip("0").rstrip(".")
    return normalized


def parse_outputs(text: str) -> dict[str, dict[str, Any]]:
    """Parse the stable, human-readable fields emitted by wlr-randr."""
    outputs: dict[str, dict[str, Any]] = {}
    active_name: str | None = None
    for line in text.splitlines():
        if line and not line[0].isspace():
            candidate = line.split(None, 1)[0]
            active_name = candidate if OUTPUT_NAME_RE.fullmatch(candidate) else None
            if active_name:
                outputs[active_name] = {
                    "enabled": False,
                    "mode": None,
                    "modes": [],
                    "scale": None,
                    "transform": None,
                }
            continue
        if not active_name:
            continue
        entry = outputs[active_name]
        stripped = line.strip()
        if stripped.startswith("Enabled:"):
            entry["enabled"] = stripped.partition(":")[2].strip().lower() == "yes"
            continue
        mode_match = MODE_LINE_RE.match(line)
        if mode_match:
            mode = f"{mode_match.group(1)}@{_rate_text(mode_match.group(2))}Hz"
            entry["modes"].append(mode)
            flags = mode_match.group(3) or ""
            if re.search(r"\bcurrent\b", flags):
                entry["mode"] = mode
            continue
        scale_match = SCALE_RE.match(line)
        if scale_match:
            entry["scale"] = float(scale_match.group(1))
            continue
        transform_match = TRANSFORM_RE.match(line)
        if transform_match:
            transform = transform_match.group(1)
            if transform in TRANSFORMS:
                entry["transform"] = transform
    return outputs


def _read_live_outputs() -> dict[str, dict[str, Any]]:
    result = subprocess.run(
        ["wlr-randr"], check=True, capture_output=True, text=True, timeout=10
    )
    return parse_outputs(result.stdout)


def save_output(name: str) -> dict[str, Any]:
    if not OUTPUT_NAME_RE.fullmatch(name):
        raise ValueError("invalid output name")
    outputs = _read_live_outputs()
    current = outputs.get(name)
    if not current or not current["enabled"]:
        raise ValueError(f"display output is not connected and enabled: {name}")
    profile = _valid_profile({
        "mode": current["mode"],
        "scale": current["scale"],
        "transform": current["transform"],
    })
    if profile is None:
        raise ValueError(f"could not read a complete display profile for {name}")
    profiles = load_profiles()
    profiles[name] = profile
    write_profiles(profiles)
    return profile


def restore_profiles(wait_seconds: float = 5.0) -> list[str]:
    profiles = load_profiles()
    if not profiles:
        return []
    if not shutil_which("wlr-randr"):
        print("Aura Display: wlr-randr is unavailable; saved settings were not applied.", file=sys.stderr)
        return []
    deadline = time.monotonic() + max(0.0, min(wait_seconds, 30.0))
    live: dict[str, dict[str, Any]] = {}
    while True:
        try:
            live = _read_live_outputs()
        except (OSError, subprocess.SubprocessError) as exc:
            print(f"Aura Display: could not query outputs: {exc}", file=sys.stderr)
            return []
        pending = [
            name for name in profiles
            if name not in live or not live[name]["enabled"]
        ]
        if not pending or time.monotonic() >= deadline:
            break
        time.sleep(min(0.25, max(0.0, deadline - time.monotonic())))

    restored: list[str] = []
    for name, profile in profiles.items():
        current = live.get(name)
        if not current or not current["enabled"]:
            print(f"Aura Display: saved output is not connected; skipping {name}.", file=sys.stderr)
            continue
        command = ["wlr-randr", "--output", name]
        if profile["mode"] in current["modes"]:
            command.extend(["--mode", profile["mode"]])
        else:
            print(
                f"Aura Display: saved mode is unavailable on {name}; keeping the current mode.",
                file=sys.stderr,
            )
        command.extend([
            "--scale", format(profile["scale"], ".6g"),
            "--transform", profile["transform"],
        ])
        try:
            subprocess.run(command, check=True, capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.SubprocessError) as exc:
            print(f"Aura Display: could not restore {name}: {exc}", file=sys.stderr)
            continue
        restored.append(name)
    return restored


def shutil_which(command: str) -> str | None:
    """Look up an executable using PATH without an extra runtime dependency."""
    for directory in os.environ.get("PATH", "").split(os.pathsep):
        candidate = Path(directory or ".") / command
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    save_parser = commands.add_parser("save", help="save the current settings for one output")
    save_parser.add_argument("output")
    restore_parser = commands.add_parser("restore", help="restore saved settings for connected outputs")
    restore_parser.add_argument("--wait", type=float, default=5.0)
    args = parser.parse_args(argv)
    try:
        if args.command == "save":
            profile = save_output(args.output)
            print(
                f"Aura Display: saved {args.output} "
                f"({profile['mode']}, scale {profile['scale']}, {profile['transform']})."
            )
        else:
            restored = restore_profiles(args.wait)
            if restored:
                print("Aura Display: restored " + ", ".join(restored))
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"Aura Display: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
