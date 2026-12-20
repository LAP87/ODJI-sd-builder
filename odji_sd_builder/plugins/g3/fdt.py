# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Second Sight contributors (adapted from earlynerd/second-sight).
# See ATTRIBUTION.md and THIRD_PARTY_NOTICES.md.
"""Pure-Python Flattened Device Tree (FDT) parser, validator, and patcher.

Adapted from earlynerd/second-sight (g3_sd_os/fdt.py), MIT License,
Copyright (c) 2026 Second Sight contributors.
See ATTRIBUTION.md and THIRD_PARTY_NOTICES.md.
"""

from __future__ import annotations

from hashlib import sha256
from struct import pack, unpack_from

from .constants import (
    BuildProfile,
    DT_CAMERA,
    DT_EMMC,
    DT_SD,
    DT_VISUB,
    RAMOOPS_ADDRESS,
    RAMOOPS_SIZE,
    default_profile,
)


FDT_MAGIC = 0xD00DFEED
FDT_BEGIN_NODE = 1
FDT_END_NODE = 2
FDT_PROP = 3
FDT_NOP = 4
FDT_END = 9

MCTF_CLOCKS = {
    "mctf_noc_mctf_axi_clk": 4,
    "mctf_noc_mctf_wrap_axi_clk": 18,
    "mctf_noc_mctf_cfg_clk": 5,
    "mctf_noc_mctf_wrap_cfg_clk": 6,
    "mctf_top_hclk": 27,
}

# Read-only hardware and identity bootargs forwarded dynamically from the user's
# stock /chosen/bootargs (never eMMC/slot/verity/SELinux/panic parameters).
FORWARDED_BOOTARGS_KEYS = (
    "mp_state",
    "coherent_pool",
    "chip_sn",
    "board_sn",
    "production_sn",
    "androidboot.hw_version",
    "androidboot.mode",
    "androidboot.active",
    "ps_thres",
    "wifi_key",
)


def extract_forwarded_bootargs(stock_fdt: bytes) -> list[str]:
    """Extract safe read-only hardware/identity key=value tokens from stock /chosen/bootargs."""
    nodes = parse_fdt(stock_fdt)
    raw = nodes.get("/chosen", {}).get("props", {}).get("bootargs", b"")
    cmdline = raw.split(b"\0", 1)[0].decode("ascii", errors="strict")
    allowed = set(FORWARDED_BOOTARGS_KEYS)
    seen: set[str] = set()
    forwarded: list[str] = []
    for token in cmdline.split():
        if "=" not in token:
            continue
        key, val = token.split("=", 1)
        if key in allowed and key not in seen and val and all(33 <= ord(c) <= 126 and c not in "'\"\\;`" for c in val):
            forwarded.append(f"{key}={val}")
            seen.add(key)
    return forwarded


def parse_fdt(blob: bytes) -> dict[str, dict]:
    """Parse an FDT blob into a mapping of node path -> {'name': str, 'props': dict[str, bytes]}."""
    if len(blob) < 40:
        raise ValueError("Invalid FDT magic or truncated device tree")
    magic, totalsize, off_struct, off_strings, _, _, _, _, size_strings, size_struct = unpack_from(">10I", blob, 0)
    if magic != FDT_MAGIC or totalsize > len(blob):
        raise ValueError("Invalid FDT magic or truncated device tree")
    strings = blob[off_strings:off_strings + size_strings]
    end = off_struct + size_struct
    pos = off_struct
    stack: list[str] = []
    nodes: dict[str, dict] = {}

    while pos < end:
        token, = unpack_from(">I", blob, pos)
        pos += 4
        if token == FDT_BEGIN_NODE:
            nul = blob.index(b"\0", pos)
            name = blob[pos:nul].decode("ascii")
            pos = (nul + 4) & ~3
            path = "/" if not stack else ("/" + name if stack[-1] == "/" else stack[-1] + "/" + name)
            stack.append(path)
            nodes[path] = {"name": name, "props": {}}
        elif token == FDT_END_NODE:
            stack.pop()
        elif token == FDT_PROP:
            length, nameoff = unpack_from(">II", blob, pos)
            pos += 8
            val = blob[pos:pos + length]
            pos = (pos + length + 3) & ~3
            pname_end = strings.index(b"\0", nameoff)
            pname = strings[nameoff:pname_end].decode("ascii")
            nodes[stack[-1]]["props"][pname] = val
        elif token == FDT_NOP:
            continue
        elif token == FDT_END:
            break
        else:
            raise ValueError(f"Unknown FDT token {token:#x} at {pos - 4:#x}")
    return nodes


def _encode_tree(root: dict) -> tuple[bytes, bytes]:
    body = bytearray()
    strings = bytearray()
    string_offsets: dict[str, int] = {}

    def intern(name: str) -> int:
        if name not in string_offsets:
            string_offsets[name] = len(strings)
            strings.extend(name.encode("ascii") + b"\0")
        return string_offsets[name]

    def walk(node: dict) -> None:
        raw_name = node["name"].encode("ascii") + b"\0"
        body.extend(pack(">I", FDT_BEGIN_NODE))
        body.extend(raw_name)
        body.extend(bytes(-len(raw_name) % 4))
        for key, value in node["props"]:
            body.extend(pack(">III", FDT_PROP, len(value), intern(key)))
            body.extend(value)
            body.extend(bytes(-len(value) % 4))
        for child in node["children"]:
            walk(child)
        body.extend(pack(">I", FDT_END_NODE))

    walk(root)
    body.extend(pack(">I", FDT_END))
    return bytes(body), bytes(strings)


def normalized_fdt_sha256(blob: bytes) -> str:
    """Hash all FDT nodes and properties outside /chosen (slot-independent A/B verification)."""
    nodes = parse_fdt(blob)
    hasher = sha256()
    for path in sorted(nodes):
        if path == "/chosen":
            continue
        hasher.update(path.encode("ascii") + b"\0")
        for key, value in sorted(nodes[path]["props"].items()):
            hasher.update(key.encode("ascii") + b"=" + value + b"\0")
    return hasher.hexdigest()


def build_sd_dtb(stock_fdt: bytes, bootargs: str, profile: BuildProfile | None = None) -> tuple[bytes, dict]:
    """Validate retail stock FDT, set /chosen/bootargs, and disable internal eMMC."""
    if profile is None:
        profile = default_profile()
    src_sha = sha256(stock_fdt).hexdigest()
    norm_sha = normalized_fdt_sha256(stock_fdt)
    if norm_sha != profile.stock_fdt_normalized_sha256:
        raise ValueError(
            f"Stock FDT normalized SHA-256 mismatch for build {profile.build_incremental}: "
            f"got {norm_sha}, expected {profile.stock_fdt_normalized_sha256}"
        )

    original = parse_fdt(stock_fdt)
    if len(original) != 1220:
        raise ValueError(
            f"Expected 1,220 nodes in stock FDT for build {profile.build_incremental}, "
            f"got {len(original)}"
        )
    if set(original["/chosen"]["props"]) != {"bootargs", "linux,initrd-start", "linux,initrd-end"}:
        raise ValueError("Unexpected /chosen properties in stock FDT")

    emmc = original[DT_EMMC]["props"]
    sd = original[DT_SD]["props"]
    if (
        emmc.get("compatible") != b"dji,sdhci-emmc\0"
        or "non-removable" not in emmc
        or emmc.get("status") != b"okay\0"
        or sd.get("status") != b"okay\0"
        or any("/fstab" in path for path in original)
    ):
        raise ValueError("Unexpected storage topology in stock FDT")

    # Validate ramoops / reserved memory layout (required by ramoops_panic and first_fault)
    pstore = original["/reserved-memory/pstore@3b900000"]["props"]
    ramoops = original["/ramoops"]["props"]
    expected_reg = pack(">QQ", RAMOOPS_ADDRESS, RAMOOPS_SIZE)
    if (
        original["/memory"]["props"]["reg"] != pack(">QQ", 0, 0x40000000)
        or pstore["reg"] != expected_reg
        or "no-map" in pstore
        or ramoops["reg"] != expected_reg
        or ramoops["console-size"] != pack(">I", 0x80000)
        or ramoops["record-size"] != pack(">I", 0x20000)
    ):
        raise ValueError("Unexpected memory or ramoops reservation in stock FDT")

    # Validate VISUB/MCTF nodes (required by sd_visub_hold and sd_mctf_clocks)
    visub_props = original[DT_VISUB]["props"]
    mctf_domain = original[DT_VISUB + "/mctf"]["props"]
    mctf_dev = original[DT_CAMERA + "/mctf2@f3800000"]["props"]
    if (
        visub_props.get("pd-name") != b"VISUB\0"
        or visub_props.get("pd-id") != pack(">I", 10)
        or visub_props.get("pd-sel") != pack(">I", 0x50000)
        or mctf_domain.get("pd-name") != b"MCTF\0"
        or mctf_domain.get("pd-id") != pack(">I", 11)
        or mctf_domain.get("pd-sel") != pack(">I", 0x80000)
        or mctf_dev.get("compatible") != b"dji,mctf2\0"
    ):
        raise ValueError("Unexpected VISUB/MCTF power domain layout in stock FDT")
    clk_names = mctf_dev["clock-names"].rstrip(b"\0").split(b"\0")
    for clk_name, bit in MCTF_CLOCKS.items():
        gate = original[f"/clocks/mctf_clk_gate0/{clk_name}"]["props"]
        port = clk_names.index(clk_name.encode("ascii")) * 4
        if (
            mctf_dev["clocks"][port:port + 4] != gate["phandle"]
            or gate["dji,bit-shift"] != pack(">3I", bit, bit, bit)
            or "dji,do-not-gate" in gate
        ):
            raise ValueError(f"Unexpected MCTF gate configuration for {clk_name}")

    # Rebuild tree with ONLY /chosen and DT_EMMC modified
    nodes: dict[str, dict] = {}
    for path, node in original.items():
        props = dict(node["props"])
        if path == "/chosen":
            props = {"bootargs": bootargs.encode("ascii") + b"\0"}
        elif path == DT_EMMC:
            props["status"] = b"disabled\0"
        nodes[path] = {"name": node["name"], "props": list(props.items()), "children": []}
        if path != "/":
            parent = path.rpartition("/")[0] or "/"
            nodes[parent]["children"].append(nodes[path])

    body, strings = _encode_tree(nodes["/"])
    first_struct, off_mem_rsvmap = unpack_from(">I4xI", stock_fdt, 8)
    reservations = stock_fdt[off_mem_rsvmap:first_struct]
    start = 40 + len(reservations)
    header = pack(
        ">10I",
        FDT_MAGIC,
        start + len(body) + len(strings),
        start,
        start + len(body),
        40,
        17,
        16,
        0,
        len(strings),
        len(body),
    )
    result = header + reservations + body + strings

    # Round-trip verification
    staged = parse_fdt(result)
    if staged.keys() != original.keys():
        raise ValueError("DT node set changed unexpectedly")
    for path, node in original.items():
        if path not in ("/chosen", DT_EMMC) and staged[path] != node:
            raise ValueError(f"DT node {path} changed unexpectedly")
    if staged[DT_EMMC]["props"]["status"] != b"disabled\0":
        raise ValueError("Failed to disable internal eMMC in staged DTB")
    if staged["/chosen"]["props"] != {"bootargs": bootargs.encode("ascii") + b"\0"}:
        raise ValueError("Failed to set /chosen/bootargs in staged DTB")

    return result, {
        "source_sha256": src_sha,
        "source_normalized_sha256": norm_sha,
        "dtb_sha256": sha256(result).hexdigest(),
        "dtb_bytes": len(result),
        "nodes": len(staged),
        "changed_nodes": ["/chosen", DT_EMMC],
    }
