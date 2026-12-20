"""Zig compiler discovery and cross-compilation helpers for AArch64 targets.

Adapted from earlynerd/second-sight (MIT), g3_sd_os/zig_tools.py.
Copyright (c) 2026 Second Sight contributors. See plugins/n3/NOTICE.md.
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

from elftools.elf.elffile import ELFFile
from elftools.elf.relocation import RelocationSection


def find_zig(explicit: Path | str | None = None) -> Path:
    """Locate a working Zig compiler executable."""
    if explicit:
        path = Path(explicit).expanduser().resolve()
        if not path.is_file():
            raise FileNotFoundError(f"Zig executable not found: {path}")
        return path
    env_zig = os.environ.get("ZIG")
    if env_zig:
        path = Path(env_zig).expanduser().resolve()
        if path.is_file():
            return path
    found = shutil.which("zig")
    if found:
        return Path(found).resolve()
    raise FileNotFoundError(
        "Zig compiler not found on PATH or $ZIG. Install Zig 0.15.2+ or pass --zig /path/to/zig."
    )


def _zig_env(work: Path) -> dict[str, str]:
    return {
        **os.environ,
        "ZIG_LOCAL_CACHE_DIR": str(work / "zig-local"),
        "ZIG_GLOBAL_CACHE_DIR": str(work / "zig-global"),
    }


def _assembler_command(tool: Path, source: Path, obj: Path, extra_flags: tuple[str, ...]) -> list[str]:
    name = tool.name.lower()
    if name.startswith("zig"):
        return [
            str(tool), "cc", "-target", "aarch64-freestanding-none", "-c",
            *extra_flags, str(source), "-o", str(obj),
        ]
    if "clang" in name:
        return [
            str(tool), "--target=aarch64-linux-gnu", "-c",
            *extra_flags, str(source), "-o", str(obj),
        ]
    if "aarch64" in name:
        return [str(tool), "-c", *extra_flags, str(source), "-o", str(obj)]
    raise ValueError(f"Unsupported AArch64 assembler: {tool}")


def assemble_relocation_free(
    zig: Path,
    source: Path,
    section_name: str,
    extra_flags: tuple[str, ...] = (),
) -> tuple[bytearray, dict[str, int]]:
    """Assemble an AArch64 .S file into relocation-free raw machine code + symbol offsets.

    `zig` may also name a clang or aarch64-*-gcc driver for host-only validation;
    the kernel shims are relocation-free and encode identically.
    """
    with TemporaryDirectory() as tmp:
        work = Path(tmp)
        obj = work / f"{source.stem}.o"
        cmd = _assembler_command(Path(zig), source, obj, extra_flags)
        subprocess.run(cmd, env=_zig_env(work), check=True, timeout=60)
        with obj.open("rb") as handle:
            elf = ELFFile(handle)
            section = elf.get_section_by_name(section_name)
            if section is None:
                raise ValueError(f"Section {section_name!r} missing in {source.name}")
            section_index = elf.get_section_index(section_name)
            if any(
                isinstance(sec, RelocationSection) and sec["sh_info"] == section_index
                for sec in elf.iter_sections()
            ):
                raise ValueError(f"Unexpected relocations in {section_name!r} from {source.name}")
            code = bytearray(section.data())
            symtab = elf.get_section_by_name(".symtab")
            labels = {
                sym.name: sym["st_value"]
                for sym in symtab.iter_symbols()
                if sym["st_shndx"] == section_index and sym.name
            }
    return code, labels


def compile_static_aarch64(zig: Path, source: Path, output: Path, extra_flags: tuple[str, ...] = ()) -> bytes:
    """Compile a static AArch64 musl executable using Zig."""
    with TemporaryDirectory() as tmp:
        work = Path(tmp)
        cmd = [
            str(zig), "cc", "-target", "aarch64-linux-musl",
            "-static", "-Os", "-s", "-Wall", "-Wextra", "-Werror",
            *extra_flags, str(source), "-o", str(output),
        ]
        subprocess.run(cmd, env=_zig_env(work), check=True, timeout=120)
    return output.read_bytes()


def compile_shared_aarch64(
    zig: Path,
    source: Path,
    output: Path,
    soname: str,
    include_dirs: tuple[Path, ...] = (),
) -> bytes:
    """Compile a freestanding AArch64 shared library (e.g. Natartos menu module) using Zig."""
    with TemporaryDirectory() as tmp:
        work = Path(tmp)
        cmd = [
            str(zig), "cc", "-target", "aarch64-linux-musl",
            "-Os", "-s", "-Wall", "-Wextra", "-Werror",
            "-shared", "-fPIC", "-nostdlib", "-fno-stack-protector",
            *(f"-I{inc}" for inc in include_dirs),
            f"-Wl,-soname,{soname}",
            str(source), "-o", str(output),
        ]
        subprocess.run(cmd, env=_zig_env(work), check=True, timeout=120)
    return output.read_bytes()


def compile_gps_proxy_aarch64(zig: Path, source: Path, output: Path) -> bytes:
    """Compile freestanding gps.default.so proxy linking only libdl.so and verify ELF contract."""
    with TemporaryDirectory() as tmp:
        work = Path(tmp)
        stub_c = work / "libdl_stub.c"
        stub_so = work / "libdl.so"
        stub_c.write_text(
            "void *dlopen(const char *a, int b) { (void)a; (void)b; return 0; }\n"
            "void *dlsym(void *a, const char *b) { (void)a; (void)b; return 0; }\n",
            encoding="ascii",
        )
        subprocess.run(
            [
                str(zig), "cc", "-target", "aarch64-linux-musl",
                "-shared", "-fPIC", "-nostdlib",
                "-Wl,-soname,libdl.so",
                str(stub_c), "-o", str(stub_so),
            ],
            env=_zig_env(work),
            check=True,
            timeout=60,
        )
        subprocess.run(
            [
                str(zig), "cc", "-target", "aarch64-linux-musl",
                "-Os", "-s", "-Wall", "-Wextra", "-Werror",
                "-shared", "-fPIC", "-nostdlib", "-fno-stack-protector",
                "-fvisibility=hidden",
                "-Wl,-soname,gps.default.so",
                "-Wl,-z,noexecstack",
                str(source), str(stub_so), "-o", str(output),
            ],
            env=_zig_env(work),
            check=True,
            timeout=120,
        )

    # Verify strict ELF ABI contract before allowing deployment to /vendor
    with output.open("rb") as handle:
        elf = ELFFile(handle)
        for seg in elf.iter_segments():
            if seg["p_type"] == "PT_LOAD" and (seg["p_flags"] & 0x3) == 0x3:
                raise ValueError("GPS proxy ELF violates W^X: writable+executable PT_LOAD segment")
        dyn = elf.get_section_by_name(".dynamic")
        if dyn is None:
            raise ValueError("GPS proxy ELF missing .dynamic section")
        needed = [tag.needed for tag in dyn.iter_tags() if tag.entry.d_tag == "DT_NEEDED"]
        if needed != ["libdl.so"]:
            raise ValueError(f"GPS proxy DT_NEEDED mismatch: {needed!r} (expected ['libdl.so'])")
        init_arr = elf.get_section_by_name(".init_array")
        if init_arr is None or init_arr["sh_size"] == 0:
            raise ValueError("GPS proxy ELF missing .init_array constructor")
        dynsym = elf.get_section_by_name(".dynsym")
        if dynsym is None:
            raise ValueError("GPS proxy ELF missing .dynsym")
        exports: list[str] = []
        imports: list[str] = []
        for sym in dynsym.iter_symbols():
            if not sym.name:
                continue
            bind = sym["st_info"]["bind"]
            if sym["st_shndx"] == "SHN_UNDEF":
                imports.append(sym.name)
            elif bind == "STB_GLOBAL":
                exports.append(sym.name)
        if exports != ["gps_get_hardware_interface"]:
            raise ValueError(f"GPS proxy exports mismatch: {exports!r}")
        if sorted(imports) != ["dlopen", "dlsym"]:
            raise ValueError(f"GPS proxy imports mismatch: {sorted(imports)!r}")

    return output.read_bytes()
