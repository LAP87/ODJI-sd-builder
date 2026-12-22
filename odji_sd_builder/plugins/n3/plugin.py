"""Goggles N3 (e3t_zv300) plugin entry point for ODJI SD Builder.

Builds the N3 build 29024 (fw 01.00.0900) SD-card OS boot payload locally from
user-supplied stock artifacts. No DJI firmware or binaries are included.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ...core.artifacts import sha256_bytes
from ...core.overlay import (
    custom_os_plan_fields,
    validate_custom_os_profile,
    validate_overlay,
)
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
from .payload import (
    build_payload,
    resolve_autoboot_option,
    resolve_n3_hooks,
    resolve_root_uuid_and_attempt,
    resolve_runtime_selinux_option,
    resolve_selinux_mode,
)
from .stock import StockPaths, load_stock, resolve_stock

_BOOL_TOKENS = {"", "0", "false", "no", "off", "none", "1", "true", "yes", "on"}


def _validate_requested_overlay(options: dict, profile_data: dict):
    """Validate a local overlay path supplied through build options (host-only)."""
    paths: list[Path] = []
    for key in ("overlay", "custom_os"):
        value = options.get(key)
        if value is None or isinstance(value, (bool, dict)):
            continue
        if isinstance(value, str):
            if value.strip().lower() in _BOOL_TOKENS:
                continue
            paths.append(Path(value))
        elif isinstance(value, Path):
            paths.append(value)
        else:
            raise ValueError(f"{key} option must be a path, bool or mapping")
    if not paths:
        return None
    resolved = {str(path.expanduser().resolve(strict=False)) for path in paths}
    if len(resolved) > 1:
        raise ValueError(f"conflicting overlay paths in options: {sorted(resolved)!r}")
    return validate_overlay(
        paths[0], options.get("overlay_root"), profile_data=profile_data or None
    )


class N3Plugin:
    """Profile-driven N3 plugin: verify stock pins, plan, and build locally."""

    name = "n3"

    def _profile_and_paths(
        self, profile: Profile, paths: StockPaths
    ) -> tuple[Any, dict]:
        try:
            if profile.data.get("custom_os") is not None:
                validate_custom_os_profile(profile.data["custom_os"])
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
            "custom_os_configured": bool(profile.data.get("custom_os") is not None),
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
        options = dict(opts.options or {})
        try:
            root_uuid, attempt = resolve_root_uuid_and_attempt(profile.data, options)
            selinux_mode = resolve_selinux_mode(options, profile.data)
            autoboot_enabled = resolve_autoboot_option(options)
            custom_os_hook, odji_menu_enabled = resolve_n3_hooks(options, profile.data)
            runtime_selinux_enabled = resolve_runtime_selinux_option(options)
            validated_overlay = _validate_requested_overlay(options, profile.data)
        except (ValueError, FileNotFoundError) as exc:
            raise BuildError(str(exc)) from exc
        outputs = [
            "Image", "retail-ram.dtb", "rootfs.cpio.gz", "bootargs", "root_uuid",
            "sd-mount", "n3dm", "configs/*", "payload.sha256", "manifest.json",
            "payload-report.json", "checksums.sha256",
        ]
        steps = [
            "verify stock hashes, kernel kallsyms/init-text pins and stock FDT topology",
            "reconstruct patched N3 kernel Image with selected root UUID/attempt",
            "build SD DTB with eMMC disabled and stock bootargs forwarded",
            "render sdsvc.x/fstab/vold/bootstrap configs from stock files",
            "compile sd-mount and n3dm static AArch64 helpers with Zig",
            "pack deterministic gzipped newc initramfs with Alpine BusyBox/musl + stock logo",
            "write payload checksums and manifest",
        ]
        hook_plan = None
        if custom_os_hook is not None:
            preload_output = Path(custom_os_hook["preload"]).name
            outputs.append(preload_output)
            steps.insert(
                5, f"compile generic custom-OS preload {preload_output} with Zig"
            )
            hook_plan = {**custom_os_hook, "preload_output": preload_output}
        odji_menu_plan = None
        if odji_menu_enabled:
            odji_outputs = [
                "n3_odji_menu.so",
                "odji_menu/custom_os_handoff.sh",
                "odji_menu/odji_select.sh",
            ]
            outputs.extend(odji_outputs)
            steps.insert(5, "compile stock-menu ODJI selector preload n3_odji_menu.so with Zig")
            steps.insert(6, "render generic OS entry handoff and selection helper scripts")
            odji_menu_plan = {
                "preload": "/vendor/n3_odji_menu.so",
                "preload_output": "n3_odji_menu.so",
                "entries_dir": "/data/n3/os.d",
                "selection": "/data/n3/custom_os.selection",
                "outputs": odji_outputs,
            }
        runtime_selinux_plan = None
        if runtime_selinux_enabled:
            runtime_outputs = [
                "runtime_selinux/n3_selinux_permissive.ko",
                "runtime_selinux/n3_selinux_enforcing.ko",
                "runtime_selinux/n3_selinux_dmslice",
                "runtime_selinux/n3_selinux.img",
                "runtime_selinux/n3_selinux_load.sh",
            ]
            outputs.extend(runtime_outputs)
            steps.insert(5, "compile N3 runtime SELinux kernel modules and dm-linear helper with Zig")
            steps.insert(6, "build labelled 4 MiB ext4 runtime image and SD-card loader script")
            runtime_selinux_plan = {
                "mode": "host-only-runtime-selinux",
                "outputs": runtime_outputs,
                "safety": "no /system or eMMC writes; card loader mounts SD ext4 read-only",
            }
        autoboot_plan = None
        if autoboot_enabled:
            autoboot_outputs = [
                "autoboot/n3sd.so", "autoboot/n3sd_boot.rc",
                "autoboot/n3sd_autoboot.sh",
                "autoboot/trigger/upgrade_info",
                "autoboot/trigger/UP_INFO_BLK_UP_TEST_SAVED_CMD",
            ]
            outputs.extend(autoboot_outputs)
            steps.insert(5, "compile persistent autoboot preload n3sd.so with Zig")
            steps.insert(6, "render /vendor autoboot rc/script and /cache trigger files")
            autoboot_plan = {"mode": "cache-trigger", "outputs": autoboot_outputs}
        result = {
            "profile": profile.id,
            "plugin": self.name,
            "stock_dir": str(paths.stock_dir),
            "out_dir": str(opts.out_dir),
            "root_uuid": str(root_uuid),
            "attempt": attempt,
            "selinux": selinux_mode,
            "autoboot": autoboot_plan,
            "custom_os_hook": hook_plan,
            "odji_menu": odji_menu_plan,
            "runtime_selinux": runtime_selinux_plan,
            "kernel_release": build_profile.kernel_release,
            "subtree": build_profile.subtree_path,
            "stock_fdt_sha256": stock["stock_fdt_sha256"],
            "warm_kernel_sha256": stock["warm_kernel_sha256"],
            "init_capture_sha256": stock["init_capture_sha256"],
            "alpine_initramfs": str(paths.alpine_initramfs) if paths.alpine_initramfs else "fetch-at-build",
            "outputs": outputs,
            "steps": steps,
        }
        if profile.data.get("custom_os") is not None or validated_overlay is not None:
            result["custom_os"] = custom_os_plan_fields(profile.data, validated_overlay)
        return result

    def build(self, profile: Profile, opts: BuildOptions) -> BuildResult:
        try:
            paths = resolve_stock(opts.stock_dir, opts.options)
        except FileNotFoundError as exc:
            raise StockValidationError(str(exc)) from exc
        self._profile_and_paths(profile, paths)
        options = dict(opts.options or {})
        try:
            _validate_requested_overlay(options, profile.data)
            build_profile = build_n3_profile(profile)
            result = build_payload(
                profile.data,
                build_profile,
                paths,
                opts.out_dir,
                opts.work_dir,
                options,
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
