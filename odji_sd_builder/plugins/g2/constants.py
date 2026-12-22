"""Goggles 2 (e3t_zv900, fw 01.12.0000, build 19109 / 10.00.81.84) layout and pins.

Original clean-room MIT implementation derived from live G2 19109 read-only
observations. Contains only hashes, memory-layout constants and declarative
device-tree paths; no DJI firmware or binaries are bundled.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ...profile import Profile


KERNEL_PHYS_START = 0x00080000
IMAGE_BASE = 0xFFFFFF8008080000
PAGE_SIZE = 4096

# G2 hardware DT paths and reserved ramoops layout (Linux 4.9.130, build 19109).
DT_EMMC = "/soc/ahb@f0000000/dwmmc0@f9300000"
DT_SD = "/soc/ahb@f0000000/dwsd0@f9304000"
DT_SD_DISABLED = "/soc/ahb@f0000000/dwsd1@f9308000"
DT_SDIO = "/soc/ahb@f0000000/dwsdio@f9308000"
DT_MCTF2 = "/soc/mctf2@f3800000"
RAMOOPS_ADDRESS = 0x3B900000
RAMOOPS_SIZE = 0x100000


@dataclass(frozen=True)
class G2KernelLayout:
    """Verified Linux 4.9.130 image, kallsyms and FDT layout constants."""

    name: str
    image_size: int
    init_offset: int
    init_size: int
    init_text_size: int
    fdt_node_count: int
    kallsyms_offsets_at: int
    kallsyms_relative_base_at: int
    kallsyms_num_syms_at: int
    kallsyms_names_at: int
    kallsyms_markers_at: int
    kallsyms_token_table_at: int
    kallsyms_token_index_at: int
    kallsyms_symbol_count: int
    kallsyms_relative_base: int
    selinux_enforcing_phys: int

    @property
    def init_phys_start(self) -> int:
        return KERNEL_PHYS_START + self.init_offset


LAYOUT_G2 = G2KernelLayout(
    name="g2",
    image_size=20160512,
    init_offset=13500416,
    init_size=1310720,
    init_text_size=285284,
    fdt_node_count=935,
    kallsyms_offsets_at=9697024,
    kallsyms_relative_base_at=10012416,
    kallsyms_num_syms_at=10012672,
    kallsyms_names_at=10012928,
    kallsyms_markers_at=10971648,
    kallsyms_token_table_at=10974208,
    kallsyms_token_index_at=10975232,
    kallsyms_symbol_count=78788,
    kallsyms_relative_base=IMAGE_BASE,
    selinux_enforcing_phys=0x12C85B4,
)


@dataclass(frozen=True)
class G2BuildProfile:
    """Fail-closed per-build G2 verification pins derived from profile JSON."""

    device: str
    build_incremental: str
    firmware_version: str
    module_build: str
    kernel_release: str
    kallsyms_offsets_at: int
    kallsyms_relative_base_at: int
    kallsyms_num_syms_at: int
    kallsyms_names_at: int
    kallsyms_markers_at: int
    kallsyms_token_table_at: int
    kallsyms_token_index_at: int
    kallsyms_symbol_count: int
    kallsyms_relative_base: int
    system_map_sha256: str
    stock_fdt_normalized_sha256: str
    selinux_enforcing_phys: int
    layout: G2KernelLayout = LAYOUT_G2
    subtree_prefix: str = ".g2-android"

    @property
    def subtree_name(self) -> str:
        return f"{self.subtree_prefix}-{self.build_incremental}"

    @property
    def subtree_path(self) -> str:
        return f"/{self.subtree_name}"


_REQUIRED_STOCK_KEYS = (
    "kernel_image_size",
    "init_offset",
    "init_size",
    "init_text_size",
    "kallsyms_offsets_at",
    "kallsyms_relative_base_at",
    "kallsyms_num_syms_at",
    "kallsyms_names_at",
    "kallsyms_markers_at",
    "kallsyms_token_table_at",
    "kallsyms_token_index_at",
    "kallsyms_symbol_count",
    "kallsyms_relative_base",
    "system_map_sha256",
    "stock_fdt_nodes",
    "stock_fdt_normalized_sha256",
    "selinux_enforcing_phys",
    "example_root_uuid",
    "fixture_id",
    "attempt",
    "subtree_name",
)


def _parse_int(value: Any, label: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"G2 profile {label} must be an integer, got bool")
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        return int(value, 0)
    raise ValueError(f"G2 profile {label} must be an integer or hex string: {value!r}")


def build_g2_profile(profile: Profile) -> G2BuildProfile:
    """Build the fail-closed G2BuildProfile from a loaded profile JSON."""
    data = profile.data
    if data.get("plugin") != "g2" or data.get("family") != "g2":
        raise ValueError("profile is not a G2 profile")
    if data.get("device") != "e3t_zv900":
        raise ValueError(f"unsupported G2 device: {data.get('device')!r}")
    hashes: dict[str, Any] = profile.stock_hashes
    missing = [key for key in _REQUIRED_STOCK_KEYS if key not in hashes or hashes[key] in (None, "")]
    if missing:
        raise ValueError(f"G2 profile {profile.id} is missing stock pins: {', '.join(missing)}")
    if hashes["subtree_name"] != f".g2-android-{data['build_incremental']}":
        raise ValueError(f"G2 profile {profile.id} subtree_name disagrees with build_incremental")

    expected = {
        "kernel_image_size": LAYOUT_G2.image_size,
        "init_offset": LAYOUT_G2.init_offset,
        "init_size": LAYOUT_G2.init_size,
        "init_text_size": LAYOUT_G2.init_text_size,
        "kallsyms_offsets_at": LAYOUT_G2.kallsyms_offsets_at,
        "kallsyms_relative_base_at": LAYOUT_G2.kallsyms_relative_base_at,
        "kallsyms_num_syms_at": LAYOUT_G2.kallsyms_num_syms_at,
        "kallsyms_names_at": LAYOUT_G2.kallsyms_names_at,
        "kallsyms_markers_at": LAYOUT_G2.kallsyms_markers_at,
        "kallsyms_token_table_at": LAYOUT_G2.kallsyms_token_table_at,
        "kallsyms_token_index_at": LAYOUT_G2.kallsyms_token_index_at,
        "kallsyms_symbol_count": LAYOUT_G2.kallsyms_symbol_count,
        "kallsyms_relative_base": LAYOUT_G2.kallsyms_relative_base,
        "stock_fdt_nodes": LAYOUT_G2.fdt_node_count,
        "selinux_enforcing_phys": LAYOUT_G2.selinux_enforcing_phys,
    }
    for key, value in expected.items():
        actual = _parse_int(hashes[key], key)
        if actual != value:
            raise ValueError(
                f"G2 profile {profile.id} {key}={actual!r} disagrees with G2 layout {value!r}"
            )

    return G2BuildProfile(
        device=str(data["device"]),
        build_incremental=str(data["build_incremental"]),
        firmware_version=str(data["firmware_version"]),
        module_build=str(data.get("module_build", "")),
        kernel_release=str(data["kernel_release"]),
        kallsyms_offsets_at=LAYOUT_G2.kallsyms_offsets_at,
        kallsyms_relative_base_at=LAYOUT_G2.kallsyms_relative_base_at,
        kallsyms_num_syms_at=LAYOUT_G2.kallsyms_num_syms_at,
        kallsyms_names_at=LAYOUT_G2.kallsyms_names_at,
        kallsyms_markers_at=LAYOUT_G2.kallsyms_markers_at,
        kallsyms_token_table_at=LAYOUT_G2.kallsyms_token_table_at,
        kallsyms_token_index_at=LAYOUT_G2.kallsyms_token_index_at,
        kallsyms_symbol_count=LAYOUT_G2.kallsyms_symbol_count,
        kallsyms_relative_base=LAYOUT_G2.kallsyms_relative_base,
        system_map_sha256=str(hashes["system_map_sha256"]),
        stock_fdt_normalized_sha256=str(hashes["stock_fdt_normalized_sha256"]),
        selinux_enforcing_phys=LAYOUT_G2.selinux_enforcing_phys,
        layout=LAYOUT_G2,
    )


def detect_kernel_profile(image: bytes | bytearray, expected: G2BuildProfile) -> G2BuildProfile:
    """Verify the kernel dump carries the expected G2 Linux version banner."""
    if f"Linux version {expected.kernel_release} ".encode("ascii") not in image:
        raise ValueError(
            f"Kernel dump does not match G2 kernel release {expected.kernel_release!r}"
        )
    return expected
