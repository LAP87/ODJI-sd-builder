"""Fail-closed stock validation for the Goggles 2 (e3t_zv900) scaffold."""
from __future__ import annotations

from pathlib import Path, PurePosixPath
from typing import Any

from ...core.artifacts import sha256_file
from ...core.overlay import OverlayError, validate_custom_os_profile
from ...core.plugin_api import StockValidationError
from ...profile import Profile


def _safe_relative(path: str) -> Path:
    rel = PurePosixPath(path)
    if rel.is_absolute() or ".." in rel.parts or not rel.parts:
        raise StockValidationError(f"unsafe stock path in profile: {path!r}")
    return Path(*rel.parts)


def _parse_prop(path: Path, wanted: str) -> str | None:
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        if key.strip() == wanted:
            return value.strip()
    return None


def validate_g2_stock(profile: Profile, stock_dir: Path) -> dict[str, Any]:
    """Verify the known G2 stock tree hashes and identity properties."""
    root = Path(stock_dir).expanduser().resolve()
    if not root.is_dir():
        raise StockValidationError(f"stock directory not found: {root}")

    if profile.data.get("custom_os") is not None:
        try:
            validate_custom_os_profile(profile.data["custom_os"])
        except OverlayError as exc:
            raise StockValidationError(str(exc)) from exc

    pins = profile.data.get("stock_files")
    if not isinstance(pins, dict) or not pins:
        raise StockValidationError(f"profile {profile.id} has no stock_files pins")

    verified: dict[str, str] = {}
    for rel_name, expected in sorted(pins.items()):
        if not isinstance(rel_name, str) or not isinstance(expected, str):
            raise StockValidationError("stock_files pins must map relative paths to sha256 strings")
        path = root / _safe_relative(rel_name)
        if not path.is_file():
            raise StockValidationError(f"required G2 stock file missing: {rel_name}")
        actual = sha256_file(path)
        if actual != expected:
            raise StockValidationError(
                f"SHA-256 mismatch for {rel_name}: got {actual}, expected {expected}"
            )
        verified[rel_name] = actual

    identities: dict[str, str] = {}
    for item in profile.data.get("identity_properties", []):
        if not isinstance(item, dict) or not {"path", "key", "value"} <= set(item):
            raise StockValidationError("malformed identity_properties entry")
        rel_name = item["path"]
        if rel_name not in pins:
            raise StockValidationError(f"identity file not pinned in stock_files: {rel_name}")
        path = root / _safe_relative(rel_name)
        actual = _parse_prop(path, item["key"])
        if actual != item["value"]:
            raise StockValidationError(
                f"{rel_name}: {item['key']} is {actual!r}, expected {item['value']!r}"
            )
        identities[item["key"]] = actual

    return {
        "verified": True,
        "profile": profile.id,
        "plugin": "g2",
        "status": profile.status,
        "stock_dir": str(root),
        "custom_os_configured": bool(profile.data.get("custom_os") is not None),
        "files_verified": len(verified),
        "identity": identities,
        "boot_modules": list(profile.data.get("boot_modules", [])),
        "kernel_image_size": profile.stock_hashes.get("kernel_image_size"),
        "build_incremental": profile.build_incremental,
        "module_build": profile.data.get("module_build"),
        "kernel_release": profile.kernel_release,
        "missing_for_ready": list(profile.data.get("blockers", [])),
    }
