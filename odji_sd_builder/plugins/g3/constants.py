# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Second Sight contributors (adapted from earlynerd/second-sight).
# See ATTRIBUTION.md and THIRD_PARTY_NOTICES.md.
"""Goggles 3 (G3) build pins and shared layout constants.

Adapted from earlynerd/second-sight (g3_sd_os/constants.py), MIT License,
Copyright (c) 2026 Second Sight contributors. See ATTRIBUTION.md and
THIRD_PARTY_NOTICES.md in this directory / the repository root.

Per-build verification pins are read from the repository's declarative
profiles/g3-*.json (the source of truth) rather than duplicated here. This
module keeps only shared hardware/stock facts and the profile adapter.
No proprietary DJI binaries or file contents are stored in this repository.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import copy
import os
from pathlib import Path
from typing import Any

from ...profile import Profile, load_profile


# Builds whose kernel patch layout and helpers this plugin knows how to handle.
# Their actual verification pins live in profiles/g3-<build>.json.
SUPPORTED_BUILDS = frozenset({"35808", "38460"})
SUPPORTED_DEVICE = "e3t_zv902"

DEFAULT_PROFILES_DIR = Path(__file__).resolve().parents[3] / "profiles"


def profiles_dir() -> Path:
    """Return the profile directory (honours ODJI_SD_BUILDER_PROFILES like core)."""
    override = os.environ.get("ODJI_SD_BUILDER_PROFILES")
    return Path(override) if override else DEFAULT_PROFILES_DIR


# Shared kernel/hardware layout constants across supported retail builds (35808, 38460)
KERNEL_VERSION_PREFIX = "#4 SMP PREEMPT_RT "
PAGE_SIZE = 4096
KERNEL_PHYS_START = 0x00080000
KERNEL_IMAGE_SIZE = 30_068_736  # 0x1CAD000
INIT_OFFSET = 0x00E60000
INIT_PHYS_START = KERNEL_PHYS_START + INIT_OFFSET  # 0x00EE0000
INIT_SIZE = 0x00090000  # 576 KiB (144 pages)
INIT_TEXT_SIZE = 0x00036A1C  # _sinittext (0xe60000) .. _einittext (0xe96a1c)

# Retail kexec load window
KEXEC_MEM_MIN = "0x5000000"
KEXEC_MEM_MAX = "0x1dffffff"

# Hardware DT paths
DT_EMMC = "/soc/ahb@f0000000/dwmmc0@f9300000"
DT_SD = "/soc/ahb@f0000000/dwsd0@f9304000"
DT_VISUB = "/soc/scmi/protocol@11/vi_mctf_sub"
DT_CAMERA = "/soc/cam_loader"

# Reserved ramoops layout
RAMOOPS_ADDRESS = 0x3B900000
RAMOOPS_SIZE = 0x100000

# Shared stock hashes identical across builds 35808 (01.00.1500) and 38460 (01.00.1600)
STOCK_INIT_BIN_SHA256 = "34ef4e4241b054e1f083e32265d7a5a4ec32c8aeed9297dc692c5bac883013bb"
STOCK_GPS_HAL_SHA256 = "57a7043d91e83775ac792c641e122f5cfc61703ce01225d068bc6d34dda79cfe"
NATARTOS_GPS_PROXY_SHA256 = "64766260b132c66bfabacede76e7829a74d2c2b4ccafac9484ecf68ad96ef490"
STOCK_LOGO_SHA256 = "f97c84296cbff116ffea5ce8235460f4f44be7a20b58e68ed34f2a1dd37f06d6"
STOCK_VENDOR_UUID = "57f8f4bc-abf4-655f-bf67-946fc0f9f25b"
STOCK_EARLY_MOUNT_RC_SHA256 = "4b5346a79275137284d74718a9131e780c0d5dc04e17e8b096eeeb08fd6a1c4e"
STOCK_FSTAB_E3T_SHA256 = "757ce6df4cf1b6cb55e167b244c91016bec699ba0c077452d263ffa8e754ba7e"
STOCK_MEDIA_STORAGE_CONF_SHA256 = "4c43620bcf1b32832ce7c59a4eaa2e914e6e073c8e9edb14d7e9935460e9d709"
STOCK_INIT_DEVTMPFS_RC_SHA256 = "440ada40e1fdd6385601b533f755790e0845ca49289cb6b459c787d78d0a0b42"
STOCK_INIT_ENVIRON_RC_SHA256 = "3ea9d09508e10ae4b0172302d4ad4554c786cc6ee7351f4c06fa2db73a80c7c7"

# Stock Iris display firmware hashes (identical across 35808 and 38460)
STOCK_IRIS_FIRMWARE_SHA256 = {
    "iris6.fw": "a5a14e1fc1f9fd01f16e4c93bdabfe1fe9faac8921e5c823d728418145c3d858",
    "p11_iris6_ccf1b.fw": "2c3328904409f90765f0ea8fed4af3956f6b170647e19873112b4f1119afd6fb",
    "p11_iris6_ccf2b.fw": "2f67c4ec82d27c6b8700b235831b911074ef91000263ad8b8cb469ecd91b4f2e",
    "p11_iris6_ccf3b.fw": "85833ca56484c91f2539bb3d38b683d4fd4f3ebb2dc2cad149610e021e3495a7",
}

# Stock /system/etc/init/*.rc files (all 19 identical across 35808 and 38460)
STOCK_SYSTEM_INIT_FILES = {
    "logd.rc": "6d3fe9cb8cab00efe90645e9864d852e23c440ba4f0ba79b37d4886a80356db2",
    "servicemanager.rc": "044ab296b26ea962354c1f904ecffe49960f757f7d0c20c24c0426d8003ae4a2",
    "dji_glasses.rc": "0816e36e19ce10fec01efe0fb4cf3994f7b9307943ffd86d760d0349f200a181",
    "dji_media_server.rc": "d0a4209335fdb18769c9a49e0e28369a1db552694427376ec89e601083698ad2",
    "dji_system.rc": "f29b665b6c7bb1246ddeea31b7544421b254a0fa02764a82f96acc758dd5408c",
    "dji_media_player.rc": "013e038378d9adb07b0107f5fc361c4a331e64b50ed34331144b76d6142a7a97",
    "dji_camera3.rc": "d416babd88029a760480efab9ab2d6fa25ebeb5b21b439bf397d1a9b6d9ebd06",
    "dji_arhome.rc": "6f7f294385d1cabfbba5f00fc01d4e870ce93f89511e7d7a66948e125ceb2ffb",
    "init.e3t.rc": "27a78ffe3a4d7e9ef6c6327fd1f3467d00594dd5a1f04e09a5c97bb626e9eee0",
    "dji_audio.rc": "5630f9d9526c4af7cbfa90e0d99091425320973fdb5fa26fe87b31f34c844ae4",
    "dji_blackbox.rc": "86215558f9ac25810996b0d34f3f387c07d7ec0ef1ed3abb40fe11974d44f17e",
    "dji_charger.rc": "b3d6ee343712eb82893bbb94aab011932144b802af46af3e0a06748089bcc845",
    "cam_log_dump.rc": "e8e38f012702b01f38f009831becd39e31ca7c2a965860addef99cd98e59b197",
    "tombstoned.rc": "1224a6de9b2708d606d21ad52d61df0b03925252f09d983b5889940456e95f67",
    "android.hardware.configstore@1.1-service.rc": "479e8182b470ac2901414a0d27e4c3d3b7f9fc1afdbe80bc17db45feeab7d042",
    "dji_agent.rc": "ef1c923cee2d49bc82fb7306279daf1907c48848caa3bcee2ff39a5fdbc4be2c",
    "dji_ftpd.rc": "98e13b2123ba55deed4dc65c634f1b985240cfd15592f0891f6059972d7cad07",
    "vold.rc": "7be60d01709d6fd2fe6349d6b6af41c04608d81a982195d7f5febdc310d36f11",
    "init.log.rc": "11fc2d6d845736c84d050be875677a75dd7af140c472792a572c81984cf5ab45",
}

# Stock kernel modules loaded by sdsvc.x (hashed on device during extract and verified in initramfs)
STOCK_MODULES = (
    "icc_chnl", "camecg_drv", "ask_dsp_pm", "ask_dsp_driver", "vc_encoder_pm_jpeg",
    "codec_pm", "codec_h265e_e3t", "codec_cdma_e3t", "codec_r2t_e3t", "codec_h264e_e3t",
    "vc_encoder", "vc_decoder", "dji_wl", "snd-soc-simple-card-utils", "snd-soc-simple-card",
    "designware_i2s", "snd-soc-dji-dummy-codec", "snd-hwdep", "snd-rawmidi", "snd-usbmidi-lib",
    "cfg80211", "ecc", "ecdh_generic", "bluetooth", "hci_uart", "spi-nrf52810-rx",
    "spi-slave-nrf52810-rx", "snd-usb-audio",
)

STOCK_MODULE_OPTIONS = {
    "vc_encoder_pm_jpeg": "enable_auto_suspend=1 platform=e3t",
    "codec_h265e_e3t": "enable_auto_suspend=1",
    "codec_cdma_e3t": "enable_auto_suspend=1",
    "codec_r2t_e3t": "enable_auto_suspend=1",
    "codec_h264e_e3t": "enable_auto_suspend=1",
    "vc_decoder": "platform=e3t",
}

# Upstream Alpine AArch64 initramfs (supplies open-source BusyBox + musl for initramfs)
ALPINE_INITRAMFS_URL = "https://dl-cdn.alpinelinux.org/alpine/v3.21/releases/aarch64/netboot/initramfs-virt"


@dataclass(frozen=True)
class BuildProfile:
    """Fail-closed per-build verification pins for a supported retail firmware release."""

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
    custom_os: dict[str, Any] | None = None
    profile_id: str = ""

    @property
    def subtree_name(self) -> str:
        return f".g3-android-{self.build_incremental}"

    @property
    def subtree_path(self) -> str:
        return f"/{self.subtree_name}"

    @property
    def stock_root_files(self) -> dict[str, tuple[str, str]]:
        return {
            "stock_init.rc": ("/init.rc", self.stock_init_rc_sha256),
            "stock_init.devtmpfs.rc": ("/init.devtmpfs.rc", STOCK_INIT_DEVTMPFS_RC_SHA256),
            "stock_init.environ.rc": ("/init.environ.rc", STOCK_INIT_ENVIRON_RC_SHA256),
        }

    @property
    def stock_config_files(self) -> dict[str, tuple[str, str]]:
        return {
            "product_config.sh": ("/system/bin/product_config.sh", self.product_config_sha256),
            "dji.json": ("/system/etc/dji.json", self.dji_json_sha256),
            "fstab.e3t": ("/vendor/etc/fstab.e3t", STOCK_FSTAB_E3T_SHA256),
            "media_storage_conf.json": ("/system/etc/media_storage_conf.json", STOCK_MEDIA_STORAGE_CONF_SHA256),
        }


def _require_sha(value: object, label: str) -> str:
    if not isinstance(value, str) or len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
        raise ValueError(f"profile stock_hashes.{label} must be a lowercase 64-hex SHA-256")
    return value


def _require_int(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"profile stock_hashes.{label} must be an integer")
    return value


def profile_from_core(profile: Profile) -> BuildProfile:
    """Adapt a core Profile (profiles/g3-*.json) into the plugin's BuildProfile.

    Fail closed on non-G3, non-ready, unknown-build or incomplete profiles.
    """
    if profile.plugin != "g3" or profile.family != "g3":
        raise ValueError(
            f"profile {profile.id!r} targets plugin={profile.plugin!r} family={profile.family!r}, not g3"
        )
    if profile.device != SUPPORTED_DEVICE:
        raise ValueError(f"profile {profile.id!r} targets device {profile.device!r}, expected {SUPPORTED_DEVICE!r}")
    if profile.status != "ready":
        raise ValueError(f"profile {profile.id!r} status is {profile.status!r}; G3 builds require a ready profile")
    if profile.build_incremental not in SUPPORTED_BUILDS:
        raise ValueError(
            f"Unsupported G3 build: {profile.build_incremental!r} "
            f"(supported: {', '.join(sorted(SUPPORTED_BUILDS))})"
        )

    data = profile.data
    hashes = data.get("stock_hashes")
    if not isinstance(hashes, dict):
        raise ValueError(f"profile {profile.id!r} requires a stock_hashes object")

    for key in ("build_incremental", "firmware_version", "kernel_release"):
        if key in hashes and str(hashes[key]) != str(data.get(key)):
            raise ValueError(
                f"profile {profile.id!r} {key}={data.get(key)!r} disagrees with stock_hashes.{key}={hashes[key]!r}"
            )

    def req_hash(key: str) -> str:
        if key not in hashes:
            raise ValueError(f"profile {profile.id!r} stock_hashes is missing {key!r}")
        return _require_sha(hashes[key], key)

    def req_int(key: str) -> int:
        if key not in hashes:
            raise ValueError(f"profile {profile.id!r} stock_hashes is missing {key!r}")
        return _require_int(hashes[key], key)

    extra_root = hashes.get("extra_root_services", [])
    extra_props = hashes.get("extra_product_properties", [])
    aliases = hashes.get("symbol_aliases", {})
    if not isinstance(extra_root, list) or not all(isinstance(x, str) for x in extra_root):
        raise ValueError(f"profile {profile.id!r} stock_hashes.extra_root_services must be a list of strings")
    if not isinstance(extra_props, list) or not all(isinstance(x, str) for x in extra_props):
        raise ValueError(f"profile {profile.id!r} stock_hashes.extra_product_properties must be a list of strings")
    if not isinstance(aliases, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in aliases.items()):
        raise ValueError(f"profile {profile.id!r} stock_hashes.symbol_aliases must be a string map")
    custom_os = data.get("custom_os")
    if custom_os is not None:
        from ...core.overlay import validate_custom_os_profile

        validate_custom_os_profile(custom_os)
        if not isinstance(custom_os, dict):
            raise ValueError(f"profile {profile.id!r} custom_os must be an object")

    return BuildProfile(
        build_incremental=profile.build_incremental,
        firmware_version=profile.firmware_version,
        kernel_release=profile.kernel_release,
        kallsyms_relative_base_at=req_int("kallsyms_relative_base_at"),
        kallsyms_symbol_count=req_int("kallsyms_symbol_count"),
        system_map_sha256=req_hash("system_map_sha256"),
        init_text_sha256=req_hash("init_text_sha256"),
        stock_fdt_normalized_sha256=req_hash("stock_fdt_normalized_sha256"),
        stock_vendor_build_prop_sha256=req_hash("stock_vendor_build_prop_sha256"),
        stock_init_rc_sha256=req_hash("stock_init_rc_sha256"),
        product_config_sha256=req_hash("product_config_sha256"),
        dji_json_sha256=req_hash("dji_json_sha256"),
        spi_slave_mic_ko_sha256=req_hash("spi_slave_mic_ko_sha256"),
        extra_root_services=tuple(extra_root),
        extra_product_properties=tuple(extra_props),
        symbol_aliases=dict(aliases),
        custom_os=copy.deepcopy(custom_os) if isinstance(custom_os, dict) else None,
        profile_id=profile.id,
    )


def load_build_profiles(directory: Path | None = None) -> dict[str, BuildProfile]:
    """Load all ready G3 profiles from profiles/g3-*.json (fail closed)."""
    root = directory if directory is not None else profiles_dir()
    if not root.is_dir():
        raise ValueError(f"profiles directory not found: {root}")
    result: dict[str, BuildProfile] = {}
    for path in sorted(root.glob("g3-*.json")):
        core = load_profile(path)
        if core.family != "g3" or core.plugin != "g3" or core.status != "ready":
            continue
        build = profile_from_core(core)
        if build.build_incremental in result:
            raise ValueError(f"duplicate G3 profile for build {build.build_incremental}")
        result[build.build_incremental] = build
    if not result:
        raise ValueError(f"no supported G3 profiles found in {root}")
    return result


def supported_builds_desc(directory: Path | None = None) -> str:
    profiles = load_build_profiles(directory)
    return ", ".join(f"{p.build_incremental} ({p.firmware_version})" for p in profiles.values())


def profile_for_build(build: str, directory: Path | None = None) -> BuildProfile:
    """Look up a supported BuildProfile by ro.build.version.incremental (fail-closed)."""
    profiles = load_build_profiles(directory)
    profile = profiles.get(build)
    if profile is None:
        raise RuntimeError(
            f"Unsupported goggles build: ro.build.version.incremental={build!r} "
            f"(supported retail builds: {supported_builds_desc(directory)})"
        )
    return profile


def profile_for_release(release: str, directory: Path | None = None) -> BuildProfile:
    """Look up a supported BuildProfile by Linux kernel release string (fail-closed)."""
    profiles = load_build_profiles(directory)
    for profile in profiles.values():
        if profile.kernel_release == release:
            return profile
    raise ValueError(
        f"Unsupported kernel release: {release!r} "
        f"(supported: {', '.join(p.kernel_release for p in profiles.values())})"
    )


def detect_kernel_profile(image: bytes | bytearray, directory: Path | None = None) -> BuildProfile:
    """Identify the supported BuildProfile from the Linux version banner in a kernel dump."""
    profiles = load_build_profiles(directory)
    matches = [
        p for p in profiles.values()
        if f"Linux version {p.kernel_release} ".encode("ascii") in image
    ]
    if len(matches) != 1:
        raise ValueError(
            f"Kernel dump does not match a unique supported retail release "
            f"({', '.join(p.kernel_release for p in profiles.values())})"
        )
    return matches[0]


def default_profile(directory: Path | None = None) -> BuildProfile:
    """Default profile retained for functions whose caller did not pass one."""
    return profile_for_build("35808", directory)
