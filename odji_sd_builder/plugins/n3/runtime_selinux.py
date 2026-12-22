"""Optional N3 runtime SELinux helper build (host-only, opt-in).

Adapted from the reviewed/merged OpenDJI PR #92 approach (LAP87/OpenDJI,
MIT, Copyright (c) 2026 LAP87): a tiny freestanding kernel module writes the
enforce byte and returns -ECANCELED, while a 4 MiB labelled ext4 image and a
small dm-linear helper are provided for the upstream image workflow.

This builder variant is deliberately card-first: it emits host-only artifacts
and a device loader that mounts the SD card read-only and loads the module from
an ext4 file labelled system_file. It never writes /system or eMMC, and it does
not create the upstream tool's transient unauthenticated TCP shell.
"""

from __future__ import annotations

import os
import struct
import subprocess
import tempfile
from io import BytesIO
from pathlib import Path
from uuid import UUID, uuid5

from elftools.elf.elffile import ELFFile

from ...core.artifacts import sha256_bytes, sha256_file
from ...core.platform import find_tool

RUNTIME_DIR = "runtime_selinux"
MODULE_PERMISSIVE = f"{RUNTIME_DIR}/n3_selinux_permissive.ko"
MODULE_ENFORCING = f"{RUNTIME_DIR}/n3_selinux_enforcing.ko"
DMSLICE = f"{RUNTIME_DIR}/n3_selinux_dmslice"
IMAGE = f"{RUNTIME_DIR}/n3_selinux.img"
LOADER = f"{RUNTIME_DIR}/n3_selinux_load.sh"

IMAGE_BYTES = 4 << 20
IMAGE_LABEL = "n3_selinux"
MODULE_LABEL = "u:object_r:system_file:s0"
LOADER_LABEL = "u:object_r:system_data_file:s0"
DEFAULT_IMAGE_UUID = "6e333032-3429-4e33-9000-000000003392"
# Fixed timestamp for reproducible mke2fs/debugfs output (2023-11-14T22:13:20Z).
FAKE_TIME = 1700000000
UPSTREAM = {
    "repository": "https://github.com/LAP87/OpenDJI",
    "pull_request": 92,
    "commit": "971e737642731bb64bf52b5ad774a8abe1b562b9",
    "license": "MIT",
    "copyright": "Copyright (c) 2026 LAP87",
}


def output_names() -> tuple[str, ...]:
    return (MODULE_PERMISSIVE, MODULE_ENFORCING, DMSLICE, IMAGE, LOADER)


def _module_vermagic(stock: dict, expected_kernel_release: str) -> str:
    modules = stock.get("modules") or {}
    raw = modules.get("spi-slave-nrf52810-rx")
    if not isinstance(raw, (bytes, bytearray)):
        raise ValueError("stock module spi-slave-nrf52810-rx is missing")
    try:
        with BytesIO(raw) as handle:
            elf = ELFFile(handle)
            section = elf.get_section_by_name(".modinfo")
            if section is None:
                raise ValueError("stock module has no .modinfo section")
            entries = section.data().split(b"\0")
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"cannot read stock module vermagic: {exc}") from exc
    vermagic = ""
    for entry in entries:
        if entry.startswith(b"vermagic="):
            vermagic = entry[len(b"vermagic="):].decode("ascii", "strict").strip()
            break
    if not vermagic:
        raise ValueError("stock module .modinfo has no vermagic")
    if not vermagic.startswith(expected_kernel_release + " "):
        raise ValueError(
            f"stock module vermagic {vermagic!r} does not match kernel release "
            f"{expected_kernel_release!r}"
        )
    if not vermagic.endswith(" aarch64"):
        raise ValueError(f"stock module vermagic is not aarch64: {vermagic!r}")
    return vermagic


def _zig_env(work_dir: Path) -> dict[str, str]:
    return {
        **os.environ,
        "ZIG_LOCAL_CACHE_DIR": str(work_dir / "zig-local"),
        "ZIG_GLOBAL_CACHE_DIR": str(work_dir / "zig-global"),
    }


def _normalize_module_sections(path: Path) -> None:
    """Match the verified clang module layout for the arm64 loader.

    Zig's integrated assembler emits the required empty .plt placeholder as
    PROGBITS/WAX; upstream's clang build makes .plt SHT_NOBITS/WA. Patch the
    section header so generic module layout sees the same NOBITS placeholder
    as the verified upstream clang build.
    """
    with path.open("rb") as handle:
        elf = ELFFile(handle)
        shoff = int(elf.header["e_shoff"])
        entsize = int(elf.header["e_shentsize"])
        targets: dict[str, int] = {
            section.name: idx for idx, section in enumerate(elf.iter_sections())
            if section.name in {".plt", ".init.plt", ".text.ftrace_trampoline"}
        }
    if not {".plt", ".init.plt", ".text.ftrace_trampoline"} <= set(targets):
        raise ValueError(f"{path.name} lacks required arm64 module sections")
    data = bytearray(path.read_bytes())
    for name, idx in targets.items():
        off = shoff + idx * entsize
        if name == ".plt":
            struct.pack_into("<I", data, off + 4, 8)   # SHT_NOBITS
            struct.pack_into("<Q", data, off + 8, 0x3)  # SHF_ALLOC|SHF_WRITE
            struct.pack_into("<Q", data, off + 48, 1)   # sh_addralign
        elif name == ".text.ftrace_trampoline":
            struct.pack_into("<Q", data, off + 48, 4)
    path.write_bytes(data)


def _compile_module(
    zig: Path,
    template: Path,
    output: Path,
    enforce_value: str,
    vermagic: str,
    work_dir: Path,
) -> bytes:
    cmd = [
        str(zig), "cc", "-target", "aarch64-linux-musl",
        "-c", "-O2", "-g0", "-ffreestanding", "-fno-builtin", "-fno-pic",
        "-mgeneral-regs-only", "-ffixed-x18", "-fno-stack-protector",
        "-fno-common", "-fno-asynchronous-unwind-tables", "-fno-unwind-tables",
        "-fno-addrsig",
        f'-DENFORCE_VAL="{enforce_value}"',
        f'-DVERMAGIC="{vermagic}"',
        str(template), "-o", str(output),
    ]
    proc = subprocess.run(
        cmd, env=_zig_env(work_dir), capture_output=True, text=True, timeout=120
    )
    if proc.returncode != 0:
        raise ValueError(
            f"failed to compile runtime SELinux module ({enforce_value}):\n"
            f"{proc.stdout}{proc.stderr}"
        )
    _normalize_module_sections(output)
    data = output.read_bytes()
    if not data.startswith(b"\x7fELF"):
        raise ValueError(f"{output.name} is not an ELF object")
    with output.open("rb") as handle:
        elf = ELFFile(handle)
        if elf.header["e_machine"] != "EM_AARCH64" or elf.header["e_type"] != "ET_REL":
            raise ValueError(f"{output.name} is not an AArch64 relocatable object")
        if elf.get_section_by_name(".gnu.linkonce.this_module") is None:
            raise ValueError(f"{output.name} lacks .gnu.linkonce.this_module")
        modinfo = elf.get_section_by_name(".modinfo")
        if modinfo is None:
            raise ValueError(f"{output.name} lacks .modinfo")
        modinfo_data = modinfo.data()
        if f"vermagic={vermagic}".encode("ascii") + b"\0" not in modinfo_data:
            raise ValueError(f"{output.name} vermagic mismatch")
        if b"name=n3_selinux_mod\0" not in modinfo_data:
            raise ValueError(f"{output.name} module name mismatch")
    output.chmod(0o644)
    return data


def _compile_dmslice(zig: Path, template: Path, output: Path, work_dir: Path) -> bytes:
    from .zig_tools import compile_static_aarch64

    try:
        data = compile_static_aarch64(zig, template, output)
    except (subprocess.CalledProcessError, OSError) as exc:
        raise ValueError(f"failed to compile n3_selinux_dmslice: {exc}") from exc
    if not data.startswith(b"\x7fELF"):
        raise ValueError("n3_selinux_dmslice is not an ELF binary")
    with output.open("rb") as handle:
        elf = ELFFile(handle)
        if elf.header["e_machine"] != "EM_AARCH64" or elf.header["e_type"] != "ET_EXEC":
            raise ValueError("n3_selinux_dmslice is not a static AArch64 executable")
        if any(seg["p_type"] == "PT_INTERP" for seg in elf.iter_segments()):
            raise ValueError("n3_selinux_dmslice is dynamically linked")
    output.chmod(0o755)
    return data


def _run(
    cmd: list[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    what: str,
) -> subprocess.CompletedProcess:
    proc = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=120)
    if proc.returncode != 0:
        raise ValueError(f"{what} failed:\n{proc.stdout}{proc.stderr}")
    return proc


def _build_image(
    modules: list[tuple[Path, str]],
    output: Path,
    work_dir: Path,
    image_uuid: str = DEFAULT_IMAGE_UUID,
) -> bytes:
    mke2fs = find_tool("mke2fs") or find_tool("mkfs.ext4")
    debugfs = find_tool("debugfs")
    if not mke2fs or not debugfs:
        raise ValueError(
            "runtime_selinux=1 requires host e2fsprogs tools (mke2fs and debugfs)"
        )
    env = {**os.environ, "E2FSPROGS_FAKE_TIME": str(FAKE_TIME)}
    with tempfile.TemporaryDirectory(prefix="n3-runtime-selinux-", dir=str(work_dir)) as tmp:
        stage = Path(tmp) / "stage"
        stage.mkdir()
        os.utime(stage, (FAKE_TIME, FAKE_TIME))
        for source, name in modules:
            staged = stage / name
            staged.write_bytes(source.read_bytes())
            os.utime(staged, (FAKE_TIME, FAKE_TIME))
        output.unlink(missing_ok=True)
        features = "^has_journal,^metadata_csum,^64bit,^orphan_file"
        first = subprocess.run(
            [
                mke2fs, "-q", "-F", "-t", "ext4", "-b", "4096", "-O", features,
                "-I", "256", "-U", image_uuid,
                "-E", f"root_owner=0:0,hash_seed={image_uuid}", "-L", IMAGE_LABEL,
                "-d", str(stage), str(output), "4M",
            ],
            env=env, capture_output=True, text=True, timeout=120,
        )
        if first.returncode != 0:
            _run(
                [
                    mke2fs, "-q", "-F", "-t", "ext4", "-b", "4096",
                    "-O", "^has_journal,^metadata_csum,^64bit", "-I", "256",
                    "-U", image_uuid,
                    "-E", f"root_owner=0:0,hash_seed={image_uuid}", "-L", IMAGE_LABEL,
                    "-d", str(stage), str(output), "4M",
                ],
                env=env, what="mke2fs runtime SELinux image",
            )
        if output.stat().st_size != IMAGE_BYTES:
            raise ValueError(
                f"runtime SELinux image has unexpected size {output.stat().st_size}"
            )
        ctx = Path(tmp) / "selinux_ctx"
        ctx.write_bytes(MODULE_LABEL.encode("ascii") + b"\0")
        for entry in ["/", *[f"/{name}" for _, name in modules]]:
            _run(
                [debugfs, "-w", "-R", f"ea_set -f {ctx.name} {entry} security.selinux", str(output)],
                cwd=Path(tmp), env=env, what=f"debugfs ea_set {entry}",
            )
            _run(
                [debugfs, "-w", "-R", f"sif {entry} uid 0", str(output)],
                cwd=Path(tmp), env=env, what=f"debugfs uid {entry}",
            )
            _run(
                [debugfs, "-w", "-R", f"sif {entry} gid 0", str(output)],
                cwd=Path(tmp), env=env, what=f"debugfs gid {entry}",
            )
            if entry != "/":
                for field in ("atime", "ctime", "mtime", "crtime"):
                    _run(
                        [debugfs, "-w", "-R",
                         f"set_inode_field {entry} {field} @{FAKE_TIME}", str(output)],
                        cwd=Path(tmp), env=env,
                        what=f"debugfs {field} {entry}",
                    )
        for _, name in modules:
            listing = _run(
                [debugfs, "-R", f"ea_list /{name}", str(output)],
                env=env, what=f"debugfs ea_list /{name}",
            )
            if "security.selinux" not in listing.stdout or MODULE_LABEL not in listing.stdout:
                raise ValueError(f"runtime SELinux image label missing on /{name}")
            cat = subprocess.run(
                [debugfs, "-R", f"cat /{name}", str(output)],
                env=env, capture_output=True, timeout=60,
            )
            if cat.returncode != 0 or cat.stdout != (stage / name).read_bytes():
                raise ValueError(f"runtime SELinux image readback mismatch for /{name}")
        raw = output.read_bytes()
        label_at = 1024 + 0x78
        if raw[label_at:label_at + len(IMAGE_LABEL)] != IMAGE_LABEL.encode("ascii"):
            raise ValueError("runtime SELinux image label readback mismatch")
    output.chmod(0o644)
    return output.read_bytes()


def _render_loader(
    template: Path,
    output: Path,
    *,
    device: str,
    build: str,
    root_uuid: str,
    subtree: str,
) -> bytes:
    text = template.read_text(encoding="utf-8").replace("\r\n", "\n")
    subtree = subtree.lstrip("/")
    replacements = {
        "@DEVICE@": device,
        "@BUILD@": build,
        "@ROOT_UUID@": root_uuid,
        "@SUBTREE@": subtree,
    }
    for marker, value in replacements.items():
        text = text.replace(marker, value)
    for marker in replacements:
        if marker in text:
            raise ValueError(f"runtime SELinux loader still contains {marker}")
    data = text.encode("utf-8")
    output.write_bytes(data)
    output.chmod(0o755)
    return data


def build_runtime_selinux(
    *,
    zig: Path,
    templates_dir: Path,
    out_dir: Path,
    work_dir: Path,
    stock: dict,
    build_profile,
    profile_data: dict,
    root_uuid,
) -> tuple[dict[str, Path], dict]:
    """Build optional runtime SELinux helper artifacts (host-only)."""
    device = str(profile_data["device"])
    build = str(build_profile.build_incremental)
    kernel_release = str(build_profile.kernel_release)
    vermagic = _module_vermagic(stock, kernel_release)

    runtime_dir = out_dir / RUNTIME_DIR
    runtime_dir.mkdir(parents=True, exist_ok=True)
    permissive_path = out_dir / MODULE_PERMISSIVE
    enforcing_path = out_dir / MODULE_ENFORCING
    dmslice_path = out_dir / DMSLICE
    image_path = out_dir / IMAGE
    loader_path = out_dir / LOADER

    permissive = _compile_module(
        zig, templates_dir / "n3_selinux_mod.c", permissive_path, "0", vermagic, work_dir
    )
    enforcing = _compile_module(
        zig, templates_dir / "n3_selinux_mod.c", enforcing_path, "1", vermagic, work_dir
    )
    dmslice = _compile_dmslice(
        zig, templates_dir / "n3_selinux_dmslice.c", dmslice_path, work_dir
    )
    image_uuid = str(uuid5(UUID(str(root_uuid)),
                           f"odji-n3-runtime-selinux:{device}:{build}"))
    image = _build_image(
        [(permissive_path, "n3_selinux_permissive.ko"), (enforcing_path, "n3_selinux_enforcing.ko")],
        image_path,
        work_dir,
        image_uuid=image_uuid,
    )
    loader = _render_loader(
        templates_dir / "n3_selinux_load.sh",
        loader_path,
        device=device,
        build=build,
        root_uuid=str(root_uuid),
        subtree=str(build_profile.subtree_path),
    )

    files = {
        MODULE_PERMISSIVE: permissive_path,
        MODULE_ENFORCING: enforcing_path,
        DMSLICE: dmslice_path,
        IMAGE: image_path,
        LOADER: loader_path,
    }
    manifest = {
        "mode": "host-only-runtime-selinux",
        "device": device,
        "build": build,
        "root_uuid": str(root_uuid),
        "kernel_release": kernel_release,
        "vermagic": vermagic,
        "upstream": UPSTREAM,
        "module_label": MODULE_LABEL,
        "loader_label": LOADER_LABEL,
        "image_label": IMAGE_LABEL,
        "image_uuid": image_uuid,
        "card_dir": "/data/n3/runtime_selinux",
        "modules": {
            "permissive": {
                "output": MODULE_PERMISSIVE,
                "enforcing_value": "0",
                "mode": "0644",
                "label": MODULE_LABEL,
                "bytes": len(permissive),
                "sha256": sha256_bytes(permissive),
                "card_target": "/data/n3/runtime_selinux/n3_selinux_permissive.ko",
            },
            "enforcing": {
                "output": MODULE_ENFORCING,
                "enforcing_value": "1",
                "mode": "0644",
                "label": MODULE_LABEL,
                "bytes": len(enforcing),
                "sha256": sha256_bytes(enforcing),
                "card_target": "/data/n3/runtime_selinux/n3_selinux_enforcing.ko",
            },
        },
        "dmslice": {
            "output": DMSLICE,
            "mode": "0755",
            "bytes": len(dmslice),
            "sha256": sha256_bytes(dmslice),
        },
        "image": {
            "output": IMAGE,
            "mode": "0644",
            "bytes": len(image),
            "sha256": sha256_bytes(image),
            "label": IMAGE_LABEL,
            "uuid": image_uuid,
            "note": "upstream PR #92 format for a 4 MiB labelled ext4 image; card workflow uses the modules directly",
        },
        "loader": {
            "output": LOADER,
            "mode": "0755",
            "label": LOADER_LABEL,
            "bytes": len(loader),
            "sha256": sha256_bytes(loader),
            "usage": "sh n3_selinux_load.sh status|enable|disable",
            "card_target": "/data/n3/runtime_selinux/n3_selinux_load.sh",
        },
        "card_note": "copy modules and loader to /data/n3/runtime_selinux on N3ROOT; set security.selinux to module_label on the .ko files (loader_label on the script); the builder never writes the card or device",
        "safety": {
            "host_only_build": True,
            "writes_system": False,
            "writes_emmc": False,
            "tcp_shell": False,
            "note": "card-first loader mounts SD ext4 read-only; no /system or eMMC writes; upstream image/dmslice artifacts are emitted for compatibility but not written to eMMC",
        },
    }
    for name, path in files.items():
        if sha256_file(path) != manifest_for_file(name, manifest):
            raise ValueError(f"runtime SELinux manifest hash mismatch for {name}")
    return files, manifest


def manifest_for_file(name: str, manifest: dict) -> str:
    if name == MODULE_PERMISSIVE:
        return manifest["modules"]["permissive"]["sha256"]
    if name == MODULE_ENFORCING:
        return manifest["modules"]["enforcing"]["sha256"]
    if name == DMSLICE:
        return manifest["dmslice"]["sha256"]
    if name == IMAGE:
        return manifest["image"]["sha256"]
    if name == LOADER:
        return manifest["loader"]["sha256"]
    raise KeyError(name)
