"""Goggles N3 (e3t_zv300) plugin entry point for ODJI SD Builder.

Builds the N3 build 29024 (fw 01.00.0900) SD-card OS boot payload locally from
user-supplied stock artifacts. No DJI firmware or binaries are included.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ...core.artifacts import sha256_bytes
from ...core.plugin_api import (
    BuildError,
    BuildOptions,
    BuildResult,
    StockValidationError,
)
from ...profile import Profile
from .constants import build_n3_profile
from .fdt import build_sd_dtb, extract_forwarded_bootargs, parse_fdt
from .kallsyms import decode_kallsyms
from .payload import build_payload, resolve_root_uuid_and_attempt, resolve_selinux_mode
from .stock import StockPaths, load_stock, resolve_stock


class N3Plugin:
    """Profile-driven N3 plugin: verify stock pins, plan, and build locally."""

    name = "n3"

    def _profile_and_paths(
        self, profile: Profile, paths: StockPaths
    ) -> tuple[Any, dict]:
        try:
            build_profile = build_n3_profile(profile)
            stock = load_stock(paths, profile.data, build_profile)
        except (FileNotFoundError, ValueError) as exc:
            raise StockValidationError(str(exc)) from exc

        warm = paths.warm_kernel.read_bytes()
        try:
            decode_kallsyms(warm, build_profile)
        except ValueError as exc:
            raise StockValidationError(f"warm kernel validation failed: {exc}") from exc

        stock_fdt = paths.stock_fdt.read_bytes()
        forwarded = extract_forwarded_bootargs(stock_fdt)
        forwarded_keys = {token.split("=", 1)[0] for token in forwarded}
        missing_bootargs = [
            key for key in profile.data.get("required_bootargs", ()) if key not in forwarded_keys
        ]
        if missing_bootargs:
            raise StockValidationError(
                "stock FDT lacks required bootargs: " + ", ".join(missing_bootargs)
            )
        try:
            build_sd_dtb(
                stock_fdt,
                "n3_attempt=00000000000000000000000000000000",
                profile=build_profile,
            )
        except ValueError as exc:
            raise StockValidationError(f"stock FDT validation failed: {exc}") from exc
        return build_profile, stock

    def validate_stock(self, profile: Profile, stock_dir: Path) -> dict:
        try:
            paths = resolve_stock(stock_dir)
        except FileNotFoundError as exc:
            raise StockValidationError(str(exc)) from exc
        build_profile, stock = self._profile_and_paths(profile, paths)
        fdt_nodes = len(parse_fdt(paths.stock_fdt.read_bytes()))
        return {
            "profile": profile.id,
            "plugin": self.name,
            "stock_dir": str(paths.stock_dir),
            "verified": True,
            "kernel_release": build_profile.kernel_release,
            "image_size": build_profile.layout.image_size,
            "init_capture_sha256": stock["init_capture_sha256"],
            "warm_kernel_sha256": stock["warm_kernel_sha256"],
            "stock_fdt_sha256": stock["stock_fdt_sha256"],
            "stock_fdt_nodes": fdt_nodes,
            "init_rc_files": len(stock["system_init"]),
            "modules": len(stock["modules"]),
            "boot_modules": list(profile.data["boot_modules"]),
            "alpine_initramfs": str(paths.alpine_initramfs) if paths.alpine_initramfs else None,
        }

    def plan(self, profile: Profile, opts: BuildOptions) -> dict:
        try:
            paths = resolve_stock(opts.stock_dir, opts.options)
        except FileNotFoundError as exc:
            raise StockValidationError(str(exc)) from exc
        build_profile, stock = self._profile_and_paths(profile, paths)
        root_uuid, attempt = resolve_root_uuid_and_attempt(profile.data, opts.options)
        selinux_mode = resolve_selinux_mode(opts.options, profile.data)
        return {
            "profile": profile.id,
            "plugin": self.name,
            "stock_dir": str(paths.stock_dir),
            "out_dir": str(opts.out_dir),
            "root_uuid": str(root_uuid),
            "attempt": attempt,
            "selinux": selinux_mode,
            "kernel_release": build_profile.kernel_release,
            "subtree": build_profile.subtree_path,
            "stock_fdt_sha256": stock["stock_fdt_sha256"],
            "warm_kernel_sha256": stock["warm_kernel_sha256"],
            "init_capture_sha256": stock["init_capture_sha256"],
            "alpine_initramfs": str(paths.alpine_initramfs) if paths.alpine_initramfs else "fetch-at-build",
            "outputs": [
                "Image", "retail-ram.dtb", "rootfs.cpio.gz", "bootargs", "root_uuid",
                "sd-mount", "n3dm", "configs/*", "payload.sha256", "manifest.json",
                "payload-report.json", "checksums.sha256",
            ],
            "steps": [
                "verify stock hashes, kernel kallsyms/init-text pins and stock FDT topology",
                "reconstruct patched N3 kernel Image with selected root UUID/attempt",
                "build SD DTB with eMMC disabled and stock bootargs forwarded",
                "render sdsvc.x/fstab/vold/bootstrap configs from stock files",
                "compile sd-mount and n3dm static AArch64 helpers with Zig",
                "pack deterministic gzipped newc initramfs with Alpine BusyBox/musl + stock logo",
                "write payload checksums and manifest",
            ],
        }

    def build(self, profile: Profile, opts: BuildOptions) -> BuildResult:
        try:
            paths = resolve_stock(opts.stock_dir, opts.options)
        except FileNotFoundError as exc:
            raise StockValidationError(str(exc)) from exc
        self._profile_and_paths(profile, paths)
        try:
            build_profile = build_n3_profile(profile)
            result = build_payload(
                profile.data,
                build_profile,
                paths,
                opts.out_dir,
                opts.work_dir,
                opts.options,
            )
        except (ValueError, FileNotFoundError) as exc:
            raise BuildError(str(exc)) from exc
        except RuntimeError as exc:
            raise BuildError(str(exc)) from exc
        return BuildResult(
            out_dir=opts.out_dir,
            files=result["files"],
            manifest=result["manifest"],
        )
