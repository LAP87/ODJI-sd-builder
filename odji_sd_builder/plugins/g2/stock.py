"""Fail-closed stock validation for Goggles 2 (e3t_zv900, build 19109)."""
from __future__ import annotations

from pathlib import Path, PurePosixPath
from typing import Any

from ...core.artifacts import sha256_file
from ...core.overlay import OverlayError, validate_custom_os_profile
from ...core.plugin_api import StockValidationError
from ...profile import Profile
from .constants import build_g2_profile
from .fdt import build_sd_dtb, extract_forwarded_bootargs, parse_fdt
from .kallsyms import decode_kallsyms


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


def _resolve_optional(
    stock_dir: Path,
    overrides: dict[str, Any],
    key: str,
    candidates: tuple[str, ...],
) -> Path | None:
    raw = overrides.get(key)
    if raw:
        path = Path(str(raw)).expanduser()
        if not path.is_absolute():
            path = stock_dir / path
        if not path.is_file():
            raise StockValidationError(f"G2 {key} override not found: {path}")
        return path
    for rel in candidates:
        candidate = stock_dir / rel
        if candidate.is_file():
            return candidate
    return None


def validate_g2_stock(
    profile: Profile,
    stock_dir: Path,
    overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Verify pinned G2 stock tree hashes, identity properties, and optional live dumps."""
    root = Path(stock_dir).expanduser().resolve()
    if not root.is_dir():
        raise StockValidationError(f"stock directory not found: {root}")
    opts = dict(overrides or {})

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

    # Optional deeper checks when live dumps / full UI/module trees are supplied.
    hashes = profile.stock_hashes
    warm_kernel_path = _resolve_optional(
        root, opts, "warm_kernel", ("kernel/warm-kernel.img", "warm-kernel.img")
    )
    stock_fdt_path = _resolve_optional(
        root, opts, "stock_fdt", ("fdt/stock.dtb", "stock.dtb", "stock_live.dtb")
    )

    build_profile = None
    if warm_kernel_path is not None or stock_fdt_path is not None:
        try:
            build_profile = build_g2_profile(profile)
        except ValueError as exc:
            raise StockValidationError(str(exc)) from exc

    kallsyms_verified = False
    warm_kernel_sha = None
    kallsyms_count = None
    if warm_kernel_path is not None:
        assert build_profile is not None
        warm_bytes = warm_kernel_path.read_bytes()
        try:
            symmap = decode_kallsyms(warm_bytes, build_profile)
        except ValueError as exc:
            raise StockValidationError(f"G2 warm kernel validation failed: {exc}") from exc
        warm_kernel_sha = sha256_file(warm_kernel_path)
        kallsyms_verified = True
        kallsyms_count = len(symmap.symbols)

    fdt_verified = False
    stock_fdt_sha = None
    stock_fdt_nodes = None
    if stock_fdt_path is not None:
        assert build_profile is not None
        fdt_bytes = stock_fdt_path.read_bytes()
        try:
            forwarded = extract_forwarded_bootargs(fdt_bytes)
            forwarded_keys = {tok.split("=", 1)[0] for tok in forwarded}
            missing_ba = [
                k for k in profile.data.get("required_bootargs", ()) if k not in forwarded_keys
            ]
            if missing_ba:
                raise ValueError(
                    "G2 stock FDT lacks required bootargs: " + ", ".join(missing_ba)
                )
            build_sd_dtb(
                fdt_bytes,
                "g2_attempt=00000000000000000000000000000000",
                build_profile,
            )
            stock_fdt_nodes = len(parse_fdt(fdt_bytes))
        except ValueError as exc:
            raise StockValidationError(f"G2 stock FDT validation failed: {exc}") from exc
        stock_fdt_sha = sha256_file(stock_fdt_path)
        fdt_verified = True

    libew_gls_verified = False
    libew_path = root / "system/lib64/libew_gls.so"
    if libew_path.is_file() and hashes.get("stock_libew_gls_so_sha256"):
        actual = sha256_file(libew_path)
        if actual != hashes["stock_libew_gls_so_sha256"]:
            raise StockValidationError(
                f"SHA-256 mismatch for system/lib64/libew_gls.so: got {actual}, "
                f"expected {hashes['stock_libew_gls_so_sha256']}"
            )
        libew_gls_verified = True

    dji_glasses_verified = False
    glasses_path = root / "system/bin/dji_glasses"
    if glasses_path.is_file() and hashes.get("stock_dji_glasses_sha256"):
        actual = sha256_file(glasses_path)
        if actual != hashes["stock_dji_glasses_sha256"]:
            raise StockValidationError(
                f"SHA-256 mismatch for system/bin/dji_glasses: got {actual}, "
                f"expected {hashes['stock_dji_glasses_sha256']}"
            )
        dji_glasses_verified = True

    modules_count = None
    mod_dir = root / "system/lib/modules"
    if mod_dir.is_dir():
        kos = {p.stem for p in mod_dir.glob("*.ko")}
        if kos:
            missing_mods = [m for m in profile.data.get("boot_modules", []) if m not in kos]
            if missing_mods:
                raise StockValidationError(
                    f"G2 profile boot_modules missing from stock modules: {missing_mods}"
                )
            modules_count = len(kos)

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
        "modules": modules_count,
        "kernel_image_size": hashes.get("kernel_image_size"),
        "build_incremental": profile.build_incremental,
        "module_build": profile.data.get("module_build"),
        "kernel_release": profile.kernel_release,
        "kallsyms_verified": kallsyms_verified,
        "kallsyms_symbol_count": kallsyms_count,
        "warm_kernel_sha256": warm_kernel_sha,
        "fdt_verified": fdt_verified,
        "stock_fdt_sha256": stock_fdt_sha,
        "stock_fdt_nodes": stock_fdt_nodes,
        "libew_gls_verified": libew_gls_verified,
        "dji_glasses_verified": dji_glasses_verified,
        "warm_kernel_path": str(warm_kernel_path) if warm_kernel_path else None,
        "stock_fdt_path": str(stock_fdt_path) if stock_fdt_path else None,
        "missing_for_ready": list(profile.data.get("blockers", [])),
    }
