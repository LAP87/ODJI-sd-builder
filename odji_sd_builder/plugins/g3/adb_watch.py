# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Second Sight contributors (adapted from earlynerd/second-sight).
# See ATTRIBUTION.md and THIRD_PARTY_NOTICES.md.
"""Passive USB ADB-enable watcher for DJI Goggles 3 (VID_2CA3 PID_0020).

Watches the host USB bus without opening or claiming any USB interface. When
stock goggles appear without an ADB interface (class 0xff / subclass 0x42),
runs `toolya adb --yes --no-telemetry` once, waits for ADB to appear, and then
steps aside. SD OS boots (serial matching G3SDADB/GS3ADB) are ignored.
"""

from __future__ import annotations

import datetime as dt
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import time


DEFAULT_IGNORE = "GS3ADB|G3SDADB"

_WINDOWS_PROBE_PS = r"""
$ErrorActionPreference = 'SilentlyContinue'
$pat = $env:G3WATCH_IGNORE
$devs = @(Get-PnpDevice -PresentOnly |
    Where-Object { $_.InstanceId -like 'USB\VID_2CA3&PID_0020*' })
$present = $false
$adb = $false
$ignored = $false
$serial = ''
foreach ($d in $devs) {
    $id = $d.InstanceId
    $nm = "$($d.Name) $($d.FriendlyName)"
    if ($pat -and (($id -match $pat) -or ($nm -match $pat))) { $ignored = $true }
    if ($id -notmatch '&MI_') {
        $present = $true
        $serial = ($id -split '\\')[-1]
        continue
    }
    $cid = (Get-PnpDeviceProperty -InstanceId $id `
        -Key DEVPKEY_Device_CompatibleIds).Data
    if ($cid -join ',' -match 'Class_ff&SubClass_42') { $adb = $true }
}
if ($present) { 'PRESENT' } else { 'ABSENT' }
if ($adb) { 'ADB' }
if ($ignored) { 'IGNORED' }
"SERIAL=$serial"
"""


def _log(msg: str) -> None:
    print(f"[{dt.datetime.now():%H:%M:%S}] {msg}", flush=True)


def find_toolya(explicit: Path | str | None = None) -> Path:
    if explicit:
        path = Path(explicit).expanduser().resolve()
        if not path.is_file():
            raise FileNotFoundError(f"Toolya executable not found: {path}")
        return path
    env_val = os.environ.get("TOOLYA")
    if env_val and Path(env_val).is_file():
        return Path(env_val).resolve()
    which = shutil.which("toolya")
    if which:
        return Path(which).resolve()
    raise FileNotFoundError(
        "toolya executable not found on PATH or $TOOLYA. Pass --toolya /path/to/toolya."
    )


def _probe_windows(ignore_pat: str) -> tuple[bool, bool, bool, str]:
    env = dict(os.environ, G3WATCH_IGNORE=ignore_pat or "")
    res = subprocess.run(
        [
            "powershell", "-NoProfile", "-NonInteractive",
            "-ExecutionPolicy", "Bypass", "-Command", _WINDOWS_PROBE_PS,
        ],
        capture_output=True, text=True, timeout=30, encoding="utf-8", errors="replace", env=env,
    )
    out = (res.stdout or "").upper()
    serial = ""
    for line in (res.stdout or "").splitlines():
        if line.upper().startswith("SERIAL="):
            serial = line.split("=", 1)[1].strip()
    return ("PRESENT" in out), ("ADB" in out), ("IGNORED" in out), serial


def _probe_linux(ignore_pat: str) -> tuple[bool, bool, bool, str]:
    present = False
    adb = False
    ignored = False
    serial = ""
    pat = re.compile(ignore_pat, re.IGNORECASE) if ignore_pat else None
    usb_root = Path("/sys/bus/usb/devices")
    if not usb_root.is_dir():
        return False, False, False, ""
    for dev in usb_root.iterdir():
        vid_f = dev / "idVendor"
        pid_f = dev / "idProduct"
        if not (vid_f.is_file() and pid_f.is_file()):
            continue
        if vid_f.read_text().strip().lower() != "2ca3" or pid_f.read_text().strip().lower() != "0020":
            continue
        present = True
        ser_f = dev / "serial"
        prod_f = dev / "product"
        serial = ser_f.read_text(errors="replace").strip() if ser_f.is_file() else ""
        prod = prod_f.read_text(errors="replace").strip() if prod_f.is_file() else ""
        if pat and (pat.search(serial) or pat.search(prod)):
            ignored = True
        for intf in dev.glob(f"{dev.name}:*"):
            cls_f = intf / "bInterfaceClass"
            sub_f = intf / "bInterfaceSubClass"
            if cls_f.is_file() and sub_f.is_file():
                if cls_f.read_text().strip().lower() == "ff" and sub_f.read_text().strip().lower() == "42":
                    adb = True
    return present, adb, ignored, serial


def probe_usb(ignore_pat: str = DEFAULT_IGNORE) -> tuple[bool, bool, bool, str]:
    """Return (present, adb_enabled, ignored_sd_os, serial) using read-only OS queries."""
    system = platform.system()
    if system == "Windows":
        return _probe_windows(ignore_pat)
    if system == "Linux":
        return _probe_linux(ignore_pat)
    raise NotImplementedError(
        f"Passive USB probing is implemented for Windows and Linux (current OS: {system}). "
        "On macOS, run `toolya adb --yes --no-telemetry` directly after reboot."
    )


def run_toolya_adb(exe: Path, *, telemetry: bool = False, timeout: float = 180.0) -> bool:
    cmd = [str(exe), "adb", "--yes"]
    if not telemetry:
        cmd.append("--no-telemetry")
    _log(f"running: {' '.join(cmd)}")
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace")
    except (subprocess.TimeoutExpired, OSError) as exc:
        _log(f"toolya failed: {exc}")
        return False
    for line in ((res.stdout or "") + "\n" + (res.stderr or "")).splitlines():
        if line.strip():
            _log(f"  toolya| {line}")
    return res.returncode == 0


def watch_loop(
    toolya: Path | None,
    *,
    interval: float = 2.0,
    settle: float = 4.0,
    enable_timeout: float = 60.0,
    toolya_timeout: float = 180.0,
    cooldown_initial: float = 15.0,
    cooldown_max: float = 180.0,
    ignore_pat: str = DEFAULT_IGNORE,
    telemetry: bool = False,
    once: bool = False,
    dry_run: bool = False,
) -> int:
    re.compile(ignore_pat, re.IGNORECASE)

    if once:
        present, adb, ignored, serial = probe_usb(ignore_pat)
        if present and ignored:
            _log(f"goggles present, serial {serial!r} matches --ignore ({ignore_pat!r}) — SD OS, skipped")
            return 0
        if present and adb:
            _log("goggles present, ADB interface live")
            return 0
        if present and not adb:
            _log("goggles present, ADB NOT enabled — would run toolya adb")
            return 2
        _log("goggles not on USB")
        return 0

    exe = find_toolya(toolya)
    _log(f"watching for Goggles 3 (VID_2CA3 PID_0020) — toolya: {exe}")
    _log(f"passive mode: OS queries only; SD OS serials matching {ignore_pat!r} are ignored")

    state = "unknown"
    cooldown = cooldown_initial
    last_probe = (False, False, False, "")
    miss = 0

    def on_adb() -> None:
        nonlocal state, cooldown
        if state != "adb":
            _log("ADB interface is live — handing off")
        state, cooldown = "adb", cooldown_initial

    try:
        while True:
            try:
                present, adb, ignored, serial = probe_usb(ignore_pat)
                last_probe = (present, adb, ignored, serial)
            except Exception as exc:
                _log(f"probe failed ({exc}) — keeping previous state")
                present, adb, ignored, serial = last_probe

            if present and ignored:
                if state != "ignored":
                    _log(f"goggles present, serial {serial!r} matches --ignore — SD OS, not touching")
                state = "ignored"
                time.sleep(interval)
                continue

            if adb and present:
                on_adb()
                time.sleep(interval)
                continue

            if not present:
                miss += 1
                if state != "absent" and miss >= 3:
                    _log("goggles detached (unplug or reboot) — waiting")
                    state = "absent"
                    cooldown = cooldown_initial
                time.sleep(interval)
                continue

            miss = 0
            if state in ("unknown", "absent"):
                state = "no_adb"
                _log(f"goggles detected without ADB — settling {settle:.0f}s before enable")
                time.sleep(settle)
                continue
            if state == "adb":
                _log("ADB interface vanished while goggles stayed attached — re-enabling")

            t0, wait_s = time.monotonic(), cooldown
            while time.monotonic() - t0 < wait_s:
                time.sleep(min(interval, wait_s - (time.monotonic() - t0)))

            if dry_run:
                _log("dry-run: would run toolya adb --yes" + ("" if telemetry else " --no-telemetry"))
                state = "no_adb"
                time.sleep(max(interval, cooldown))
                continue

            state = "no_adb"
            ok = run_toolya_adb(exe, telemetry=telemetry, timeout=toolya_timeout)
            deadline = time.monotonic() + enable_timeout
            while time.monotonic() < deadline:
                time.sleep(interval)
                try:
                    p2, adb2, _, _ = probe_usb(ignore_pat)
                except Exception:
                    continue
                if adb2 and p2:
                    ok = True
                    break
            if ok:
                on_adb()
            else:
                _log(f"enable did not bring up ADB — backing off {cooldown:.0f}s")
                cooldown = min(cooldown * 2, cooldown_max)
    except KeyboardInterrupt:
        print("", file=sys.stderr)
        return 0
