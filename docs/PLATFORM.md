# Platform and UX policy

ODJI SD Builder is a host-side tool. Its core and plugin build logic must stay
independent of the host OS, while device-specific OS integration belongs in
small adapters.

## Support tiers

| Tier | Platform | Intended scope |
|---|---|---|
| 1 | Linux x86_64/arm64 | Full build, verification, image/SD writing and device probes |
| 1 | macOS arm64/x64 | Build, verification, image writing; device probes via `adb`/USB adapters |
| 1/2 | Windows 10/11 x64 | Native build/verification/image path; WSL2 is an acceptable fallback for external filesystem tools until native parity is complete |
| 3 | Android/Termux | Best-effort payload build; companion/ADB workflows later. Not a primary build host |

Android is not a primary build host because raw SD-card writes require
privileged block-device access and loop-mounting or external filesystem tools
are unreliable without root. Android is more useful later as a companion for
USB/ADB device operations.

## Rules

- No POSIX shell or Linux-only path assumptions in host Python code. Run host
  processes with argument lists, not `shell=True`.
- Use `pathlib` and cross-platform temp/atomic/locking helpers.
- Keep device probing (`adb`, USB sysfs/PowerShell/CoreFoundation) behind
  `DeviceProbe`/platform adapters; build and unit tests must not require them.
- Keep external tools (`zig`, ext4 tools, `adb`, `pyusb`) discoverable through
  a capability check (`odji-sd-builder doctor`) and allow explicit
  paths/overrides.
- `build` must not require root or write to a physical device. Writing an image
  to an SD card is a separate, explicit operation.
- Do not bundle proprietary firmware or GPL host binaries in this repository.
  Attribution/licensing for any optional external tool is documented where it
  is used.
- Every CLI workflow must support `--json` output so a future thin UI can wrap
  the same core without duplicating logic.

## UX direction

The CLI is the primary interface. Invest in a deterministic, scriptable flow:

`doctor` → `list-profiles` → `validate-stock` → `plan` → `build` → `verify`

A graphical UI is intentionally deferred until the core/profile/device
validation is stable. If added later, prefer a thin local web UI served by the
CLI (or a small native wrapper) over embedding business logic in the UI.
