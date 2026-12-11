# ADR 0024: Initial Aura Shell integration layer

- **Status:** Accepted for the first Aura Shell milestone; physical validation pending
- **Date:** 2026-12-11
- **Scope:** Shared user-session interaction on the optional labwc desktop for amd64, arm64, and riscv64

## Context

The optional desktop profile already uses labwc, Waybar, Wofi, and a small set
of shell-based Aura utilities. The current launcher, panel, settings, and
session startup paths are configured separately. Aura needs a consistent
entry point for desktop startup and common actions without duplicating
mature Wayland components or increasing the base/rescue image footprint.

The existing headless QEMU test proves that labwc can initialize with the
target architecture's userspace. It does not prove that a custom compositor,
full shell UI, GPU driver, input stack, or physical session is ready for
replacement.

## Decision

Introduce `aura-shell` as a standard-library-only, unprivileged session
controller above labwc:

- Centralize user-session setup: D-Bus activation environment, safe display
  profile restore, wallpaper, Waybar, PolicyKit agent, and PipeWire sockets.
- Provide one Aura command surface for fuzzy application search, Aura Settings,
  and a searchable power menu.
- Require explicit confirmation before suspend, restart, and shutdown. Treat
  closing/cancelling a menu as a no-op.
- Keep `aura-launcher` as a compatibility wrapper and preserve the existing
  keyboard shortcuts.
- Keep desktop packages optional; add no package dependency and do not change
  the headless/rescue rootfs.
- Keep labwc as compositor/window manager and Waybar/Wofi as underlying UI
  components for this milestone. Do not start a private compositor process.

## Security and failure handling

- The controller runs as the authenticated desktop user and must never require
  root or invoke sudo.
- Menu results are accepted only when they match a fixed allow-list; no menu
  output is evaluated by a shell.
- Power commands are fixed argument arrays passed directly to
  `subprocess.run`; no `shell=True` or user-provided command is supported.
- Disruptive power actions require a separate confirmation selection.
- Failure to start optional panel, wallpaper, PolicyKit, D-Bus activation, or
  audio helpers must not prevent the desktop login from continuing.
- The power application entry is installed only in the optional desktop
  profile; the small base installation remains unchanged.

## Validation

CI must run the shell unit tests, compile the Python entry point, validate the
installed desktop entry and Waybar/labwc bindings, build the optional desktop
rootfs for amd64/arm64/riscv64, and start labwc using the headless/pixman
backend.

This does not validate physical display, GPU acceleration, suspend/resume,
input, power-button behavior, audio hardware, or accessibility. These remain
release gates for the corresponding hardware.

## Revisit when

Revisit the decision after physical reference-device tests and user workflow
reviews. Consider a fully custom shell UI or compositor only when measured
product needs cannot be met by the existing Wayland components and the project
can maintain the additional security, accessibility, testing, and hardware
support burden.
