"""N3 boot-payload assembly: Image, DTB, configs and initramfs rootfs.

Adapted from the working N3 prototype (build_payload.py) and the N3-adapted
earlynerd/second-sight (MIT) builder. Copyright (c) 2026 Second Sight
contributors; see plugins/n3/NOTICE.md.

All stock artifacts are supplied by the user and SHA-256 verified against the
loaded profile; nothing proprietary is embedded in this package.
"""

from __future__ import annotations

import json
import os
import urllib.request
from hashlib import sha256
from pathlib import Path
from uuid import UUID

from elftools.elf.elffile import ELFFile

from ...core.artifacts import sha256_bytes, sha256_file
from ...core.cpio import pack_newc_gzip, read_cpio_newc
from . import configs
from .constants import ALPINE_INITRAMFS_URL, BuildProfile
from .fdt import (
    build_sd_dtb,
    extract_forwarded_bootargs,
    normalized_fdt_sha256,
    parse_fdt,
)
from .kernel_build import build_kernel_image
from .runtime_selinux import build_runtime_selinux, output_names as runtime_selinux_output_names
from .stock import StockPaths, load_stock
from .zig_tools import compile_shared_aarch64, compile_static_aarch64, find_zig


PACKAGE_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = PACKAGE_DIR / "templates"

# Deterministic placeholder used only for the optional assembler parity check.
PLACEHOLDER_UUID = UUID("6e33524f-4f54-4430-8000-000000002902")
EXPECTED_PARITY_SHA256 = "b8a9e5952c38238a22970b736d7fbdcfb2ff2ea55a5018b30a9fe4101793ce02"
SELINUX_MODES = ("permissive", "enforcing")
AUTOBOOT_TRIGGER_PAYLOAD = (
    "/system/bin/setprop ctl.loadrc /vendor/n3sd_boot.rc; "
    "/system/bin/setprop dji.n3sd.boot 1; : upgrade_test"
)
DROPPED_FORWARDED_BOOTARG_PREFIXES = (
    "chip_sn=", "board_sn=", "production_sn=", "wifi_key=",
)
AUTOBOOT_NOTE = "stock /cache/upgrade_test trigger; no default.prop change"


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


def filter_forwarded_bootargs(forwarded: list[str]) -> list[str]:
    """Keep only relevant, non-identifying hardware tokens from stock bootargs."""
    return [
        token for token in forwarded
        if not token.startswith(DROPPED_FORWARDED_BOOTARG_PREFIXES)
    ]


def resolve_autoboot_option(options: dict) -> bool:
    """Return whether the optional N3 persistent cache-trigger autoboot bundle is built."""
    if "autoboot" not in options:
        return False
    return _parse_bool_option(options["autoboot"], "autoboot")


def resolve_odji_menu_option(options: dict) -> bool:
    """Return whether the optional stock-menu ODJI OS selector is built."""
    if "odji_menu" not in options:
        return False
    return _parse_bool_option(options["odji_menu"], "odji_menu")


def resolve_runtime_selinux_option(options: dict) -> bool:
    """Return whether the optional N3 runtime SELinux helper bundle is built."""
    if "runtime_selinux" not in options:
        return False
    return _parse_bool_option(options["runtime_selinux"], "runtime_selinux")


def resolve_n3_hooks(options: dict, profile_data: dict) -> tuple[dict | None, bool]:
    """Resolve the N3 custom-OS handoff hook and stock-menu ODJI selector options.

    ``odji_menu=1`` auto-enables the profile's generic custom-OS handoff hook so
    the selected entry is dispatched on the next boot; combining it with an
    explicit conflicting hook/overlay disable fails closed.
    """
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
    """Select the N3 boot SELinux mode; permissive is the SD modding default.

    ``--option selinux=enforcing`` (or ``"selinux": "enforcing"`` in a profile)
    builds the stock-parity release payload. Unknown values fail closed.
    """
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


def build_n3_bootargs(attempt: str, forwarded: list[str], selinux_mode: str) -> str:
    if selinux_mode not in SELINUX_MODES:
        raise ValueError(f"invalid selinux mode: {selinux_mode!r}")
    selinux_tokens = []
    if selinux_mode == "enforcing":
        selinux_tokens.append("enforcing=1")
    selinux_tokens += [
        "security=selinux",
        "audit=1",
        f"androidboot.selinux={selinux_mode}",
    ]
    return " ".join([
        "earlycon=uart8250,mmio32,0xf8020000",
        "no_console_suspend",
        "console=secS0",
        "921600",
        "rdinit=/init",
        "maxcpus=4",
        "loglevel=8",
        f"n3_attempt={attempt}",
        "initcall_blacklist=kpanic_init,dji_minidump_init",
        *selinux_tokens,
        "androidboot.init_rc=/sdsvc.x",
        "panic=3",
        "splashboot=zv900",
        "androidboot.hardware=e3t",
        *filter_forwarded_bootargs(forwarded),
    ])


def _load_alpine_initramfs(paths: StockPaths, work_dir: Path) -> bytes:
    if paths.alpine_initramfs is not None:
        return paths.alpine_initramfs.read_bytes()
    cache = work_dir / "alpine-initramfs-virt-aarch64"
    if not cache.is_file():
        cache.parent.mkdir(parents=True, exist_ok=True)
        try:
            with urllib.request.urlopen(ALPINE_INITRAMFS_URL, timeout=60) as response:
                cache.write_bytes(response.read())
        except OSError as exc:
            raise RuntimeError(
                "Alpine initramfs-virt (open-source BusyBox/musl) is not present in "
                f"{paths.stock_dir} and could not be downloaded from {ALPINE_INITRAMFS_URL}: {exc}. "
                "Place alpine-initramfs-virt-aarch64 in the stock directory or pass "
                "--option alpine_initramfs=/path/to/initramfs-virt."
            ) from exc
    return cache.read_bytes()


def _compile_static(zig: Path, source: Path, output: Path, work_dir: Path) -> bytes:
    # Keep Zig caches inside the caller-provided work directory.
    os.environ.setdefault("ZIG_LOCAL_CACHE_DIR", str(work_dir / "zig-local"))
    os.environ.setdefault("ZIG_GLOBAL_CACHE_DIR", str(work_dir / "zig-global"))
    return compile_static_aarch64(zig, source, output)


def _compile_autoboot_preload(zig: Path, output: Path, work_dir: Path) -> bytes:
    os.environ.setdefault("ZIG_LOCAL_CACHE_DIR", str(work_dir / "zig-local"))
    os.environ.setdefault("ZIG_GLOBAL_CACHE_DIR", str(work_dir / "zig-global"))
    data = compile_shared_aarch64(
        zig, TEMPLATES_DIR / "n3_autoboot.c", output,
        soname=output.name,
    )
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
    if not data.startswith(b"\x7fELF"):
        raise ValueError(f"{output.name} is not an ELF binary")
    output.chmod(0o644)
    return data


def _compile_odji_menu_preload(
    zig: Path, output: Path, work_dir: Path, build_incremental: str
) -> bytes:
    os.environ.setdefault("ZIG_LOCAL_CACHE_DIR", str(work_dir / "zig-local"))
    os.environ.setdefault("ZIG_GLOBAL_CACHE_DIR", str(work_dir / "zig-global"))
    template = (TEMPLATES_DIR / "n3_odji_menu.c").read_text(encoding="utf-8")
    if "@BUILD@" not in template:
        raise ValueError("n3_odji_menu.c lacks @BUILD@ placeholder")
    rendered = template.replace("@BUILD@", build_incremental)
    if "@BUILD@" in rendered or not build_incremental.isdigit():
        raise ValueError("invalid N3 odji_menu build placeholder")
    source = work_dir / "n3_odji_menu.c"
    source.write_text(rendered, encoding="utf-8")
    data = compile_shared_aarch64(
        zig, source, output, soname=output.name
    )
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
        dynsym = elf.get_section_by_name(".dynsym")
        if dynsym is None:
            raise ValueError(f"{output.name} is missing .dynsym")
        imports = sorted(
            sym.name for sym in dynsym.iter_symbols()
            if sym.name and sym["st_shndx"] == "SHN_UNDEF"
        )
        if imports not in (["dlopen", "dlsym"], ["dlsym"]):
            raise ValueError(f"{output.name} imports unexpected symbols: {imports!r}")
    if not data.startswith(b"\x7fELF"):
        raise ValueError(f"{output.name} is not an ELF binary")
    output.chmod(0o644)
    return data


def _compile_custom_os_preload(zig: Path, output: Path, work_dir: Path) -> bytes:
    os.environ.setdefault("ZIG_LOCAL_CACHE_DIR", str(work_dir / "zig-local"))
    os.environ.setdefault("ZIG_GLOBAL_CACHE_DIR", str(work_dir / "zig-global"))
    data = compile_shared_aarch64(
        zig, TEMPLATES_DIR / "n3_custom_os.c", output,
        soname=output.name,
    )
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
    if not data.startswith(b"\x7fELF"):
        raise ValueError(f"{output.name} is not an ELF binary")
    output.chmod(0o644)
    return data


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
    seed = str(pins.get("attempt", "n3sd-proto-0001"))
    return root_uuid, sha256(f"{seed}:{root_uuid}".encode()).hexdigest()[:32]


def build_payload(
    profile_data: dict,
    build_profile: BuildProfile,
    paths: StockPaths,
    out_dir: Path,
    work_dir: Path,
    options: dict,
) -> dict:
    """Build the N3 payload and return a manifest plus output path map."""
    pins = profile_data["stock_hashes"]
    out_dir.mkdir(parents=True, exist_ok=True)
    work_dir.mkdir(parents=True, exist_ok=True)
    stock = load_stock(paths, profile_data, build_profile)

    zig = find_zig(options.get("zig"))
    root_uuid, attempt = resolve_root_uuid_and_attempt(profile_data, options)
    selinux_mode = resolve_selinux_mode(options, profile_data)
    autoboot_enabled = resolve_autoboot_option(options)
    custom_os_hook, odji_menu_enabled = resolve_n3_hooks(options, profile_data)
    runtime_selinux_enabled = resolve_runtime_selinux_option(options)

    warm = paths.warm_kernel.read_bytes()
    capture = paths.init_capture.read_bytes()
    stock_fdt = paths.stock_fdt.read_bytes()

    # 1. Optional assembler parity check against the validated N3 prototype hash.
    parity_enabled = str(options.get("verify_parity", "1")).lower() not in {"0", "false", "no"}
    parity_sha = None
    if parity_enabled:
        sub11_attempt = sha256(
            (build_profile.build_incremental + build_profile.init_text_sha256).encode()
        ).hexdigest()[:16]
        parity_img, _, _ = build_kernel_image(
            warm, capture, PLACEHOLDER_UUID, sub11_attempt, zig, profile=build_profile
        )
        parity_sha = sha256_bytes(parity_img)
        if parity_sha != EXPECTED_PARITY_SHA256:
            raise ValueError(
                f"Zig parity mismatch: {parity_sha} != {EXPECTED_PARITY_SHA256}"
            )

    # 2. Real Image with the selected N3ROOT UUID and attempt token.
    image, _, kernel_report = build_kernel_image(
        warm, capture, root_uuid, attempt, zig, profile=build_profile
    )
    if len(image) != build_profile.layout.image_size:
        raise ValueError("rebuilt kernel Image has unexpected size")
    image_path = out_dir / "Image"
    image_path.write_bytes(image)

    # 3. Bootargs + DTB (only /chosen and eMMC node change).
    forwarded_all = extract_forwarded_bootargs(stock_fdt)
    forwarded_keys = {token.split("=", 1)[0] for token in forwarded_all}
    missing_required = [
        key for key in profile_data.get("required_bootargs", ()) if key not in forwarded_keys
    ]
    if missing_required:
        raise ValueError(
            f"stock FDT /chosen/bootargs lacks required bootargs: {', '.join(missing_required)}"
        )
    forwarded = filter_forwarded_bootargs(forwarded_all)
    bootargs = build_n3_bootargs(attempt, forwarded, selinux_mode)
    dtb, dtb_rep = build_sd_dtb(stock_fdt, bootargs, profile=build_profile)
    staged = parse_fdt(dtb)
    stock_nodes = parse_fdt(stock_fdt)
    if staged["/chosen"]["props"]["bootargs"].rstrip(b"\0").decode() != bootargs:
        raise ValueError("staged DTB bootargs mismatch")
    if staged["/soc/ahb@f0000000/dwmmc0@f9300000"]["props"].get("status", b"").rstrip(b"\0").decode() != "disabled":
        raise ValueError("staged DTB did not disable internal eMMC")
    if staged["/soc/ahb@f0000000/dwsd0@f9304000"]["props"].get("status", b"").rstrip(b"\0").decode() != "okay":
        raise ValueError("staged DTB changed SD controller status")
    if not all(
        staged[path] == stock_nodes[path]
        for path in stock_nodes
        if path not in ("/chosen", "/soc/ahb@f0000000/dwmmc0@f9300000")
    ):
        raise ValueError("staged DTB changed nodes other than /chosen and eMMC")
    if normalized_fdt_sha256(stock_fdt) != pins["stock_fdt_normalized_sha256"]:
        raise ValueError("stock FDT normalized SHA-256 mismatch")
    (out_dir / "retail-ram.dtb").write_bytes(dtb)
    (out_dir / "bootargs").write_text(bootargs + "\n", encoding="ascii")
    (out_dir / "root_uuid").write_text(str(root_uuid) + "\n", encoding="ascii")

    # 4. N3 configs + bootstrap rendered with the selected UUID and attempt.
    sdsvc = configs.generate_sdsvc(
        stock, profile_data, custom_os=custom_os_hook, odji_menu=odji_menu_enabled
    )
    dvr = configs.generate_dvr_storage_json(stock)
    sd_fstab, vold_fstab, early_rc = configs.generate_fstab_files(stock, TEMPLATES_DIR)
    bootstrap = configs.render_bootstrap(
        sdsvc, sd_fstab, early_rc, dvr, stock, TEMPLATES_DIR, profile_data,
        root_uuid=str(root_uuid), attempt=attempt,
    )
    if str(root_uuid).encode() not in bootstrap or attempt.encode() not in bootstrap:
        raise ValueError("rendered bootstrap lacks root UUID or attempt token")
    if b"@ROOT_UUID@" in bootstrap or b"@ATTEMPT@" in bootstrap:
        raise ValueError("rendered bootstrap still contains placeholders")

    cfg_dir = out_dir / "configs"
    cfg_dir.mkdir(exist_ok=True)
    files_cfg = {
        "sdsvc.x": sdsvc,
        "fstab.e3t": sd_fstab,
        "vold.fstab": vold_fstab,
        "init.mount.rc": early_rc,
        "media_storage_conf.json": dvr,
        "sd_android_bootstrap.sh": bootstrap,
        "sd_android_vold.sh": (TEMPLATES_DIR / "sd_android_vold.sh").read_bytes().replace(b"\r\n", b"\n"),
        "sd_android_vendor.sh": (TEMPLATES_DIR / "sd_android_vendor.sh").read_bytes().replace(b"\r\n", b"\n"),
        "n3-vold.fstab": vold_fstab,
    }
    for name, data in files_cfg.items():
        (cfg_dir / name).write_bytes(data)

    stock_contexts = stock["plat_file_contexts"].decode("utf-8")
    oldctx = "/mnt/media_rw(/.*)?\t\tu:object_r:mnt_media_rw_file:s0\n"
    if stock_contexts.count(oldctx) != 1:
        raise ValueError("stock plat_file_contexts lacks unique /mnt/media_rw rule")
    file_contexts = stock_contexts.replace(
        oldctx, oldctx + "/mnt/media_rw/sdcard0\t\tu:object_r:tmpfs:s0\n", 1
    ).encode("utf-8")

    # 5. Compile static AArch64 helpers with Zig.
    sd_mount_path = out_dir / "sd-mount"
    sd_mount = _compile_static(
        zig, TEMPLATES_DIR / "sd_android_mount.c", sd_mount_path, work_dir
    )
    n3dm_path = out_dir / "n3dm"
    n3dm = _compile_static(zig, TEMPLATES_DIR / "n3dm.c", n3dm_path, work_dir)
    custom_os_so = None
    custom_os_so_name = None
    if custom_os_hook is not None:
        custom_os_so_name = Path(custom_os_hook["preload"]).name
        custom_os_so = _compile_custom_os_preload(
            zig, out_dir / custom_os_so_name, work_dir
        )
    odji_menu_so = None
    odji_menu_so_name = Path(configs.ODJI_MENU_PRELOAD).name
    odji_menu_outputs: dict[str, Path] = {}
    if odji_menu_enabled:
        odji_menu_so = _compile_odji_menu_preload(
            zig, out_dir / odji_menu_so_name, work_dir,
            str(build_profile.build_incremental),
        )
        odji_dir = out_dir / "odji_menu"
        odji_dir.mkdir(parents=True, exist_ok=True)
        handoff_path = odji_dir / "custom_os_handoff.sh"
        handoff_bytes = (TEMPLATES_DIR / "n3_custom_os_handoff.sh").read_bytes().replace(
            b"\r\n", b"\n"
        )
        handoff_path.write_bytes(handoff_bytes)
        handoff_path.chmod(0o755)
        select_path = odji_dir / "odji_select.sh"
        select_bytes = (TEMPLATES_DIR / "n3_odji_select.sh").read_bytes().replace(
            b"\r\n", b"\n"
        )
        select_path.write_bytes(select_bytes)
        select_path.chmod(0o755)
        odji_menu_outputs = {
            "odji_menu/custom_os_handoff.sh": handoff_path,
            "odji_menu/odji_select.sh": select_path,
        }

    runtime_selinux_outputs: dict[str, Path] = {}
    runtime_selinux_manifest = None
    if runtime_selinux_enabled:
        runtime_selinux_outputs, runtime_selinux_manifest = build_runtime_selinux(
            zig=zig,
            templates_dir=TEMPLATES_DIR,
            out_dir=out_dir,
            work_dir=work_dir,
            stock=stock,
            build_profile=build_profile,
            profile_data=profile_data,
            root_uuid=root_uuid,
        )
        if set(runtime_selinux_outputs) != set(runtime_selinux_output_names()):
            raise ValueError("runtime SELinux output set mismatch")

    # 6. Extract open-source Alpine busybox/musl from cached/downloaded initramfs.
    alpine_entries = read_cpio_newc(_load_alpine_initramfs(paths, work_dir))
    try:
        busybox = alpine_entries["bin/busybox"][1]
        musl = alpine_entries["lib/ld-musl-aarch64.so.1"][1]
    except KeyError as exc:
        raise ValueError(f"Alpine initramfs missing expected member: {exc}") from exc
    if busybox[:4] != b"\x7fELF" or musl[:4] != b"\x7fELF":
        raise ValueError("Alpine busybox/musl are not ELF binaries")
    logo = stock["logo"]
    if sha256_bytes(logo) != pins["stock_logo_sha256"]:
        raise ValueError("stock logo SHA-256 mismatch")

    # 7. Pack deterministic rootfs.cpio.gz.
    entries = [
        ("bin", 0o040755, b"", (0, 0)),
        ("bin/busybox", 0o100755, busybox, (0, 0)),
        ("lib", 0o040755, b"", (0, 0)),
        ("lib/ld-musl-aarch64.so.1", 0o100755, musl, (0, 0)),
        ("dev", 0o040755, b"", (0, 0)),
        ("dev/console", 0o020600, b"", (5, 1)),
        ("dev/kmsg", 0o020600, b"", (1, 11)),
        ("proc", 0o040755, b"", (0, 0)),
        ("sys", 0o040755, b"", (0, 0)),
        ("newroot", 0o040755, b"", (0, 0)),
        ("n3card", 0o040755, b"", (0, 0)),
        ("n3readonly", 0o040755, b"", (0, 0)),
        ("init", 0o100755, bootstrap, (0, 0)),
        ("logo", 0o100644, logo, (0, 0)),
        ("bin/sd-mount", 0o100755, sd_mount, (0, 0)),
        ("n3dm", 0o100755, n3dm, (0, 0)),
        ("bin/sd-vold-setup", 0o100644, files_cfg["sd_android_vold.sh"], (0, 0)),
        ("bin/sd-vendor-setup", 0o100644, files_cfg["sd_android_vendor.sh"], (0, 0)),
        ("n3-plat_file_contexts", 0o100644, file_contexts, (0, 0)),
        ("n3-vold.fstab", 0o100644, vold_fstab, (0, 0)),
        ("n3-media_storage_conf.json", 0o100644, dvr, (0, 0)),
        ("n3-sdsvc.x", 0o100644, sdsvc, (0, 0)),
    ]
    archive = pack_newc_gzip(entries)
    (out_dir / "rootfs.cpio.gz").write_bytes(archive)
    parsed = read_cpio_newc(archive)
    if set(parsed) != {entry[0] for entry in entries}:
        raise ValueError("rootfs cpio readback member set mismatch")
    if parsed["init"][1] != bootstrap or parsed["bin/sd-mount"][1] != sd_mount:
        raise ValueError("rootfs cpio readback payload mismatch")
    if parsed["n3dm"][1] != n3dm or parsed["n3-plat_file_contexts"][1] != file_contexts:
        raise ValueError("rootfs cpio readback helper mismatch")
    if parsed["dev/console"][0] != 0o020600 or parsed["lib/ld-musl-aarch64.so.1"][1] != musl:
        raise ValueError("rootfs cpio readback mode/library mismatch")
    if "vendor/firmware/iris" in parsed:
        raise ValueError("unexpected G3 iris firmware member in N3 initramfs")

    autoboot_manifest = None
    autoboot_file_specs = {}
    if autoboot_enabled:
        autoboot_dir = out_dir / "autoboot"
        trigger_dir = autoboot_dir / "trigger"
        trigger_dir.mkdir(parents=True, exist_ok=True)
        so_path = autoboot_dir / "n3sd.so"
        so_bytes = _compile_autoboot_preload(zig, so_path, work_dir)
        rc_bytes = (TEMPLATES_DIR / "n3sd_boot.rc").read_bytes().replace(b"\r\n", b"\n")
        (autoboot_dir / "n3sd_boot.rc").write_bytes(rc_bytes)
        script_text = (TEMPLATES_DIR / "n3sd_autoboot.sh").read_text(encoding="utf-8")
        script_text = script_text.replace("@ROOT_UUID@", str(root_uuid))
        script_text = script_text.replace("@FIXTURE@", str(pins["fixture_id"]))
        device_name = str(profile_data["device"])
        script_text = script_text.replace("@DEVICE@", device_name)
        script_text = script_text.replace("@BUILD@", str(build_profile.build_incremental))
        for token in ("@ROOT_UUID@", "@FIXTURE@", "@DEVICE@", "@BUILD@"):
            if token in script_text:
                raise ValueError(f"autoboot script placeholder was not rendered: {token}")
        script_bytes = script_text.encode("utf-8")
        script_path = autoboot_dir / "n3sd_autoboot.sh"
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
        autoboot_manifest = {
            "mode": "cache-trigger",
            "device": device_name,
            "build": build_profile.build_incremental,
            "root_uuid": str(root_uuid),
            "fixture_id": pins["fixture_id"],
            "trigger_payload": trigger_payload,
            "trigger_tag": trigger_tag,
            "note": AUTOBOOT_NOTE,
            "files": {
                "n3sd.so": {
                    "source": "autoboot/n3sd.so",
                    "target": "/vendor/n3sd.so",
                    "mode": "0644",
                    "bytes": len(so_bytes),
                    "sha256": sha256_bytes(so_bytes),
                },
                "n3sd_boot.rc": {
                    "source": "autoboot/n3sd_boot.rc",
                    "target": "/vendor/n3sd_boot.rc",
                    "mode": "0644",
                    "bytes": len(rc_bytes),
                    "sha256": sha256_bytes(rc_bytes),
                },
                "n3sd_autoboot.sh": {
                    "source": "autoboot/n3sd_autoboot.sh",
                    "target": "/vendor/n3sd_autoboot.sh",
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
        autoboot_file_specs = {
            "autoboot/n3sd.so": so_path,
            "autoboot/n3sd_boot.rc": autoboot_dir / "n3sd_boot.rc",
            "autoboot/n3sd_autoboot.sh": script_path,
            "autoboot/trigger/upgrade_info": tag_path,
            "autoboot/trigger/UP_INFO_BLK_UP_TEST_SAVED_CMD": block_path,
        }

    payload_names = ("Image", "retail-ram.dtb", "rootfs.cpio.gz", "bootargs", "root_uuid")
    (out_dir / "payload.sha256").write_text(
        "".join(f"{sha256_file(out_dir / name)}  {name}\n" for name in payload_names),
        encoding="ascii",
    )

    manifest = {
        "scope": f"N3 build 29024 SD OS boot payload (real card UUID, {selinux_mode})",
        "selinux": selinux_mode,
        "root_uuid": str(root_uuid),
        "attempt": attempt,
        "fixture_id": pins["fixture_id"],
        "subtree": pins["subtree_path"],
        "bootargs": bootargs,
        "forwarded_bootargs": forwarded,
        "files": {},
        "kernel": {
            "image_sha256": sha256_bytes(image),
            "image_bytes": len(image),
            "build": kernel_report,
        },
        "dtb": {
            "sha256": sha256_bytes(dtb),
            "bytes": len(dtb),
            "stock_normalized_sha256": normalized_fdt_sha256(stock_fdt),
            "report": dtb_rep,
        },
        "initramfs": {
            "sha256": sha256_bytes(archive),
            "bytes": len(archive),
            "bootstrap_sha256": sha256_bytes(bootstrap),
            "sd_mount_sha256": sha256_bytes(sd_mount),
            "n3dm_sha256": sha256_bytes(n3dm),
            "plat_file_contexts_sha256": sha256_bytes(file_contexts),
            "busybox_sha256": sha256_bytes(busybox),
            "musl_sha256": sha256_bytes(musl),
            "logo_sha256": sha256_bytes(logo),
            "sdsvc_sha256": sha256_bytes(sdsvc),
            "vold_fstab_sha256": sha256_bytes(vold_fstab),
            "media_storage_conf_sha256": sha256_bytes(dvr),
            "sd_vold_setup_sha256": sha256_bytes(files_cfg["sd_android_vold.sh"]),
            "sd_vendor_setup_sha256": sha256_bytes(files_cfg["sd_android_vendor.sh"]),
        },
        "zig_parity_sha256": parity_sha,
        "checks": {
            "zig_parity_ok": parity_sha == EXPECTED_PARITY_SHA256 if parity_enabled else None,
            "dtb_only_chosen_and_emmc_changed": True,
            "dtb_eMMC_disabled": True,
            "dtb_dwsd0_okay": True,
            "bootstrap_real_uuid": True,
            "initramfs_readback_ok": True,
        },
    }
    if custom_os_hook is not None:
        manifest["custom_os_hook"] = {
            "service": custom_os_hook["service"],
            "carrier": custom_os_hook["carrier"],
            "preload": custom_os_hook["preload"],
            "preload_output": custom_os_so_name,
            "preload_mode": "0644",
            "preload_sha256": sha256_bytes(custom_os_so or b""),
            "script": custom_os_hook["script"],
            "trigger": custom_os_hook["trigger"],
            "stock_ui_fallback": "on boot arms dji.glasses_service=1 before sd_os_handoff",
        }
    if autoboot_manifest is not None:
        manifest["autoboot"] = autoboot_manifest
    if runtime_selinux_manifest is not None:
        manifest["runtime_selinux"] = runtime_selinux_manifest
    if odji_menu_enabled:
        manifest["odji_menu"] = {
            "preload": configs.ODJI_MENU_PRELOAD,
            "preload_output": odji_menu_so_name,
            "preload_mode": "0644",
            "preload_sha256": sha256_bytes(odji_menu_so or b""),
            "build": str(build_profile.build_incremental),
            "menu_targets": ["DuThemedControlsMainMenu"],
            "entries_dir": "/data/n3/os.d",
            "selection": "/data/n3/custom_os.selection",
            "note": "stock UI only; custom OS UIs do not load this preload",
            "scripts": {
                "handoff": {
                    "output": "odji_menu/custom_os_handoff.sh",
                    "target": "/data/n3/custom_os_handoff.sh",
                    "mode": "0755",
                    "sha256": sha256_bytes(
                        (odji_menu_outputs["odji_menu/custom_os_handoff.sh"]).read_bytes()
                    ),
                },
                "select": {
                    "output": "odji_menu/odji_select.sh",
                    "target": "/data/n3/odji_select.sh",
                    "mode": "0755",
                    "sha256": sha256_bytes(
                        (odji_menu_outputs["odji_menu/odji_select.sh"]).read_bytes()
                    ),
                },
            },
        }
    for name in ("Image", "retail-ram.dtb", "rootfs.cpio.gz", "bootargs", "root_uuid", "sd-mount", "payload.sha256"):
        manifest["files"][name] = {
            "bytes": (out_dir / name).stat().st_size,
            "sha256": sha256_file(out_dir / name),
        }
    if custom_os_hook is not None:
        manifest["files"][custom_os_so_name] = {
            "bytes": (out_dir / custom_os_so_name).stat().st_size,
            "sha256": sha256_file(out_dir / custom_os_so_name),
        }
    if odji_menu_enabled:
        manifest["files"][odji_menu_so_name] = {
            "bytes": (out_dir / odji_menu_so_name).stat().st_size,
            "sha256": sha256_file(out_dir / odji_menu_so_name),
        }
    for name, path in autoboot_file_specs.items():
        manifest["files"][name] = {
            "bytes": path.stat().st_size,
            "sha256": sha256_file(path),
        }
    for name, path in odji_menu_outputs.items():
        manifest["files"][name] = {
            "bytes": path.stat().st_size,
            "sha256": sha256_file(path),
        }
    for name, path in runtime_selinux_outputs.items():
        manifest["files"][name] = {
            "bytes": path.stat().st_size,
            "sha256": sha256_file(path),
        }
    (out_dir / "manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    (out_dir / "payload-report.json").write_text(
        json.dumps(kernel_report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    lines = []
    checksum_names = [
        "Image", "retail-ram.dtb", "rootfs.cpio.gz", "bootargs", "root_uuid",
        "sd-mount", "payload.sha256", "manifest.json",
    ]
    if custom_os_hook is not None:
        checksum_names.append(custom_os_so_name)
    if odji_menu_enabled:
        checksum_names.append(odji_menu_so_name)
        checksum_names.extend(odji_menu_outputs)
    checksum_names.extend(runtime_selinux_outputs)
    checksum_names.extend(autoboot_file_specs)
    for name in checksum_names:
        lines.append(f"{sha256_file(out_dir / name)}  {name}")
    (out_dir / "checksums.sha256").write_text("\n".join(lines) + "\n", encoding="utf-8")

    output_files = {
        "Image": out_dir / "Image",
        "retail-ram.dtb": out_dir / "retail-ram.dtb",
        "rootfs.cpio.gz": out_dir / "rootfs.cpio.gz",
        "bootargs": out_dir / "bootargs",
        "root_uuid": out_dir / "root_uuid",
        "sd-mount": out_dir / "sd-mount",
        "n3dm": out_dir / "n3dm",
        "payload.sha256": out_dir / "payload.sha256",
        "manifest.json": out_dir / "manifest.json",
        "payload-report.json": out_dir / "payload-report.json",
        "checksums.sha256": out_dir / "checksums.sha256",
    }
    if custom_os_hook is not None:
        output_files[custom_os_so_name] = out_dir / custom_os_so_name
    if odji_menu_enabled:
        output_files[odji_menu_so_name] = out_dir / odji_menu_so_name
        output_files.update(odji_menu_outputs)
    output_files.update(runtime_selinux_outputs)
    for name, path in autoboot_file_specs.items():
        output_files[name] = path
    for name in files_cfg:
        output_files[f"configs/{name}"] = out_dir / "configs" / name
    return {"manifest": manifest, "files": output_files, "stock": stock}
