"""Pure-Python Flattened Device Tree (FDT) parser, validator, and transform for G2.

Original clean-room MIT implementation for Goggles 2 (e3t_zv900, build 19109 /
Linux 4.9.130). Disables internal eMMC (dwmmc0@f9300000), preserves external SD
(dwsd0@f9304000) and Wi-Fi SDIO (dwsdio@f9308000), and updates /chosen/bootargs
with clean SD-OS bootargs.
"""

from __future__ import annotations

from hashlib import sha256
from struct import pack, unpack_from

from .constants import (
    DT_EMMC,
    DT_MCTF2,
    DT_SD,
    DT_SDIO,
    DT_SD_DISABLED,
    G2BuildProfile,
    RAMOOPS_ADDRESS,
    RAMOOPS_SIZE,
)


FDT_MAGIC = 0xD00DFEED
FDT_BEGIN_NODE = 1
FDT_END_NODE = 2
FDT_PROP = 3
FDT_NOP = 4
FDT_END = 9

SELINUX_MODES = ("permissive", "enforcing")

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
    "fc_sn_addr",
    "androidboot.active",
    "ps_thres",
    "wifi_key",
)

DROPPED_FORWARDED_BOOTARG_PREFIXES = (
    "chip_sn=",
    "board_sn=",
    "production_sn=",
    "wifi_key=",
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
        if (
            key in allowed
            and key not in seen
            and val
            and all(33 <= ord(c) <= 126 and c not in "'\"\\;`" for c in val)
        ):
            forwarded.append(f"{key}={val}")
            seen.add(key)
    return forwarded


def filter_forwarded_bootargs(forwarded: list[str]) -> list[str]:
    """Keep only relevant, non-identifying hardware tokens from stock bootargs."""
    return [
        token for token in forwarded
        if not token.startswith(DROPPED_FORWARDED_BOOTARG_PREFIXES)
    ]


def build_g2_bootargs(attempt: str, forwarded: list[str], selinux_mode: str) -> str:
    """Build clean G2 SD-OS kernel cmdline without initcall_debug, lsm=, or serials."""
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
        "console=ttyS0,921600",
        "rdinit=/init",
        "maxcpus=4",
        "loglevel=8",
        f"g2_attempt={attempt}",
        *selinux_tokens,
        "androidboot.init_rc=/sdsvc.x",
        "panic=3",
        "splashboot=zv900",
        "androidboot.hardware=e3t",
        *filter_forwarded_bootargs(forwarded),
    ])


def parse_fdt(blob: bytes) -> dict[str, dict]:
    """Parse an FDT blob into a mapping of node path -> {'name': str, 'props': dict[str, bytes]}."""
    if len(blob) < 40:
        raise ValueError("Invalid FDT magic or truncated device tree")
    magic, totalsize, off_struct, off_strings, _, _, _, _, size_strings, size_struct = unpack_from(
        ">10I", blob, 0
    )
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
    """Hash all FDT nodes and properties outside /chosen (slot-independent verification)."""
    nodes = parse_fdt(blob)
    hasher = sha256()
    for path in sorted(nodes):
        if path == "/chosen":
            continue
        hasher.update(path.encode("ascii") + b"\0")
        for key, value in sorted(nodes[path]["props"].items()):
            hasher.update(key.encode("ascii") + b"=" + value + b"\0")
    return hasher.hexdigest()


def build_sd_dtb(
    stock_fdt: bytes,
    bootargs: str,
    profile: G2BuildProfile,
    *,
    verify_normalized_sha256: bool = True,
    verify_node_count: bool = True,
) -> tuple[bytes, dict]:
    """Validate G2 stock FDT, set /chosen/bootargs, and disable internal eMMC only."""
    src_sha = sha256(stock_fdt).hexdigest()
    norm_sha = normalized_fdt_sha256(stock_fdt)
    if verify_normalized_sha256 and norm_sha != profile.stock_fdt_normalized_sha256:
        raise ValueError(
            f"Stock FDT normalized SHA-256 mismatch for G2 build {profile.build_incremental}: "
            f"got {norm_sha}, expected {profile.stock_fdt_normalized_sha256}"
        )

    original = parse_fdt(stock_fdt)
    expected_nodes = profile.layout.fdt_node_count
    if verify_node_count and len(original) != expected_nodes:
        raise ValueError(f"Expected {expected_nodes:,} nodes in G2 stock FDT, got {len(original)}")
    if set(original.get("/chosen", {}).get("props", {})) != {
        "bootargs", "linux,initrd-start", "linux,initrd-end"
    }:
        raise ValueError("Unexpected /chosen properties in G2 stock FDT")

    for required in (DT_EMMC, DT_SD, DT_SD_DISABLED, DT_SDIO, "/memory", "/ramoops",
                     "/reserved-memory/pstore@3b900000", DT_MCTF2):
        if required not in original:
            raise ValueError(f"Missing required G2 DT node: {required}")

    emmc = original[DT_EMMC]["props"]
    sd = original[DT_SD]["props"]
    sd_disabled = original[DT_SD_DISABLED]["props"]
    sdio = original[DT_SDIO]["props"]
    if (
        emmc.get("compatible") != b"dji,sdhci\0"
        or "non-removable" not in emmc
        or emmc.get("status") != b"okay\0"
        or sd.get("status") != b"okay\0"
        or sd_disabled.get("status") != b"disabled\0"
        or sdio.get("status") != b"okay\0"
        or any("/fstab" in path for path in original)
    ):
        raise ValueError("Unexpected storage topology in G2 stock FDT")

    pstore = original["/reserved-memory/pstore@3b900000"]["props"]
    ramoops = original["/ramoops"]["props"]
    expected_reg = pack(">QQ", RAMOOPS_ADDRESS, RAMOOPS_SIZE)
    if (
        original["/memory"]["props"].get("reg") != pack(">QQ", 0, 0x40000000)
        or pstore.get("reg") != expected_reg
        or "no-map" in pstore
        or ramoops.get("reg") != expected_reg
        or ramoops.get("console-size") != pack(">I", 0x80000)
        or ramoops.get("record-size") != pack(">I", 0x20000)
    ):
        raise ValueError("Unexpected memory or ramoops reservation in G2 stock FDT")

    mctf_dev = original[DT_MCTF2]["props"]
    if mctf_dev.get("compatible") != b"dji,mctf2\0" or mctf_dev.get("status") != b"okay\0":
        raise ValueError("Unexpected MCTF2 node configuration in G2 stock FDT")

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

    staged = parse_fdt(result)
    if staged.keys() != original.keys():
        raise ValueError("G2 DT node set changed unexpectedly")
    for path, node in original.items():
        if path not in ("/chosen", DT_EMMC) and staged[path] != node:
            raise ValueError(f"G2 DT node {path} changed unexpectedly")
    if staged[DT_EMMC]["props"]["status"] != b"disabled\0":
        raise ValueError("Failed to disable internal eMMC in staged G2 DTB")
    if staged[DT_SD]["props"]["status"] != b"okay\0":
        raise ValueError("Staged G2 DTB changed SD controller status")
    if staged[DT_SDIO]["props"]["status"] != b"okay\0":
        raise ValueError("Staged G2 DTB changed Wi-Fi SDIO controller status")
    if staged["/chosen"]["props"] != {"bootargs": bootargs.encode("ascii") + b"\0"}:
        raise ValueError("Failed to set /chosen/bootargs in staged G2 DTB")

    return result, {
        "source_sha256": src_sha,
        "source_normalized_sha256": norm_sha,
        "dtb_sha256": sha256(result).hexdigest(),
        "dtb_bytes": len(result),
        "nodes": len(staged),
        "layout": profile.layout.name,
        "changed_nodes": ["/chosen", DT_EMMC],
        "preserved_okay": [DT_SD, DT_SDIO],
    }
