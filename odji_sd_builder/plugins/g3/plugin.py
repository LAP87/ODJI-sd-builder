# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Second Sight contributors (adapted from earlynerd/second-sight).
# See ATTRIBUTION.md and THIRD_PARTY_NOTICES.md.
"""Core plugin_api adapter for the Goggles 3 (G3) SD OS builder.

Adapted from earlynerd/second-sight (g3_sd_os/cli.py build flow), MIT License,
Copyright (c) 2026 Second Sight contributors.
See ATTRIBUTION.md and THIRD_PARTY_NOTICES.md.
"""

from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path
import re
from shlex import quote
from uuid import UUID, uuid4

from ...core.plugin_api import (
    BuildError,
    BuildOptions,
    BuildResult,
    PluginError,
    StockValidationError,
)
from ...profile import Profile
from .constants import (
    BuildProfile,
    KEXEC_MEM_MAX,
    KEXEC_MEM_MIN,
    STOCK_INIT_BIN_SHA256,
    profile_from_core,
)
from .custom_os import custom_os_hook_manifest_fields, resolve_custom_os_options

PROFILE_NAME = "sdsvc.x"
_HEX32 = re.compile(r"^[0-9a-fA-F]{32}$")
_BOOL_TOKENS = {"", "0", "false", "no", "off", "none", "1", "true", "yes", "on"}


def _coerce_profile(profile: Profile | BuildProfile) -> BuildProfile:
    if isinstance(profile, BuildProfile):
        return profile
    return profile_from_core(profile)


def _profile_data(profile: Profile | BuildProfile) -> dict:
    if isinstance(profile, Profile):
        return profile.data
    custom_os = getattr(profile, "custom_os", None)
    return {"custom_os": custom_os} if custom_os is not None else {}


def _validate_requested_overlay(options: dict, profile_data: dict):
    """Validate a local overlay path supplied through build options (host-only)."""
    from ...core.overlay import validate_overlay

    paths: list[Path] = []
    for key in ("overlay", "custom_os"):
        value = options.get(key)
        if value is None or isinstance(value, (bool, dict)):
            continue
        if isinstance(value, str):
            if value.strip().lower() in _BOOL_TOKENS:
                continue
            paths.append(Path(value))
        elif isinstance(value, (Path,)):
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


def _hex_id(value: object, label: str) -> str:
    if not isinstance(value, str) or not _HEX32.fullmatch(value):
        raise ValueError(f"{label} must be a 32-character hexadecimal id")
    return value.lower()


def _load_and_validate(
    profile: Profile | BuildProfile,
    stock_dir: Path,
    options: dict,
) -> tuple[BuildProfile, Path, dict]:
    from ...core.overlay import validate_custom_os_profile
    from .stock import validate_stock_inputs

    try:
        build_profile = _coerce_profile(profile)
        profile_data = _profile_data(profile)
        if profile_data.get("custom_os") is not None:
            validate_custom_os_profile(profile_data["custom_os"])
        resolved_stock = Path(stock_dir).expanduser().resolve()
        init_capture = options.get("init_capture")
        init_capture_path = Path(init_capture).expanduser().resolve() if init_capture else None
        report = validate_stock_inputs(build_profile, resolved_stock, init_capture=init_capture_path)
    except PluginError:
        raise
    except (FileNotFoundError, ValueError) as exc:
        raise StockValidationError(str(exc)) from exc
    return build_profile, resolved_stock, report


def validate_stock(profile: Profile | BuildProfile, stock_dir: Path) -> dict:
    """Fail closed unless stock_dir matches the profile's pinned G3 inputs."""
    build_profile, resolved_stock, report = _load_and_validate(profile, Path(stock_dir), {})
    return {
        "profile": build_profile.profile_id,
        "plugin": "g3",
        "stock_dir": str(resolved_stock),
        "verified": True,
        "custom_os_configured": bool(_profile_data(profile).get("custom_os") is not None),
        **report,
    }


def build(profile: Profile | BuildProfile, opts: BuildOptions) -> BuildResult:
    """Build an SD OS payload bundle locally from the user's own stock artifacts."""
    from ...core.overlay import custom_os_plan_fields
    from .fdt import build_sd_dtb, extract_forwarded_bootargs
    from .initramfs import build_initramfs, compile_custom_os_preload
    from .kernel_build import build_kernel_image
    from .zig_tools import find_zig

    options = dict(opts.options or {})
    build_profile, stock_dir, _ = _load_and_validate(profile, Path(opts.stock_dir), options)
    profile_data = _profile_data(profile)

    try:
        work_dir = Path(opts.work_dir).expanduser().resolve()
        out_dir = Path(opts.out_dir).expanduser().resolve()
        init_capture = options.get("init_capture")
        init_capture_path = Path(init_capture).expanduser().resolve() if init_capture else None
        custom_os_hook = resolve_custom_os_options(options, profile_data)
        validated_overlay = _validate_requested_overlay(options, profile_data)

        raw_uuid = options.get("root_uuid")
        if not raw_uuid:
            raise ValueError(
                "BuildOptions.options['root_uuid'] is required: UUID of the user's G3ROOT ext4 partition"
            )
        try:
            root_uuid = UUID(str(raw_uuid))
        except ValueError as exc:
            raise ValueError(f"Invalid G3ROOT UUID: {raw_uuid!r}") from exc

        attempt = _hex_id(options.get("attempt") or uuid4().hex, "attempt")
        fixture_id = _hex_id(options.get("fixture_id") or uuid4().hex, "fixture_id")

        if out_dir.exists():
            if not out_dir.is_dir():
                raise FileExistsError(f"Output path exists and is not a directory: {out_dir}")
            if any(out_dir.iterdir()):
                raise FileExistsError(f"Output directory is not empty: {out_dir}")

        zig = find_zig(options.get("zig"))

        warm_kernel = (stock_dir / "kernel_dump_full.img").read_bytes()
        init_path = init_capture_path or (stock_dir / "kernel_init.bin")
        init_capture = init_path.read_bytes()
        stock_fdt = (stock_dir / "stock_live.dtb").read_bytes()

        bootargs = " ".join([
            f"rdinit=/init maxcpus=4 loglevel=8 initcall_debug g3_attempt={attempt}",
            "initcall_blacklist=kpanic_init,dji_minidump_init",
            "lsm=lockdown,yama,loadpin,safesetid,integrity,selinux enforcing=0",
            f"androidboot.selinux=permissive androidboot.init_rc=/{PROFILE_NAME}",
            "panic=3 splashboot=zv900 androidboot.hardware=e3t",
            *extract_forwarded_bootargs(stock_fdt),
        ])

        image, symbols, kernel_rep = build_kernel_image(
            warm_kernel, init_capture, root_uuid, attempt, zig, profile=build_profile
        )
        profile = symbols.profile
        dtb, dtb_rep = build_sd_dtb(stock_fdt, bootargs, profile=profile)

        cache_dir = options.get("cache_dir")
        cache_path = (
            Path(cache_dir).expanduser().resolve()
            if cache_dir
            else (work_dir / "cache")
        )
        alpine = options.get("alpine_initramfs")
        alpine_path = Path(alpine).expanduser().resolve() if alpine else None
        rootfs, configs, initramfs_rep = build_initramfs(
            stock_dir,
            str(root_uuid),
            fixture_id,
            attempt,
            zig,
            alpine_path,
            cache_path,
            profile=profile,
            card_rc_sha256=options.get("card_rc_sha256"),
            splash=options.get("splash", "default"),
            custom_os_hook=custom_os_hook,
        )

        custom_os_so_name: str | None = None
        custom_os_so: bytes | None = None
        if custom_os_hook is not None:
            custom_os_so_name = Path(custom_os_hook["preload"]).name
            work_dir.mkdir(parents=True, exist_ok=True)
            custom_os_so = compile_custom_os_preload(zig, work_dir / custom_os_so_name)

        out_dir.mkdir(parents=True, exist_ok=True)
        payloads = {"Image": image, "retail-ram.dtb": dtb, "rootfs.cpio.gz": rootfs}
        if custom_os_hook is not None:
            assert custom_os_so_name is not None and custom_os_so is not None
            payloads[custom_os_so_name] = custom_os_so
        written: dict[str, Path] = {}
        for name, blob in {**payloads, **configs}.items():
            path = out_dir / name
            path.write_bytes(blob)
            written[name] = path

        stage = f"/dev/g3-android-{attempt[:12]}"
        dry_load = (
            f"/system/bin/kexec -d -l {stage}/Image --dtb={stage}/retail-ram.dtb "
            f"--initrd={stage}/rootfs.cpio.gz {quote('--append=' + bootargs)} "
            f"--mem-min={KEXEC_MEM_MIN} --mem-max={KEXEC_MEM_MAX}"
        )

        manifest = {
            "scope": (
                f"Base Goggles 3 build {profile.build_incremental} ({profile.firmware_version}) "
                "SD OS (stock UI, G3VIDEO DVR, root ADB)"
            ),
            "profile_id": profile.profile_id,
            "build": profile.build_incremental,
            "firmware_version": profile.firmware_version,
            "stock_release": profile.kernel_release,
            "attempt": attempt,
            "bootargs": bootargs,
            "ram_staging_dir": stage,
            "normal_slot_dry_load": dry_load,
            "load_window": {"start": KEXEC_MEM_MIN, "end_inclusive": KEXEC_MEM_MAX},
            "files": {
                name: {"bytes": len(blob), "sha256": sha256(blob).hexdigest()}
                for name, blob in payloads.items()
            },
            "kernel": kernel_rep,
            "dtb": dtb_rep,
            "initramfs": initramfs_rep,
            "sd_android": {
                "subtree": profile.subtree_path,
                "root_uuid": str(root_uuid),
                "fixture_id": fixture_id,
                "init_sha256": STOCK_INIT_BIN_SHA256,
                "rc_path": PROFILE_NAME,
                "rc_sha256": initramfs_rep["rc_sha256"],
                "fstab_sha256": initramfs_rep["fstab_sha256"],
                "early_mount_rc_sha256": initramfs_rep["early_mount_rc_sha256"],
            },
        }
        if custom_os_hook is not None:
            assert custom_os_so_name is not None and custom_os_so is not None
            manifest["custom_os_hook"] = custom_os_hook_manifest_fields(
                custom_os_hook,
                preload_output=custom_os_so_name,
                preload_sha256=sha256(custom_os_so).hexdigest(),
            )
        if profile_data.get("custom_os") is not None or validated_overlay is not None:
            manifest["custom_os"] = custom_os_plan_fields(profile_data, validated_overlay)
        manifest_path = out_dir / "manifest.json"
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        written["manifest.json"] = manifest_path
    except PluginError:
        raise
    except Exception as exc:
        raise BuildError(str(exc)) from exc

    return BuildResult(out_dir=out_dir, files=written, manifest=manifest)


def plan(profile: Profile | BuildProfile, opts: BuildOptions) -> dict:
    """Return a JSON-serialisable local build plan without writing outputs."""
    from ...core.overlay import custom_os_plan_fields

    options = dict(opts.options or {})
    build_profile, stock_dir, report = _load_and_validate(profile, Path(opts.stock_dir), options)
    profile_data = _profile_data(profile)
    try:
        raw_uuid = options.get("root_uuid")
        root_uuid = str(UUID(str(raw_uuid))) if raw_uuid else None
        attempt = _hex_id(options["attempt"], "attempt") if options.get("attempt") else None
        fixture_id = _hex_id(options["fixture_id"], "fixture_id") if options.get("fixture_id") else None
        alpine = options.get("alpine_initramfs")
        if alpine:
            alpine_path = Path(alpine).expanduser().resolve()
            if not alpine_path.is_file():
                raise FileNotFoundError(f"Alpine initramfs override not found: {alpine_path}")
        custom_os_hook = resolve_custom_os_options(options, profile_data)
        validated_overlay = _validate_requested_overlay(options, profile_data)
    except (ValueError, FileNotFoundError) as exc:
        raise BuildError(str(exc)) from exc
    outputs = [
        "Image", "retail-ram.dtb", "rootfs.cpio.gz",
        "fstab.e3t", "init.mount.rc", "sdsvc.x", "manifest.json",
    ]
    steps = [
        "verify pinned stock artifacts, kernel kallsyms/.init and stock FDT topology",
        "reconstruct patched G3 kernel Image and disable eMMC in the SD DTB",
        "render sdsvc.x/fstab/init configs from the user's verified stock files",
        "compile static AArch64 helpers with Zig and pack rootfs.cpio.gz",
        "write payload bundle and manifest to out_dir",
    ]
    hook_plan = None
    if custom_os_hook is not None:
        preload_output = Path(custom_os_hook["preload"]).name
        outputs.append(preload_output)
        steps.insert(3, f"compile generic custom-OS preload {preload_output} with Zig")
        hook_plan = {**custom_os_hook, "preload_output": preload_output}
    result = {
        "profile": build_profile.profile_id,
        "plugin": "g3",
        "stock_dir": str(stock_dir),
        "out_dir": str(opts.out_dir) if opts.out_dir else None,
        "build": build_profile.build_incremental,
        "firmware_version": build_profile.firmware_version,
        "kernel_release": build_profile.kernel_release,
        "subtree": build_profile.subtree_path,
        "root_uuid": root_uuid,
        "attempt": attempt or "generated-at-build",
        "fixture_id": fixture_id or "generated-at-build",
        "splash": str(options.get("splash", "default")),
        "custom_os_hook": hook_plan,
        "verified": report,
        "outputs": outputs,
        "steps": steps,
    }
    if profile_data.get("custom_os") is not None or validated_overlay is not None:
        result["custom_os"] = custom_os_plan_fields(profile_data, validated_overlay)
    return result


class G3Plugin:
    """Object form compatible with odji_sd_builder.core.plugin_api.GogglePlugin."""

    name = "g3"

    def validate_stock(self, profile: Profile, stock_dir: Path) -> dict:
        return validate_stock(profile, stock_dir)

    def plan(self, profile: Profile, opts: BuildOptions) -> dict:
        return plan(profile, opts)

    def build(self, profile: Profile, opts: BuildOptions) -> BuildResult:
        return build(profile, opts)


Plugin = G3Plugin
plugin = G3Plugin()
PLUGIN_INSTANCE = plugin


def get_plugin() -> G3Plugin:
    return G3Plugin()
