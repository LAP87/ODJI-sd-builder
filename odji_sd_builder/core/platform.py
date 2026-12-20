"""Host platform detection and lightweight tool capability checks."""
from __future__ import annotations

import os
import platform
import shutil
import sys
from importlib.util import find_spec
from pathlib import Path
from typing import Any

from ..profile import list_profiles
from ..plugins import describe_plugins


def host_platform() -> dict[str, Any]:
    system = platform.system()
    normalized = {
        "Linux": "linux",
        "Darwin": "macos",
        "Windows": "windows",
    }.get(system, system.lower() or "unknown")
    tier = 1 if normalized in {"linux", "macos"} else (2 if normalized == "windows" else 3)
    return {
        "system": system,
        "os": normalized,
        "release": platform.release(),
        "machine": platform.machine(),
        "python": platform.python_version(),
        "python_executable": sys.executable,
        "support_tier": tier,
    }


def find_tool(name: str, override: str | os.PathLike[str] | None = None) -> str | None:
    """Resolve an external host tool without invoking a shell."""
    if override:
        path = Path(override).expanduser()
        return str(path) if path.is_file() else None
    return shutil.which(name)


def _has_module(name: str) -> bool:
    return find_spec(name) is not None


def tool_report(options: dict[str, str] | None = None) -> dict[str, Any]:
    opts = options or {}
    zig = find_tool("zig", opts.get("zig") or os.environ.get("ZIG"))
    adb = find_tool("adb", opts.get("adb") or os.environ.get("ADB"))
    return {
        "python_ok": sys.version_info >= (3, 12),
        "pyelftools": _has_module("elftools"),
        "pyusb": _has_module("usb"),
        "zig": zig,
        "adb": adb,
        "mkfs_ext4": find_tool("mkfs.ext4"),
        "debugfs": find_tool("debugfs"),
        "tune2fs": find_tool("tune2fs"),
    }


def doctor_report(
    profiles_dir: Path,
    *,
    options: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Return a JSON-serialisable, device-free environment report."""
    host = host_platform()
    tools = tool_report(options)
    warnings: list[str] = []
    if not tools["python_ok"]:
        warnings.append("Python 3.12 or newer is required")
    if tools["zig"] is None:
        warnings.append("zig not found on PATH (needed for payload builds; use --zig or $ZIG)")
    if tools["adb"] is None:
        warnings.append("adb not found on PATH (needed for device operations)")
    if host["os"] == "windows" and tools["mkfs_ext4"] is None:
        warnings.append("ext4 host tools not found on PATH; use WSL2 or install e2fsprogs for image work")
    try:
        profiles = list_profiles(profiles_dir)
        profiles_error = None
        profile_list = [
            {
                "id": p.id,
                "family": p.family,
                "status": p.status,
                "plugin": p.plugin,
            }
            for p in profiles
        ]
    except Exception as exc:  # report, do not hide a broken profile directory
        profiles_error = str(exc)
        profile_list = []
        warnings.append(f"profiles error: {exc}")
    return {
        "host": host,
        "tools": tools,
        "plugins": describe_plugins(),
        "profiles": profile_list,
        "profiles_error": profiles_error,
        "warnings": warnings,
        "device_access": False,
    }
