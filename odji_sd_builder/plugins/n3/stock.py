"""Resolve and verify user-supplied N3 stock artifacts (no firmware bundled).

Canonical ``--stock`` directory layout::

    <stock>/
      kernel/warm-kernel.img             stock N3 kernel dump (29,839,360 bytes)
      kernel/init-capture.bin            user's 576 KiB pre-free .init capture
      fdt/stock.dtb                      stock N3 device tree (or live FDT dump)
      system/                            stock /system tree extracted from user's image
      vendor/                            stock /vendor tree extracted from user's image
      rootfs/                            stock rootfs files: init, init.rc,
                                         init.devtmpfs.rc, init.environ.rc, logo
      alpine-initramfs-virt-aarch64      optional open-source Alpine initramfs cache
                                         (otherwise fetched from ALPINE_INITRAMFS_URL)

Alternate conventional folder names (``root``/``root_vendor``/``odji_rootfs``)
and per-input overrides via CLI ``--option`` are accepted; every stock file is
verified against the loaded profile's pinned SHA-256 hashes.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ...core.artifacts import read_verified, sha256_bytes, sha256_file
from .constants import BuildProfile


@dataclass(frozen=True)
class StockPaths:
    stock_dir: Path
    warm_kernel: Path
    init_capture: Path
    stock_fdt: Path
    system_root: Path
    vendor_root: Path
    rootfs_dir: Path
    alpine_initramfs: Path | None


def _resolve_override(stock_dir: Path, value: Any) -> Path:
    path = Path(str(value)).expanduser()
    return path if path.is_absolute() else (stock_dir / path)


def _first_existing(stock_dir: Path, candidates: list[str], label: str) -> Path:
    for rel in candidates:
        path = stock_dir / rel
        if path.exists():
            return path
    raise FileNotFoundError(
        f"N3 stock {label} not found under {stock_dir}; tried: {', '.join(candidates)}"
    )


def resolve_stock(stock_dir: Path, overrides: dict[str, Any] | None = None) -> StockPaths:
    """Locate N3 stock inputs, failing closed when an input is missing."""
    stock_dir = Path(stock_dir).expanduser()
    if not stock_dir.is_dir():
        raise FileNotFoundError(f"N3 stock directory not found: {stock_dir}")
    opts = overrides or {}

    def pick(key: str, candidates: list[str], label: str) -> Path:
        if opts.get(key):
            path = _resolve_override(stock_dir, opts[key])
            if not path.exists():
                raise FileNotFoundError(f"N3 stock {label} override not found: {path}")
            return path
        return _first_existing(stock_dir, candidates, label)

    warm_kernel = pick(
        "warm_kernel",
        ["kernel/warm-kernel.img", "warm-kernel.img", "kernel.img", "n3-production-kernel.img"],
        "warm kernel dump",
    )
    init_capture = pick(
        "init_capture",
        ["kernel/init-capture.bin", "init-capture.bin", "kernel/tg_early.bin", "tg_early.bin"],
        ".init capture",
    )
    stock_fdt = pick(
        "stock_fdt",
        ["fdt/stock.dtb", "stock.dtb", "n3-live.dtb"],
        "stock FDT",
    )
    system_root = pick(
        "system",
        ["system", "root"],
        "/system tree",
    )
    if opts.get("system_root") and not opts.get("system"):
        system_root = pick("system_root", [], "/system tree")
    vendor_root = pick(
        "vendor",
        ["vendor", "root_vendor"],
        "/vendor tree",
    )
    if opts.get("vendor_root") and not opts.get("vendor"):
        vendor_root = pick("vendor_root", [], "/vendor tree")
    rootfs_dir = pick(
        "rootfs",
        ["rootfs", "odji_rootfs"],
        "rootfs files",
    )

    alpine: Path | None = None
    if opts.get("alpine_initramfs"):
        alpine = _resolve_override(stock_dir, opts["alpine_initramfs"])
        if not alpine.is_file():
            raise FileNotFoundError(f"Alpine initramfs override not found: {alpine}")
    else:
        for rel in ("alpine-initramfs-virt-aarch64", "cache/alpine-initramfs-virt-aarch64"):
            candidate = stock_dir / rel
            if candidate.is_file():
                alpine = candidate
                break

    for label, path in (
        ("warm kernel dump", warm_kernel),
        (".init capture", init_capture),
        ("stock FDT", stock_fdt),
    ):
        if not path.is_file():
            raise FileNotFoundError(f"N3 stock {label} is not a regular file: {path}")
    for label, path in (
        ("/system tree", system_root),
        ("/vendor tree", vendor_root),
        ("rootfs files", rootfs_dir),
    ):
        if not path.is_dir():
            raise FileNotFoundError(f"N3 stock {label} is not a directory: {path}")
    return StockPaths(
        stock_dir=stock_dir,
        warm_kernel=warm_kernel,
        init_capture=init_capture,
        stock_fdt=stock_fdt,
        system_root=system_root,
        vendor_root=vendor_root,
        rootfs_dir=rootfs_dir,
        alpine_initramfs=alpine,
    )


def load_stock(paths: StockPaths, profile_data: dict, build_profile: BuildProfile) -> dict:
    """Load and SHA-256 verify every stock file used to render N3 configs."""
    pins = profile_data["stock_hashes"]
    stock: dict[str, Any] = {}

    stock_dir = paths.rootfs_dir
    stock["init"] = read_verified(stock_dir / "init", pins["stock_init_sha256"])
    stock["init.rc"] = read_verified(stock_dir / "init.rc", pins["stock_init_rc_sha256"])
    stock["init.devtmpfs.rc"] = read_verified(
        stock_dir / "init.devtmpfs.rc", pins["stock_init_devtmpfs_rc_sha256"]
    )
    stock["init.environ.rc"] = read_verified(
        stock_dir / "init.environ.rc", pins["stock_init_environ_rc_sha256"]
    )
    stock["logo"] = read_verified(stock_dir / "logo", pins["stock_logo_sha256"])

    system = paths.system_root
    vendor = paths.vendor_root
    init_mount = system / "etc/mount/init.mount.rc"
    read_verified(init_mount, pins["stock_init_mount_rc_sha256"])
    stock["init.mount.rc"] = init_mount.read_bytes()
    stock["product_config.sh"] = read_verified(
        system / "bin/product_config.sh", pins["stock_product_config_sha256"]
    )
    stock["dji.json"] = read_verified(system / "etc/dji.json", pins["stock_dji_json_sha256"])
    stock["media_storage_conf.json"] = read_verified(
        system / "etc/media_storage_conf.json",
        pins["stock_media_storage_conf_sha256"],
    )
    stock["fstab.e3t"] = read_verified(
        vendor / "etc/fstab.e3t", pins["stock_fstab_e3t_sha256"]
    )
    stock["vendor/build.prop"] = read_verified(
        vendor / "build.prop", pins["stock_vendor_build_prop_sha256"]
    )
    stock["vendor/default.prop"] = read_verified(
        vendor / "default.prop", pins["stock_vendor_default_prop_sha256"]
    )
    stock["vendor/lib64/gps.default.so"] = read_verified(
        vendor / "lib64/gps.default.so", pins["stock_gps_default_so_sha256"]
    )
    stock["modules/spi-slave-nrf52810-rx.ko"] = read_verified(
        system / "lib/modules/spi-slave-nrf52810-rx.ko",
        pins["stock_spi_slave_mic_ko_sha256"],
    )
    plat_contexts = system / "etc/selinux/plat_file_contexts"
    if not plat_contexts.is_file():
        raise FileNotFoundError(f"required stock system file not found: {plat_contexts}")
    stock["plat_file_contexts"] = plat_contexts.read_bytes()

    init_dir = system / "etc/init"
    files = sorted(init_dir.glob("*.rc"))
    if len(files) != 29:
        raise ValueError(f"expected 29 N3 init rc files, found {len(files)}")
    stock["system_init"] = {p.name: p.read_bytes() for p in files}
    stock["system_init_hashes"] = {
        p.name: sha256_bytes(stock["system_init"][p.name]) for p in files
    }

    mod_dir = system / "lib/modules"
    mods = sorted(mod_dir.glob("*.ko"))
    if len(mods) != 54:
        raise ValueError(f"expected 54 N3 modules, found {len(mods)}")
    stock["modules"] = {p.stem: p.read_bytes() for p in mods}
    stock["module_hashes"] = {p.stem: sha256_bytes(stock["modules"][p.stem]) for p in mods}
    missing_modules = [m for m in profile_data["boot_modules"] if m not in stock["modules"]]
    if missing_modules:
        raise ValueError(f"profile boot_modules missing from stock modules: {missing_modules}")

    capture = paths.init_capture.read_bytes()
    if len(capture) != build_profile.layout.init_size:
        raise ValueError(
            f"Expected {build_profile.layout.init_size:,}-byte .init capture, got {len(capture):,}"
        )
    stock["init_capture_sha256"] = sha256_bytes(capture)
    init_text_sha = sha256_bytes(capture[: build_profile.layout.init_text_size])
    if init_text_sha != pins["init_text_sha256"]:
        raise ValueError(
            f"Captured .init.text SHA-256 mismatch: got {init_text_sha}, "
            f"expected {pins['init_text_sha256']}"
        )
    stock["early_capture_init_text_sha256"] = init_text_sha
    stock["stock_fdt_sha256"] = sha256_file(paths.stock_fdt)
    stock["warm_kernel_sha256"] = sha256_file(paths.warm_kernel)
    stock["plat_file_contexts_sha256"] = sha256_bytes(stock["plat_file_contexts"])
    return stock
