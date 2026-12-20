"""N3 (e3t_zv300, fw 01.00.0900, build 29024) layout and profile pins.

Adapted from earlynerd/second-sight (MIT), g3_sd_os/constants.py, with the
N3 build 29024 layout/adaptation from ODJI N3 SD-OS work.
Copyright (c) 2026 Second Sight contributors. See plugins/n3/NOTICE.md.

This module contains only hashes, memory-layout constants and symbolic build
rules. No proprietary DJI binaries or file contents are stored here; stock
artifacts are supplied by the user at build time.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ...profile import Profile


KERNEL_PHYS_START = 0x00080000
PAGE_SIZE = 4096

# Shared hardware DT paths and reserved ramoops layout (N3 build 29024).
DT_EMMC = "/soc/ahb@f0000000/dwmmc0@f9300000"
DT_SD = "/soc/ahb@f0000000/dwsd0@f9304000"
DT_VISUB = "/soc/scmi/protocol@11/vi_mctf_sub"
DT_CAMERA = "/soc/cam_loader"
RAMOOPS_ADDRESS = 0x3B900000
RAMOOPS_SIZE = 0x100000

# Upstream Alpine AArch64 initramfs (open-source BusyBox + musl for initramfs).
ALPINE_INITRAMFS_URL = (
    "https://dl-cdn.alpinelinux.org/alpine/v3.21/releases/aarch64/netboot/initramfs-virt"
)


@dataclass(frozen=True)
class KernelLayout:
    """Build-specific physical image layout, relocation pads, and patch witnesses."""
    name: str
    image_size: int
    init_offset: int
    init_size: int
    init_text_size: int
    idmap_pg_dir_offset: int
    idmap_pg_dir_size: int
    swapper_pg_dir_offset: int
    swapper_pg_dir_size: int
    entry_gic: tuple[int, int]
    sd_root_shutdown: tuple[int, int]
    sd_visub_hold: tuple[int, int]
    sd_mctf_clocks: tuple[int, int]
    ramoops_panic: tuple[int, int]
    first_fault: tuple[int, int]
    sd_camera_guard: tuple[int, int]
    sd_optee_drain: tuple[int, int]
    fdt_node_count: int
    panel_shutdown_function: str
    panel_shutdown_witness: str
    panel_shutdown_orig_3c: str
    panel_shutdown_orig_44: str
    panel_shutdown_edit_3c: str
    panel_shutdown_edit_44: str
    camera_guard_witness: str
    camera_guard_mc_address: int
    visub_genpd_witness: str
    extra_disabled_dt_paths: tuple[str, ...] = ()

    @property
    def init_phys_start(self) -> int:
        return KERNEL_PHYS_START + self.init_offset


# DJI Goggles N3 (e3t_zv300) retail build 29024 / fw 01.00.0900.
# Page tables sit at 0xE23000/0xE27000 before _sinittext (0xE30000); the
# 576 KiB init capture is physical 0xEB0000..0xF3FFFF (image 0xE30000..0xEBFFFF).
LAYOUT_N3 = KernelLayout(
    name="n3",
    image_size=0x1C75000,
    init_offset=0x00E30000,
    init_size=0x00090000,
    init_text_size=0x00036A40,
    idmap_pg_dir_offset=0x00E23000,
    idmap_pg_dir_size=0x3000,
    swapper_pg_dir_offset=0x00E27000,
    swapper_pg_dir_size=0x1000,
    entry_gic=(0x0005C0, 0x000680),
    sd_root_shutdown=(0x009A8100, 0x009A8300),
    sd_visub_hold=(0x009A8300, 0x009A8600),
    sd_mctf_clocks=(0x009A8600, 0x009A8900),
    ramoops_panic=(0x009A8900, 0x009A8980),
    first_fault=(0x009A8A00, 0x009A8F00),
    sd_camera_guard=(0x009A8F00, 0x009A8F80),
    sd_optee_drain=(0x009A8F80, 0x009A9080),
    fdt_node_count=1151,
    panel_shutdown_function="boe_rs035_platform_shutdown",
    panel_shutdown_witness=(
        "fd7bbda9419800b0fd030091f35301a9f51300f9331c41f9005440f97f0200eba0000054"
        "f35341a9f51340f9fd7bc3a8c0035fd6"
    ),
    panel_shutdown_orig_3c="94c21091",
    panel_shutdown_orig_44="94e20d91",
    panel_shutdown_edit_3c="53ffffb4",
    panel_shutdown_edit_44="94a21e91",
    camera_guard_witness="538800b061ba45f9",
    camera_guard_mc_address=0xFFFFFFC011822B70,
    visub_genpd_witness="737646f973e214d161e2149162021691df0201eb80008052",
    extra_disabled_dt_paths=(
        "/soc/ahb@f0000000/dwsd1@f9308000",
        "/soc/ahb@f0000000/dwsdio@f9308000",
    ),
)

# Resolved by N3 disassembly: boe_rs035_platform_bind uses panel_num.49550
# (boe_rs035_driver+0x2c8) as its retry counter; gls_panel_driver's N3
# equivalent is boe_rs035_driver (runtime driver_private at +0xB0).
N3_SYMBOL_ALIASES = {
    "aio_fs.47696": "aio_fs.47703",
    "boot_kmem_cache.46169": "boot_kmem_cache.46176",
    "boot_kmem_cache_node.46170": "boot_kmem_cache_node.46177",
    "done.58268": "done.58275",
    "first.42898": "first.42905",
    "panel_num.49616": "panel_num.49550",
    "gls_panel_driver": "boe_rs035_driver",
}


@dataclass(frozen=True)
class BuildProfile:
    """Fail-closed per-build verification pins derived from the profile JSON."""
    build_incremental: str
    firmware_version: str
    kernel_release: str
    kallsyms_relative_base_at: int
    kallsyms_symbol_count: int
    system_map_sha256: str
    init_text_sha256: str
    stock_fdt_normalized_sha256: str
    stock_vendor_build_prop_sha256: str
    stock_init_rc_sha256: str
    product_config_sha256: str
    dji_json_sha256: str
    spi_slave_mic_ko_sha256: str
    extra_root_services: tuple[str, ...] = ()
    extra_product_properties: tuple[str, ...] = ()
    symbol_aliases: dict[str, str] = field(default_factory=dict)
    layout: KernelLayout = LAYOUT_N3
    subtree_prefix: str = ".n3-android"
    stock_init_bin_sha256: str = ""
    stock_gps_hal_sha256: str = ""
    stock_fstab_e3t_sha256: str = ""
    stock_init_mount_rc_sha256: str = ""
    stock_media_storage_conf_sha256: str = ""

    @property
    def subtree_name(self) -> str:
        return f"{self.subtree_prefix}-{self.build_incremental}"

    @property
    def subtree_path(self) -> str:
        return f"/{self.subtree_name}"

    @property
    def stock_root_files(self) -> dict[str, tuple[str, str]]:
        return {
            "stock_init.rc": ("/init.rc", self.stock_init_rc_sha256),
            "stock_init.devtmpfs.rc": (
                "/init.devtmpfs.rc",
                "440ada40e1fdd6385601b533f755790e0845ca49289cb6b459c787d78d0a0b42",
            ),
            "stock_init.environ.rc": (
                "/init.environ.rc",
                "3ea9d09508e10ae4b0172302d4ad4554c786cc6ee7351f4c06fa2db73a80c7c7",
            ),
        }

    @property
    def stock_config_files(self) -> dict[str, tuple[str, str]]:
        return {
            "product_config.sh": ("/system/bin/product_config.sh", self.product_config_sha256),
            "dji.json": ("/system/etc/dji.json", self.dji_json_sha256),
            "fstab.e3t": ("/vendor/etc/fstab.e3t", self.stock_fstab_e3t_sha256),
            "media_storage_conf.json": (
                "/system/etc/media_storage_conf.json",
                self.stock_media_storage_conf_sha256,
            ),
        }


_REQUIRED_STOCK_KEYS = (
    "kallsyms_relative_base_at",
    "kallsyms_symbol_count",
    "system_map_sha256",
    "init_text_sha256",
    "stock_fdt_normalized_sha256",
    "stock_vendor_build_prop_sha256",
    "stock_init_rc_sha256",
    "stock_product_config_sha256",
    "stock_dji_json_sha256",
    "stock_spi_slave_mic_ko_sha256",
    "stock_init_sha256",
    "stock_init_devtmpfs_rc_sha256",
    "stock_init_environ_rc_sha256",
    "stock_init_mount_rc_sha256",
    "stock_logo_sha256",
    "stock_media_storage_conf_sha256",
    "stock_fstab_e3t_sha256",
    "stock_gps_default_so_sha256",
    "stock_vendor_default_prop_sha256",
    "stock_vendor_uuid",
    "example_root_uuid",
    "fixture_id",
    "attempt",
    "subtree_name",
)


def build_n3_profile(profile: Profile) -> BuildProfile:
    """Build the fail-closed N3 BuildProfile from a loaded profile JSON."""
    data = profile.data
    if data.get("plugin") != "n3" or data.get("family") != "n3":
        raise ValueError("profile is not an N3 profile")
    hashes: dict[str, Any] = profile.stock_hashes
    missing = [key for key in _REQUIRED_STOCK_KEYS if key not in hashes or hashes[key] in (None, "")]
    if missing:
        raise ValueError(f"N3 profile {profile.id} is missing stock pins: {', '.join(missing)}")
    if hashes["subtree_name"] != f".n3-android-{data['build_incremental']}":
        raise ValueError(f"N3 profile {profile.id} subtree_name disagrees with build_incremental")
    # Verify profile layout pins against the plugin's known N3 layout so an
    # N3 image can never be patched with mismatched offsets.
    expected = {
        "kernel_image_size": LAYOUT_N3.image_size,
        "kallsyms_relative_base_at": 0xB40A00,
        "kallsyms_symbol_count": 85855,
        "init_offset": LAYOUT_N3.init_offset,
        "init_size": LAYOUT_N3.init_size,
        "init_text_size": LAYOUT_N3.init_text_size,
        "stock_fdt_nodes": LAYOUT_N3.fdt_node_count,
    }
    for key, value in expected.items():
        if key in hashes and int(hashes[key]) != int(value):
            raise ValueError(
                f"N3 profile {profile.id} {key}={hashes[key]!r} disagrees with N3 layout {value!r}"
            )
    return BuildProfile(
        build_incremental=str(data["build_incremental"]),
        firmware_version=str(data["firmware_version"]),
        kernel_release=str(data["kernel_release"]),
        kallsyms_relative_base_at=int(hashes["kallsyms_relative_base_at"]),
        kallsyms_symbol_count=int(hashes["kallsyms_symbol_count"]),
        system_map_sha256=str(hashes["system_map_sha256"]),
        init_text_sha256=str(hashes["init_text_sha256"]),
        stock_fdt_normalized_sha256=str(hashes["stock_fdt_normalized_sha256"]),
        stock_vendor_build_prop_sha256=str(hashes["stock_vendor_build_prop_sha256"]),
        stock_init_rc_sha256=str(hashes["stock_init_rc_sha256"]),
        product_config_sha256=str(hashes["stock_product_config_sha256"]),
        dji_json_sha256=str(hashes["stock_dji_json_sha256"]),
        spi_slave_mic_ko_sha256=str(hashes["stock_spi_slave_mic_ko_sha256"]),
        symbol_aliases=dict(N3_SYMBOL_ALIASES),
        layout=LAYOUT_N3,
        subtree_prefix=".n3-android",
        stock_init_bin_sha256=str(hashes["stock_init_sha256"]),
        stock_gps_hal_sha256=str(hashes["stock_gps_default_so_sha256"]),
        stock_fstab_e3t_sha256=str(hashes["stock_fstab_e3t_sha256"]),
        stock_init_mount_rc_sha256=str(hashes["stock_init_mount_rc_sha256"]),
        stock_media_storage_conf_sha256=str(hashes["stock_media_storage_conf_sha256"]),
    )


def detect_kernel_profile(image: bytes | bytearray, expected: BuildProfile) -> BuildProfile:
    """Verify the kernel dump carries the expected N3 Linux version banner."""
    if f"Linux version {expected.kernel_release} ".encode("ascii") not in image:
        raise ValueError(
            f"Kernel dump does not match N3 kernel release {expected.kernel_release!r}"
        )
    return expected
