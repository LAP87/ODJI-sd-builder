"""Goggles 2 (e3t_zv900, build 19109) plugin.

Supports fail-closed stock verification, Linux 4.9 kallsyms decoding, FDT
transform planning/building, dual-volume storage/fstab generation, and G2
companion artifacts (``custom_os_hook``, ``odji_menu``, ``autoboot``). Full
SD-OS kernel ``Image``/rootfs ``build()`` stays refused while the profile is
``partial`` (early pre-``free_initmem()`` ``.init`` capture and Linux 4.9
cold-state kernel patch rules are still pending).
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from ...core.overlay import (
    custom_os_plan_fields,
    validate_overlay,
)
from ...core.plugin_api import BuildError, BuildOptions, BuildResult, StockValidationError
from ...profile import Profile
from . import configs
from .constants import build_g2_profile
from .payload import (
    build_companion_bundle,
    resolve_autoboot_option,
    resolve_g2_hooks,
    resolve_root_uuid_and_attempt,
    resolve_selinux_mode,
)
from .stock import validate_g2_stock

_BOOL_TOKENS = {"", "0", "false", "no", "off", "none", "1", "true", "yes", "on"}


def _validate_requested_overlay(options: dict, profile_data: dict):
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


class G2Plugin:
    name = "g2"

    def validate_stock(self, profile: Profile, stock_dir: Path) -> dict[str, Any]:
        if profile.family != "g2" or profile.device != "e3t_zv900":
            raise StockValidationError(
                f"profile {profile.id} is not a Goggles 2 (g2/e3t_zv900) profile"
            )
        return validate_g2_stock(profile, stock_dir)

    def plan(self, profile: Profile, opts: BuildOptions) -> dict[str, Any]:
        if profile.family != "g2" or profile.device != "e3t_zv900":
            raise StockValidationError(
                f"profile {profile.id} is not a Goggles 2 (g2/e3t_zv900) profile"
            )
        options = dict(opts.options or {})
        report = validate_g2_stock(profile, opts.stock_dir, overrides=options)
        try:
            build_profile = build_g2_profile(profile)
            root_uuid, attempt = resolve_root_uuid_and_attempt(profile.data, options)
            selinux_mode = resolve_selinux_mode(options, profile.data)
            autoboot_enabled = resolve_autoboot_option(options)
            custom_os_hook, odji_menu_enabled = resolve_g2_hooks(options, profile.data)
            validated_overlay = _validate_requested_overlay(options, profile.data)
        except (ValueError, FileNotFoundError) as exc:
            raise BuildError(str(exc)) from exc

        outputs = ["manifest.json", "checksums.sha256"]
        steps = [
            "verify G2 stock hashes, identity properties and optional warm-kernel/FDT dumps",
            "verify G2 dual-volume storage/fstab declarations (emulated + sdcard0)",
        ]
        if report["fdt_verified"]:
            outputs.extend(["retail-ram.dtb", "bootargs", "root_uuid"])
            steps.append("build G2 SD DTB disabling dwmmc0 while keeping dwsd0 and dwsdio okay")
        hook_plan = None
        if custom_os_hook is not None:
            preload_output = Path(custom_os_hook["preload"]).name
            outputs.append(preload_output)
            steps.append(f"compile generic G2 custom-OS preload {preload_output} with Zig")
            hook_plan = {**custom_os_hook, "preload_output": preload_output}
        odji_menu_plan = None
        if odji_menu_enabled:
            odji_outputs = [
                "g2_odji_menu.so",
                "odji_menu/custom_os_handoff.sh",
                "odji_menu/odji_select.sh",
            ]
            outputs.extend(odji_outputs)
            steps.append("compile G2 stock-menu ODJI selector preload g2_odji_menu.so with Zig")
            steps.append("render G2 generic OS entry handoff and selection helper scripts")
            odji_menu_plan = {
                "preload": configs.ODJI_MENU_PRELOAD,
                "preload_output": "g2_odji_menu.so",
                "entries_dir": "/data/g2/os.d",
                "selection": "/data/g2/custom_os.selection",
                "menu_layout": "CoreOutline (+0xaa0)",
                "outputs": odji_outputs,
            }
        autoboot_plan = None
        if autoboot_enabled:
            autoboot_outputs = [
                "autoboot/g2sd.so",
                "autoboot/g2sd_boot.rc",
                "autoboot/g2sd_autoboot.sh",
                "autoboot/trigger/upgrade_info",
                "autoboot/trigger/UP_INFO_BLK_UP_TEST_SAVED_CMD",
            ]
            outputs.extend(autoboot_outputs)
            steps.append("compile G2 persistent autoboot preload g2sd.so with Zig")
            steps.append("render /vendor G2 autoboot rc/script and /cache trigger files")
            autoboot_plan = {"mode": "cache-trigger", "outputs": autoboot_outputs}

        result: dict[str, Any] = {
            "profile": profile.id,
            "plugin": self.name,
            "status": profile.status,
            "ready": False,
            "companion_ready": True,
            "stock_dir": str(opts.stock_dir),
            "out_dir": str(opts.out_dir),
            "root_uuid": str(root_uuid),
            "attempt": attempt,
            "selinux": selinux_mode,
            "subtree": build_profile.subtree_path,
            "custom_os_configured": report["custom_os_configured"],
            "custom_os_hook": hook_plan,
            "odji_menu": odji_menu_plan,
            "autoboot": autoboot_plan,
            "boot_modules": report["boot_modules"],
            "kernel_image_size": report["kernel_image_size"],
            "stock_validation": report,
            "outputs": outputs,
            "steps": steps,
            "blockers": list(profile.data.get("blockers", [])),
        }
        if profile.data.get("custom_os") is not None or validated_overlay is not None:
            result["custom_os"] = custom_os_plan_fields(profile.data, validated_overlay)
        return result

    def build_companion(self, profile: Profile, opts: BuildOptions) -> BuildResult:
        """Build host-compilable G2 companion artifacts (no kernel Image/rootfs)."""
        if profile.family != "g2" or profile.device != "e3t_zv900":
            raise StockValidationError(
                f"profile {profile.id} is not a Goggles 2 (g2/e3t_zv900) profile"
            )
        options = dict(opts.options or {})
        report = validate_g2_stock(profile, opts.stock_dir, overrides=options)
        try:
            validated_overlay = _validate_requested_overlay(options, profile.data)
            build_profile = build_g2_profile(profile)
            root = Path(opts.stock_dir).expanduser().resolve()
            media_path = root / "system/etc/media_storage_conf.json"
            fstab_path = root / "vendor/etc/fstab.e3t"
            fdt_path = Path(report["stock_fdt_path"]) if report.get("stock_fdt_path") else None
            bundle = build_companion_bundle(
                profile.data,
                build_profile,
                opts.out_dir,
                opts.work_dir,
                options,
                stock_fdt_path=fdt_path,
                media_storage_path=media_path if media_path.is_file() else None,
                fstab_path=fstab_path if fstab_path.is_file() else None,
            )
            if validated_overlay is not None or profile.data.get("custom_os") is not None:
                bundle["manifest"]["custom_os"] = custom_os_plan_fields(
                    profile.data, validated_overlay
                )
        except (ValueError, FileNotFoundError, RuntimeError) as exc:
            raise BuildError(str(exc)) from exc
        return BuildResult(
            out_dir=opts.out_dir,
            files=bundle["files"],
            manifest=bundle["manifest"],
        )

    def build(self, profile: Profile, opts: BuildOptions) -> BuildResult:
        raise BuildError(
            f"G2 profile {profile.id} is {profile.status}: early pre-free_initmem .init capture "
            "and Linux 4.9.130 cold-state kernel patching are not yet derived; refusing full build"
        )


def get_plugin() -> G2Plugin:
    return G2Plugin()
