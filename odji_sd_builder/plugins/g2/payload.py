"""Goggles 2 (e3t_zv900, build 19109) companion-artifact builder and option resolvers.

Original clean-room MIT implementation. Builds G2's verified host-compilable
companion artifacts (g2_custom_os.so, g2_odji_menu.so, handoff/select scripts,
autoboot bundle, transformed retail-ram.dtb, bootargs, and dual-volume storage
configs) while keeping full Linux 4.9 kernel Image/rootfs build refused until
early pre-free_initmem() .init capture and 4.9 cold-state rules exist.
"""

from __future__ import annotations

import json
import os
from hashlib import sha256
from pathlib import Path
from uuid import UUID

from elftools.elf.elffile import ELFFile

from ...core.artifacts import sha256_bytes, sha256_file
from ..n3.zig_tools import compile_shared_aarch64, find_zig
from . import configs
from .constants import DT_EMMC, DT_SD, DT_SDIO, G2BuildProfile
from .fdt import (
    SELINUX_MODES,
    build_g2_bootargs,
    build_sd_dtb,
    extract_forwarded_bootargs,
    filter_forwarded_bootargs,
    normalized_fdt_sha256,
    parse_fdt,
)


PACKAGE_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = PACKAGE_DIR / "templates"

AUTOBOOT_TRIGGER_PAYLOAD = (
    "/system/bin/setprop ctl.loadrc /vendor/g2sd_boot.rc; "
    "/system/bin/setprop dji.g2sd.boot 1; : upgrade_test"
)
AUTOBOOT_NOTE = "stock /cache/upgrade_test trigger; no default.prop or /system change"


def _parse_bool_option(value: object, label: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        low = value.strip().lower()
        if low in {"1", "true", "yes", "on"}:
            return True
        if low in {"", "0", "false", "no", "off", "none"}:
            return False
    raise ValueError(f"{label} option must be a boolean")


def resolve_autoboot_option(options: dict) -> bool:
    if "autoboot" not in options:
        return False
    return _parse_bool_option(options["autoboot"], "autoboot")


def resolve_odji_menu_option(options: dict) -> bool:
    if "odji_menu" not in options:
        return False
    return _parse_bool_option(options["odji_menu"], "odji_menu")


def resolve_g2_hooks(options: dict, profile_data: dict) -> tuple[dict | None, bool]:
    """Resolve G2 custom-OS handoff hook and stock-menu ODJI selector options."""
    odji_menu = resolve_odji_menu_option(options)
    custom_os_hook = configs.resolve_custom_os_options(options, profile_data)
    if odji_menu and custom_os_hook is None:
        if any(key in options for key in ("custom_os_hook", "custom_os", "overlay")):
            raise ValueError(
                "odji_menu=1 requires the custom-OS handoff hook; "
                "remove the conflicting custom_os_hook/custom_os/overlay option"
            )
        custom_os_hook = configs.resolve_custom_os_options(
            {"custom_os_hook": "1"}, profile_data
        )
        if custom_os_hook is None:
            raise ValueError("odji_menu=1 requires a custom_os.boot profile hook")
    return custom_os_hook, odji_menu


def resolve_selinux_mode(options: dict, profile_data: dict | None = None) -> str:
    explicit = options.get("selinux")
    if explicit is None and profile_data is not None:
        explicit = profile_data.get("selinux")
    value = "permissive" if explicit is None else explicit
    if not isinstance(value, str):
        raise ValueError("selinux mode must be 'permissive' or 'enforcing'")
    mode = value.strip().lower()
    if mode not in SELINUX_MODES:
        raise ValueError(
            f"invalid selinux mode {value!r}; expected one of {', '.join(SELINUX_MODES)}"
        )
    return mode


def resolve_root_uuid_and_attempt(profile_data: dict, options: dict) -> tuple[UUID, str]:
    pins = profile_data["stock_hashes"]
    raw_uuid = options.get("root_uuid") or pins["example_root_uuid"]
    root_uuid = UUID(str(raw_uuid))
    if options.get("attempt"):
        attempt = str(options["attempt"])
        if not attempt or any(c not in "0123456789abcdefABCDEF" for c in attempt):
            raise ValueError("attempt token override must be hexadecimal")
        if len(attempt) < 16:
            raise ValueError("attempt token override must be at least 16 hex characters")
        return root_uuid, attempt
    seed = str(pins.get("attempt", "g2sd-proto-0001"))
    return root_uuid, sha256(f"{seed}:{root_uuid}".encode()).hexdigest()[:32]


def _verify_shared_elf(output: Path, *, check_freestanding_dl: bool = False) -> None:
    with output.open("rb") as handle:
        elf = ELFFile(handle)
        if elf.header["e_machine"] != "EM_AARCH64" or elf.header["e_type"] != "ET_DYN":
            raise ValueError(f"{output.name} is not an AArch64 shared library")
        init_array = elf.get_section_by_name(".init_array")
        if init_array is None or init_array["sh_size"] == 0:
            raise ValueError(f"{output.name} is missing its constructor")
        for segment in elf.iter_segments():
            if segment["p_type"] == "PT_LOAD" and (segment["p_flags"] & 0x3) == 0x3:
                raise ValueError(f"{output.name} violates W^X (writable+executable segment)")
        dynamic = elf.get_section_by_name(".dynamic")
        if dynamic is not None:
            needed = [tag.needed for tag in dynamic.iter_tags() if tag.entry.d_tag == "DT_NEEDED"]
            if needed:
                raise ValueError(f"{output.name} has unexpected DT_NEEDED: {needed!r}")
        if check_freestanding_dl:
            dynsym = elf.get_section_by_name(".dynsym")
            if dynsym is None:
                raise ValueError(f"{output.name} is missing .dynsym")
            imports = sorted(
                sym.name for sym in dynsym.iter_symbols()
                if sym.name and sym["st_shndx"] == "SHN_UNDEF"
            )
            if imports not in (["dlopen", "dlsym"], ["dlsym"]):
                raise ValueError(f"{output.name} imports unexpected symbols: {imports!r}")


def _compile_preload(
    zig: Path,
    source: Path,
    output: Path,
    work_dir: Path,
    *,
    check_freestanding_dl: bool = False,
) -> bytes:
    os.environ.setdefault("ZIG_LOCAL_CACHE_DIR", str(work_dir / "zig-local"))
    os.environ.setdefault("ZIG_GLOBAL_CACHE_DIR", str(work_dir / "zig-global"))
    data = compile_shared_aarch64(zig, source, output, soname=output.name)
    _verify_shared_elf(output, check_freestanding_dl=check_freestanding_dl)
    if not data.startswith(b"\x7fELF"):
        raise ValueError(f"{output.name} is not an ELF binary")
    output.chmod(0o644)
    return data


def build_companion_bundle(
    profile_data: dict,
    build_profile: G2BuildProfile,
    out_dir: Path,
    work_dir: Path,
    options: dict,
    *,
    stock_fdt_path: Path | None = None,
    media_storage_path: Path | None = None,
    fstab_path: Path | None = None,
) -> dict:
    """Build host-compilable G2 companion artifacts without claiming kernel Image readiness."""
    pins = profile_data["stock_hashes"]
    out_dir.mkdir(parents=True, exist_ok=True)
    work_dir.mkdir(parents=True, exist_ok=True)

    root_uuid, attempt = resolve_root_uuid_and_attempt(profile_data, options)
    selinux_mode = resolve_selinux_mode(options, profile_data)
    autoboot_enabled = resolve_autoboot_option(options)
    custom_os_hook, odji_menu_enabled = resolve_g2_hooks(options, profile_data)

    need_zig = bool(custom_os_hook is not None or odji_menu_enabled or autoboot_enabled)
    zig = find_zig(options.get("zig")) if need_zig else None

    output_files: dict[str, Path] = {}
    manifest: dict = {
        "scope": f"G2 build {build_profile.build_incremental} companion artifacts (partial profile; no kernel Image/rootfs)",
        "profile": profile_data.get("id", "g2-19109"),
        "device": build_profile.device,
        "build": build_profile.build_incremental,
        "selinux": selinux_mode,
        "root_uuid": str(root_uuid),
        "attempt": attempt,
        "fixture_id": pins["fixture_id"],
        "subtree": pins["subtree_path"],
        "files": {},
        "checks": {},
    }

    if stock_fdt_path is not None:
        stock_fdt = Path(stock_fdt_path).read_bytes()
        forwarded_all = extract_forwarded_bootargs(stock_fdt)
        forwarded_keys = {token.split("=", 1)[0] for token in forwarded_all}
        missing_required = [
            key for key in profile_data.get("required_bootargs", ()) if key not in forwarded_keys
        ]
        if missing_required:
            raise ValueError(
                f"G2 stock FDT /chosen/bootargs lacks required bootargs: {', '.join(missing_required)}"
            )
        forwarded = filter_forwarded_bootargs(forwarded_all)
        bootargs = build_g2_bootargs(attempt, forwarded, selinux_mode)
        dtb, dtb_rep = build_sd_dtb(stock_fdt, bootargs, build_profile)
        staged = parse_fdt(dtb)
        if staged[DT_EMMC]["props"]["status"] != b"disabled\0":
            raise ValueError("staged G2 DTB did not disable internal eMMC")
        if staged[DT_SD]["props"]["status"] != b"okay\0":
            raise ValueError("staged G2 DTB changed SD status")
        if staged[DT_SDIO]["props"]["status"] != b"okay\0":
            raise ValueError("staged G2 DTB changed SDIO status")

        dtb_path = out_dir / "retail-ram.dtb"
        ba_path = out_dir / "bootargs"
        uuid_path = out_dir / "root_uuid"
        dtb_path.write_bytes(dtb)
        ba_path.write_text(bootargs + "\n", encoding="ascii")
        uuid_path.write_text(str(root_uuid) + "\n", encoding="ascii")
        output_files.update({
            "retail-ram.dtb": dtb_path,
            "bootargs": ba_path,
            "root_uuid": uuid_path,
        })
        manifest["bootargs"] = bootargs
        manifest["forwarded_bootargs"] = forwarded
        manifest["dtb"] = {
            "sha256": sha256_bytes(dtb),
            "bytes": len(dtb),
            "stock_normalized_sha256": normalized_fdt_sha256(stock_fdt),
            "report": dtb_rep,
        }
        manifest["checks"]["dtb_only_chosen_and_emmc_changed"] = True
        manifest["checks"]["dtb_eMMC_disabled"] = True
        manifest["checks"]["dtb_dwsd0_okay"] = True
        manifest["checks"]["dtb_dwsdio_okay"] = True

    if media_storage_path is not None or fstab_path is not None:
        cfg_dir = out_dir / "configs"
        cfg_dir.mkdir(exist_ok=True)
        if media_storage_path is not None:
            dvr_json = configs.generate_dvr_storage_json(Path(media_storage_path).read_bytes())
            dvr_path = cfg_dir / "media_storage_conf.json"
            dvr_path.write_bytes(dvr_json)
            output_files["configs/media_storage_conf.json"] = dvr_path
        if fstab_path is not None:
            vold_fstab = configs.generate_sd_vold_fstab(Path(fstab_path).read_bytes())
            vold_path = cfg_dir / "vold.fstab"
            vold_path.write_bytes(vold_fstab)
            output_files["configs/vold.fstab"] = vold_path

    if custom_os_hook is not None:
        assert zig is not None
        so_name = Path(custom_os_hook["preload"]).name
        so_path = out_dir / so_name
        so_bytes = _compile_preload(zig, TEMPLATES_DIR / "g2_custom_os.c", so_path, work_dir)
        output_files[so_name] = so_path
        manifest["custom_os_hook"] = {
            "service": custom_os_hook["service"],
            "carrier": custom_os_hook["carrier"],
            "preload": custom_os_hook["preload"],
            "preload_output": so_name,
            "preload_mode": "0644",
            "preload_sha256": sha256_bytes(so_bytes),
            "script": custom_os_hook["script"],
            "trigger": custom_os_hook["trigger"],
        }

    if odji_menu_enabled:
        assert zig is not None
        menu_name = Path(configs.ODJI_MENU_PRELOAD).name
        template = (TEMPLATES_DIR / "g2_odji_menu.c").read_text(encoding="utf-8")
        if "@BUILD@" not in template:
            raise ValueError("g2_odji_menu.c lacks @BUILD@ placeholder")
        build_inc = str(build_profile.build_incremental)
        if not build_inc.isdigit():
            raise ValueError(f"invalid G2 odji_menu build number: {build_inc!r}")
        rendered_src = template.replace("@BUILD@", build_inc)
        if "@BUILD@" in rendered_src:
            raise ValueError("g2_odji_menu.c placeholder was not rendered")
        src_path = work_dir / "g2_odji_menu.c"
        src_path.write_text(rendered_src, encoding="utf-8")
        menu_path = out_dir / menu_name
        menu_bytes = _compile_preload(
            zig, src_path, menu_path, work_dir, check_freestanding_dl=True
        )
        odji_dir = out_dir / "odji_menu"
        odji_dir.mkdir(parents=True, exist_ok=True)
        handoff_path = odji_dir / "custom_os_handoff.sh"
        handoff_bytes = (TEMPLATES_DIR / "g2_custom_os_handoff.sh").read_bytes().replace(
            b"\r\n", b"\n"
        )
        handoff_path.write_bytes(handoff_bytes)
        handoff_path.chmod(0o755)
        select_path = odji_dir / "odji_select.sh"
        select_bytes = (TEMPLATES_DIR / "g2_odji_select.sh").read_bytes().replace(
            b"\r\n", b"\n"
        )
        select_path.write_bytes(select_bytes)
        select_path.chmod(0o755)
        output_files[menu_name] = menu_path
        output_files["odji_menu/custom_os_handoff.sh"] = handoff_path
        output_files["odji_menu/odji_select.sh"] = select_path
        manifest["odji_menu"] = {
            "preload": configs.ODJI_MENU_PRELOAD,
            "preload_output": menu_name,
            "preload_mode": "0644",
            "preload_sha256": sha256_bytes(menu_bytes),
            "build": build_inc,
            "menu_targets": ["DuThemedControlsMainMenu", "DuThemedControlsMoreMenu"],
            "entries_dir": "/data/g2/os.d",
            "selection": "/data/g2/custom_os.selection",
            "note": "stock UI only; G2 CoreOutline layout (no CoreVerticalList_OnSetNoOfItems)",
            "scripts": {
                "handoff": {
                    "output": "odji_menu/custom_os_handoff.sh",
                    "target": "/data/g2/custom_os_handoff.sh",
                    "mode": "0755",
                    "sha256": sha256_bytes(handoff_bytes),
                },
                "select": {
                    "output": "odji_menu/odji_select.sh",
                    "target": "/data/g2/odji_select.sh",
                    "mode": "0755",
                    "sha256": sha256_bytes(select_bytes),
                },
            },
        }

    if autoboot_enabled:
        assert zig is not None
        autoboot_dir = out_dir / "autoboot"
        trigger_dir = autoboot_dir / "trigger"
        trigger_dir.mkdir(parents=True, exist_ok=True)
        so_path = autoboot_dir / "g2sd.so"
        so_bytes = _compile_preload(zig, TEMPLATES_DIR / "g2_autoboot.c", so_path, work_dir)
        rc_bytes = (TEMPLATES_DIR / "g2sd_boot.rc").read_bytes().replace(b"\r\n", b"\n")
        rc_path = autoboot_dir / "g2sd_boot.rc"
        rc_path.write_bytes(rc_bytes)
        rc_path.chmod(0o644)
        script_text = (TEMPLATES_DIR / "g2sd_autoboot.sh").read_text(encoding="utf-8")
        script_text = (
            script_text.replace("@ROOT_UUID@", str(root_uuid))
            .replace("@FIXTURE@", str(pins["fixture_id"]))
            .replace("@DEVICE@", build_profile.device)
            .replace("@BUILD@", build_profile.build_incremental)
        )
        for token in ("@ROOT_UUID@", "@FIXTURE@", "@DEVICE@", "@BUILD@"):
            if token in script_text:
                raise ValueError(f"G2 autoboot script placeholder was not rendered: {token}")
        script_bytes = script_text.encode("utf-8")
        script_path = autoboot_dir / "g2sd_autoboot.sh"
        script_path.write_bytes(script_bytes)
        script_path.chmod(0o755)
        trigger_payload = AUTOBOOT_TRIGGER_PAYLOAD
        trigger_tag = f"upgrade_tag:client_saved_cmd_size\nvalue:0x{len(trigger_payload):x}\n"
        tag_path = trigger_dir / "upgrade_info"
        block_path = trigger_dir / "UP_INFO_BLK_UP_TEST_SAVED_CMD"
        tag_path.write_text(trigger_tag, encoding="ascii")
        tag_path.chmod(0o600)
        block_path.write_text(trigger_payload, encoding="ascii")
        block_path.chmod(0o600)
        output_files.update({
            "autoboot/g2sd.so": so_path,
            "autoboot/g2sd_boot.rc": rc_path,
            "autoboot/g2sd_autoboot.sh": script_path,
            "autoboot/trigger/upgrade_info": tag_path,
            "autoboot/trigger/UP_INFO_BLK_UP_TEST_SAVED_CMD": block_path,
        })
        manifest["autoboot"] = {
            "mode": "cache-trigger",
            "device": build_profile.device,
            "build": build_profile.build_incremental,
            "root_uuid": str(root_uuid),
            "fixture_id": pins["fixture_id"],
            "trigger_payload": trigger_payload,
            "trigger_tag": trigger_tag,
            "note": AUTOBOOT_NOTE,
            "files": {
                "g2sd.so": {
                    "source": "autoboot/g2sd.so",
                    "target": "/vendor/g2sd.so",
                    "mode": "0644",
                    "bytes": len(so_bytes),
                    "sha256": sha256_bytes(so_bytes),
                },
                "g2sd_boot.rc": {
                    "source": "autoboot/g2sd_boot.rc",
                    "target": "/vendor/g2sd_boot.rc",
                    "mode": "0644",
                    "bytes": len(rc_bytes),
                    "sha256": sha256_bytes(rc_bytes),
                },
                "g2sd_autoboot.sh": {
                    "source": "autoboot/g2sd_autoboot.sh",
                    "target": "/vendor/g2sd_autoboot.sh",
                    "mode": "0755",
                    "bytes": len(script_bytes),
                    "sha256": sha256_bytes(script_bytes),
                },
            },
            "trigger_files": {
                "upgrade_info": {
                    "source": "autoboot/trigger/upgrade_info",
                    "target": "/cache/upgrade_test/upgrade_info",
                    "mode": "0600",
                    "bytes": len(trigger_tag.encode("ascii")),
                    "sha256": sha256_bytes(trigger_tag.encode("ascii")),
                },
                "UP_INFO_BLK_UP_TEST_SAVED_CMD": {
                    "source": "autoboot/trigger/UP_INFO_BLK_UP_TEST_SAVED_CMD",
                    "target": "/cache/upgrade_test/UP_INFO_BLK_UP_TEST_SAVED_CMD",
                    "mode": "0600",
                    "bytes": len(trigger_payload.encode("ascii")),
                    "sha256": sha256_bytes(trigger_payload.encode("ascii")),
                },
            },
        }

    for rel, path in sorted(output_files.items()):
        manifest["files"][rel] = {
            "bytes": path.stat().st_size,
            "sha256": sha256_file(path),
        }

    manifest_path = out_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    checksum_lines = [
        f"{sha256_file(path)}  {rel}"
        for rel, path in sorted(output_files.items())
    ]
    checksum_lines.append(f"{sha256_file(manifest_path)}  manifest.json")
    checksums_path = out_dir / "checksums.sha256"
    checksums_path.write_text("\n".join(checksum_lines) + "\n", encoding="utf-8")
    output_files["manifest.json"] = manifest_path
    output_files["checksums.sha256"] = checksums_path

    return {"manifest": manifest, "files": output_files}
