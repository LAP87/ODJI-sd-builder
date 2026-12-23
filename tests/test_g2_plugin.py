"""Device-free tests for the G2 partial profile/plugin scaffold."""
from __future__ import annotations

import copy
import hashlib
import io
import json
import os
import shutil
import struct
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from elftools.elf.elffile import ELFFile

from odji_sd_builder.cli import main as cli_main
from odji_sd_builder.core.overlay import (
    OverlayError,
    parse_overlay_manifest,
    policy_from_profile,
    validate_custom_os_profile,
)
from odji_sd_builder.core.plugin_api import BuildError, BuildOptions, StockValidationError
from odji_sd_builder.core.registry import load_plugin
from odji_sd_builder.plugins import describe_plugins
from odji_sd_builder.plugins.g2 import configs as g2_configs
from odji_sd_builder.plugins.g2.constants import (
    DT_EMMC,
    DT_MCTF2,
    DT_SD,
    DT_SDIO,
    DT_SD_DISABLED,
    G2BuildProfile,
    G2KernelLayout,
    RAMOOPS_ADDRESS,
    RAMOOPS_SIZE,
    build_g2_profile,
)
from odji_sd_builder.plugins.g2.fdt import (
    FDT_MAGIC,
    _encode_tree,
    build_g2_bootargs,
    build_sd_dtb,
    extract_forwarded_bootargs,
    normalized_fdt_sha256,
    parse_fdt,
)
from odji_sd_builder.plugins.g2.kallsyms import decode_kallsyms
from odji_sd_builder.profile import Profile, ProfileError, find_profile, list_profiles, load_profile, validate_profile

REPO = Path(__file__).resolve().parents[1]
PROFILES = REPO / "profiles"
G2_PROFILE = PROFILES / "g2-19109.json"


class G2ScaffoldTests(unittest.TestCase):
    def test_profile_is_partial_and_fails_closed(self) -> None:
        profile = load_profile(G2_PROFILE)
        self.assertEqual(profile.family, "g2")
        self.assertEqual(profile.device, "e3t_zv900")
        self.assertEqual(profile.status, "partial")
        self.assertEqual(profile.data["module_build"], "10.00.81.84")
        self.assertEqual(profile.firmware_version, "01.12.0000")
        self.assertIn("g2-19109", [p.id for p in list_profiles(PROFILES)])
        dvr = profile.data["quirks"]["dvr"]
        self.assertEqual(dvr["param_size"], 336)
        self.assertEqual(dvr["venc_offset"], "0x4c")
        self.assertEqual(dvr["path_offset"], "0x50")
        self.assertEqual(
            dvr["record_key_symbol"],
            "_ZN11GlassCoolie27handleRecordCaptureKeyEventEbh",
        )
        self.assertEqual(
            dvr["record_event_symbol"],
            "_ZN11GlassCoolie17handleRecordEventEh",
        )

        raw = json.loads(G2_PROFILE.read_text(encoding="utf-8"))
        raw["status"] = "ready"
        raw["stock_hashes"] = {}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.json"
            path.write_text(json.dumps(raw), encoding="utf-8")
            with self.assertRaises(ProfileError):
                load_profile(path)

    def test_plugin_metadata_and_registry(self) -> None:
        plugin = load_plugin("g2")
        self.assertEqual(plugin.name, "g2")
        listed = {p["name"]: p for p in describe_plugins()}
        self.assertEqual(listed["g2"]["status"], "partial")
        self.assertEqual(listed["g2"]["devices"], ["e3t_zv900"])

    def test_validate_stock_missing_dir_fails_closed(self) -> None:
        profile = find_profile(list_profiles(PROFILES), "g2-19109")
        plugin = load_plugin("g2")
        with self.assertRaises(StockValidationError):
            plugin.validate_stock(profile, Path("/nonexistent/g2-stock"))

    def test_validate_stock_accepts_matching_tree_and_rejects_tamper(self) -> None:
        profile = find_profile(list_profiles(PROFILES), "g2-19109")
        raw = profile.data
        pins = raw["stock_files"]
        identities = raw["identity_properties"]
        # Build a tiny synthetic tree whose files match the profile pins? The
        # real pins are hashes of stock files, so instead use a copied profile
        # with synthetic pins to exercise the validator without stock blobs.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            contents = {}
            for rel in pins:
                data = b"g2-test-" + rel.encode()
                contents[rel] = data
                p = root / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(data)
            # Overwrite prop files with identity lines.
            for rel in ("system/build.prop", "vendor/default.prop"):
                lines = [
                    f"{item['key']}={item['value']}"
                    for item in identities if item["path"] == rel
                ]
                data = ("\n".join(lines) + "\n").encode()
                contents[rel] = data
                (root / rel).write_bytes(data)
            fake_profile = {**raw, "stock_files": {
                rel: hashlib.sha256(data).hexdigest() for rel, data in contents.items()
            }}
            prof = Profile(path=G2_PROFILE, data=fake_profile)
            report = load_plugin("g2").validate_stock(prof, root)
            self.assertTrue(report["verified"])
            self.assertTrue(report["custom_os_configured"])
            self.assertEqual(report["kernel_image_size"], 20160512)
            self.assertEqual(len(report["boot_modules"]), 28)
            self.assertEqual(report["identity"]["ro.build.version.incremental"], "19109")
            # tamper one file -> fail closed
            (root / "system/etc/dji.json").write_bytes(b"tampered")
            with self.assertRaises(StockValidationError):
                load_plugin("g2").validate_stock(prof, root)

    def test_g2_live_derived_pins_and_custom_os_policy(self) -> None:
        profile = load_profile(G2_PROFILE)
        raw = profile.data
        hashes = raw["stock_hashes"]
        self.assertEqual(hashes["kernel_image_size"], 20160512)
        self.assertEqual(hashes["kernel_phys_start"], 524288)
        self.assertEqual(hashes["kallsyms_symbol_count"], 78788)
        self.assertEqual(hashes["selinux_enforcing_phys"], "0x12c85b4")
        self.assertEqual(hashes["stock_fdt_nodes"], 935)
        self.assertEqual(hashes["init_offset"], 13500416)
        self.assertEqual(hashes["init_phys_start"], 14024704)
        self.assertEqual(hashes["init_size"], 1310720)
        self.assertEqual(hashes["init_text_size"], 285284)
        self.assertEqual(len(raw["boot_modules"]), 28)
        self.assertEqual(raw["required_bootargs"], ["fc_sn_addr", "production_sn", "board_sn", "chip_sn"])
        self.assertEqual(raw["dt_nodes"]["emmc"], "/soc/ahb@f0000000/dwmmc0@f9300000")
        self.assertEqual(raw["dt_nodes"]["sd"], "/soc/ahb@f0000000/dwsd0@f9304000")

        normalized = validate_custom_os_profile(raw["custom_os"])
        self.assertEqual(normalized["allowed_roots"], ["/vendor", "/data"])
        self.assertEqual(normalized["supported_kinds"], ["flat-v1", "script"])
        self.assertEqual(normalized["boot"]["service"], "g2_custom_os")
        self.assertEqual(normalized["boot"]["preload"], "/vendor/g2_custom_os.so")
        self.assertEqual(normalized["boot"]["script"], "/data/g2/custom_os_handoff.sh")
        preserved = normalized["vendor"]["preserve_files_sha256"]
        self.assertEqual(preserved["build.prop"], raw["stock_files"]["vendor/build.prop"])
        self.assertEqual(preserved["default.prop"], raw["stock_files"]["vendor/default.prop"])
        self.assertEqual(preserved["lib64/libpwirispq.so"], hashes["stock_vendor_libpwirispq_so_sha256"])

        policy = policy_from_profile(raw)
        valid_manifest = {
            "schema_version": 1,
            "name": "g2-policy-test",
            "kind": "script",
            "dirs": [
                {"target": "/data/g2", "mode": "0771", "label": "system_data_file"},
                {"target": "/data/local/tmp/tool", "mode": "0700", "label": "shell_data_file"},
            ],
            "files": [
                {
                    "src": "vendor/g2_custom_os.so",
                    "target": "/vendor/g2_custom_os.so",
                    "mode": "0644",
                    "label": "vendor_file",
                    "size": 3,
                    "sha256": hashlib.sha256(b"so!").hexdigest(),
                },
                {
                    "src": "data/g2/custom_os_handoff.sh",
                    "target": "/data/g2/custom_os_handoff.sh",
                    "mode": "0755",
                    "label": "system_data_file",
                    "size": 2,
                    "sha256": hashlib.sha256(b"sh").hexdigest(),
                },
            ],
        }
        parsed = parse_overlay_manifest(valid_manifest, policy)
        self.assertEqual(len(parsed.files), 2)

        for mutate in (
            lambda d: d["files"][0].update(target="/vendor/sub/nested.so"),
            lambda d: d["files"][0].update(target="/vendor/build.prop"),
            lambda d: d["files"][0].update(target="/vendor/default.prop"),
            lambda d: d["files"][0].update(target="/vendor/lib64/libpwirispq.so"),
            lambda d: d["files"][0].update(target="/system/bin/x"),
            lambda d: d.update(kind="bad-kind"),
        ):
            bad = copy.deepcopy(valid_manifest)
            mutate(bad)
            with self.assertRaises(OverlayError):
                parse_overlay_manifest(bad, policy)

        bad_prof = copy.deepcopy(raw)
        bad_prof["custom_os"]["boot"]["script"] = "/system/bad.sh"
        with self.assertRaises(ProfileError):
            validate_profile(bad_prof)

        with tempfile.TemporaryDirectory() as tmp:
            ov = Path(tmp) / "overlay"
            (ov / "vendor").mkdir(parents=True)
            (ov / "data/g2").mkdir(parents=True)
            (ov / "vendor/g2_custom_os.so").write_bytes(b"so!")
            (ov / "data/g2/custom_os_handoff.sh").write_bytes(b"sh")
            mpath = ov / "overlay.json"
            mpath.write_text(json.dumps(valid_manifest), encoding="utf-8")
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                rc = cli_main([
                    "validate-overlay", "--profile", "g2-19109",
                    "--manifest", str(mpath), "--overlay-root", str(ov), "--json",
                ])
            self.assertEqual(rc, 0, err.getvalue())
            self.assertEqual(json.loads(out.getvalue())["counts"]["files"], 2)

    def test_build_is_refused_for_partial_profile(self) -> None:
        plugin = load_plugin("g2")
        profile = find_profile(list_profiles(PROFILES), "g2-19109")
        opts = BuildOptions(stock_dir=Path("/nonexistent"), work_dir=Path("."), out_dir=Path("."))
        with self.assertRaises(BuildError):
            plugin.build(profile, opts)


def _make_synthetic_g2_fdt(bootargs: bytes) -> bytes:
    root = {
        "name": "",
        "props": [],
        "children": [
            {
                "name": "chosen",
                "props": [
                    ("bootargs", bootargs),
                    ("linux,initrd-start", struct.pack(">I", 0x04400000)),
                    ("linux,initrd-end", struct.pack(">I", 0x04665A00)),
                ],
                "children": [],
            },
            {
                "name": "memory",
                "props": [("reg", struct.pack(">QQ", 0, 0x40000000))],
                "children": [],
            },
            {
                "name": "reserved-memory",
                "props": [],
                "children": [
                    {
                        "name": "pstore@3b900000",
                        "props": [("reg", struct.pack(">QQ", RAMOOPS_ADDRESS, RAMOOPS_SIZE))],
                        "children": [],
                    }
                ],
            },
            {
                "name": "ramoops",
                "props": [
                    ("compatible", b"ramoops\0"),
                    ("reg", struct.pack(">QQ", RAMOOPS_ADDRESS, RAMOOPS_SIZE)),
                    ("console-size", struct.pack(">I", 0x80000)),
                    ("record-size", struct.pack(">I", 0x20000)),
                ],
                "children": [],
            },
            {
                "name": "soc",
                "props": [],
                "children": [
                    {
                        "name": "ahb@f0000000",
                        "props": [],
                        "children": [
                            {
                                "name": "dwmmc0@f9300000",
                                "props": [
                                    ("compatible", b"dji,sdhci\0"),
                                    ("non-removable", b""),
                                    ("status", b"okay\0"),
                                ],
                                "children": [],
                            },
                            {
                                "name": "dwsd0@f9304000",
                                "props": [
                                    ("compatible", b"dji,sdhci\0"),
                                    ("status", b"okay\0"),
                                ],
                                "children": [],
                            },
                            {
                                "name": "dwsd1@f9308000",
                                "props": [
                                    ("compatible", b"dji,sdhci\0"),
                                    ("status", b"disabled\0"),
                                ],
                                "children": [],
                            },
                            {
                                "name": "dwsdio@f9308000",
                                "props": [
                                    ("compatible", b"dji,sdhci\0"),
                                    ("non-removable", b""),
                                    ("status", b"okay\0"),
                                ],
                                "children": [],
                            },
                        ],
                    },
                    {
                        "name": "mctf2@f3800000",
                        "props": [
                            ("compatible", b"dji,mctf2\0"),
                            ("status", b"okay\0"),
                        ],
                        "children": [],
                    },
                ],
            },
        ],
    }
    body, strings = _encode_tree(root)
    resv = struct.pack(">QQ", 0, 0)
    start = 40 + len(resv)
    hdr = struct.pack(
        ">10I", FDT_MAGIC, start + len(body) + len(strings), start,
        start + len(body), 40, 17, 16, 0, len(strings), len(body),
    )
    return hdr + resv + body + strings


def _make_synthetic_g2_kernel() -> tuple[bytes, G2BuildProfile]:
    rel_base = 0xFFFFFF8008080000
    syms = [(0, "T", "_text"), (0x800, "T", "_stext"), (0x1000, "B", "selinux_enforcing")]
    # Single-byte ASCII token table: token[i] = bytes([i]) except 0 = b""
    tok_table = bytearray()
    tok_idx = []
    for i in range(256):
        tok_idx.append(len(tok_table))
        tok_table.extend((b"" if i == 0 else bytes([i])) + b"\0")
    names = bytearray()
    for off, kind, name in syms:
        raw = (kind + name).encode("ascii")
        names.append(len(raw))
        names.extend(raw)
    offsets = struct.pack(f"<{len(syms)}i", *(s[0] for s in syms))
    markers = struct.pack("<Q", 0)
    tok_indices = struct.pack("<256H", *tok_idx)

    img = bytearray(0x4000)
    img[56:60] = b"ARM\x64"
    banner = b"Linux version 4.9.130-rt125-gcc9451ce (test)\0"
    img[0x100:0x100 + len(banner)] = banner
    off_at, base_at, num_at, names_at, markers_at, tok_at, tok_idx_at = (
        0x1000, 0x1100, 0x1108, 0x1200, 0x1400, 0x1500, 0x1800,
    )
    img[off_at:off_at + len(offsets)] = offsets
    struct.pack_into("<Q", img, base_at, rel_base)
    struct.pack_into("<I", img, num_at, len(syms))
    img[names_at:names_at + len(names)] = names
    img[markers_at:markers_at + len(markers)] = markers
    img[tok_at:tok_at + len(tok_table)] = tok_table
    img[tok_idx_at:tok_idx_at + len(tok_indices)] = tok_indices

    hasher = hashlib.sha256()
    for off, kind, name in syms:
        hasher.update(f"{rel_base + off:016x} {kind} {name}\n".encode("ascii"))

    layout = G2KernelLayout(
        name="g2-test",
        image_size=len(img),
        init_offset=0x2000,
        init_size=0x1000,
        init_text_size=0x400,
        fdt_node_count=11,
        kallsyms_offsets_at=off_at,
        kallsyms_relative_base_at=base_at,
        kallsyms_num_syms_at=num_at,
        kallsyms_names_at=names_at,
        kallsyms_markers_at=markers_at,
        kallsyms_token_table_at=tok_at,
        kallsyms_token_index_at=tok_idx_at,
        kallsyms_symbol_count=len(syms),
        kallsyms_relative_base=rel_base,
        selinux_enforcing_phys=0x81000,
    )
    bp = G2BuildProfile(
        device="e3t_zv900",
        build_incremental="19109",
        firmware_version="01.12.0000",
        module_build="10.00.81.84",
        kernel_release="4.9.130-rt125-gcc9451ce",
        kallsyms_offsets_at=off_at,
        kallsyms_relative_base_at=base_at,
        kallsyms_num_syms_at=num_at,
        kallsyms_names_at=names_at,
        kallsyms_markers_at=markers_at,
        kallsyms_token_table_at=tok_at,
        kallsyms_token_index_at=tok_idx_at,
        kallsyms_symbol_count=len(syms),
        kallsyms_relative_base=rel_base,
        system_map_sha256=hasher.hexdigest(),
        stock_fdt_normalized_sha256="",
        selinux_enforcing_phys=0x81000,
        layout=layout,
    )
    return bytes(img), bp


class G2ModulesUnitTests(unittest.TestCase):
    def test_kallsyms_decoder_and_tamper_checks(self) -> None:
        img, bp = _make_synthetic_g2_kernel()
        symmap = decode_kallsyms(img, bp)
        self.assertEqual(len(symmap.symbols), 3)
        self.assertEqual(symmap.offset("selinux_enforcing"), 0x1000)

        bad_magic = bytearray(img)
        bad_magic[56:60] = b"NOPE"
        with self.assertRaises(ValueError):
            decode_kallsyms(bad_magic, bp)

        bad_marker = bytearray(img)
        struct.pack_into("<Q", bad_marker, bp.kallsyms_markers_at, 7)
        with self.assertRaises(ValueError):
            decode_kallsyms(bad_marker, bp)

        bad_tok = bytearray(img)
        struct.pack_into("<H", bad_tok, bp.kallsyms_token_index_at, 99)
        with self.assertRaises(ValueError):
            decode_kallsyms(bad_tok, bp)

        bad_sha = G2BuildProfile(**{**bp.__dict__, "system_map_sha256": "0" * 64})
        with self.assertRaises(ValueError):
            decode_kallsyms(img, bad_sha)

    def test_fdt_transform_and_clean_bootargs(self) -> None:
        stock_ba = (
            b"earlycon=uart8250,mmio32,0xf8020000 console=ttyS0,921600 "
            b"mp_state=production fc_sn_addr=0x1000 chip_sn=AAA board_sn=BBB "
            b"production_sn=CCC wifi_key=SECRET androidboot.hw_version=1 @@@@@@\0"
        )
        stock = _make_synthetic_g2_fdt(stock_ba)
        norm = normalized_fdt_sha256(stock)
        profile = load_profile(G2_PROFILE)
        bp = build_g2_profile(profile)
        test_bp = G2BuildProfile(
            **{
                **bp.__dict__,
                "stock_fdt_normalized_sha256": norm,
                "layout": G2KernelLayout(**{**bp.layout.__dict__, "fdt_node_count": len(parse_fdt(stock))}),
            }
        )
        forwarded = extract_forwarded_bootargs(stock)
        self.assertIn("fc_sn_addr=0x1000", forwarded)
        self.assertIn("chip_sn=AAA", forwarded)

        ba_perm = build_g2_bootargs("a" * 32, forwarded, "permissive")
        self.assertIn("androidboot.selinux=permissive", ba_perm)
        self.assertNotIn("enforcing=1", ba_perm)
        self.assertNotIn("initcall_debug", ba_perm)
        self.assertNotIn("lsm=", ba_perm)
        for leak in ("chip_sn=", "board_sn=", "production_sn=", "wifi_key=", "SECRET"):
            self.assertNotIn(leak, ba_perm)

        ba_enf = build_g2_bootargs("a" * 32, forwarded, "enforcing")
        self.assertIn("enforcing=1", ba_enf)
        self.assertIn("androidboot.selinux=enforcing", ba_enf)

        dtb, rep = build_sd_dtb(stock, ba_perm, test_bp)
        staged = parse_fdt(dtb)
        orig = parse_fdt(stock)
        self.assertEqual(rep["changed_nodes"], ["/chosen", DT_EMMC])
        self.assertEqual(staged[DT_EMMC]["props"]["status"], b"disabled\0")
        self.assertEqual(staged[DT_SD]["props"]["status"], b"okay\0")
        self.assertEqual(staged[DT_SD_DISABLED]["props"]["status"], b"disabled\0")
        self.assertEqual(staged[DT_SDIO]["props"]["status"], b"okay\0")
        self.assertEqual(staged[DT_MCTF2]["props"]["status"], b"okay\0")
        for path in orig:
            if path not in ("/chosen", DT_EMMC):
                self.assertEqual(staged[path], orig[path])

        tampered = _make_synthetic_g2_fdt(b"console=ttyS0\0")
        bad_bp = G2BuildProfile(**{**test_bp.__dict__, "stock_fdt_normalized_sha256": "f" * 64})
        with self.assertRaises(ValueError):
            build_sd_dtb(tampered, ba_perm, bad_bp)

    def test_dual_volume_storage_and_fstab_generators(self) -> None:
        stock_json = json.dumps({
            "master_device": "STORAGE_MGR_DEV_INDEX_INTERNAL",
            "storage_dev_list": [
                {
                    "storage_type": "STORAGE_MGR_DEV_TYPE_EMMC",
                    "dev_index": "STORAGE_MGR_DEV_INDEX_EXTERNAL0",
                    "root": "/mnt/media_rw/emulated",
                    "reserved": 51200,
                    "vold_client_id": "DUSS_STORAGE_EMMC0",
                    "check_speed": False,
                    "visibility": False,
                },
                {
                    "storage_type": "STORAGE_MGR_DEV_TYPE_SDCARD0",
                    "dev_index": "STORAGE_MGR_DEV_INDEX_INTERNAL",
                    "root": "/mnt/media_rw/sdcard0",
                    "reserved": 204800,
                    "vold_client_id": "DUSS_STORAGE_UNKNOWN",
                    "check_speed": True,
                    "visibility": True,
                },
            ],
        }).encode("utf-8")
        out_json = json.loads(g2_configs.generate_dvr_storage_json(stock_json))
        types = {e["storage_type"]: e for e in out_json["storage_dev_list"]}
        self.assertEqual(types["STORAGE_MGR_DEV_TYPE_EMMC"]["root"], "/mnt/media_rw/emulated")
        self.assertFalse(types["STORAGE_MGR_DEV_TYPE_EMMC"]["visibility"])
        self.assertEqual(types["STORAGE_MGR_DEV_TYPE_SDCARD0"]["root"], "/mnt/media_rw/sdcard0")
        self.assertTrue(types["STORAGE_MGR_DEV_TYPE_SDCARD0"]["visibility"])
        with self.assertRaises(ValueError):
            g2_configs.generate_dvr_storage_json(b'{"storage_dev_list": []}')

        stock_fstab = (
            "/dev/block/by-name/media auto auto defaults "
            "voldmanaged=emulated:auto,fs_label=InternalStorage,no_exportpc\n"
            "/devices/platform/soc/f0000000.ahb/f9304000.dwsd0/mmc_host/mmc1/mmc1* auto auto defaults "
            "voldmanaged=sdcard0:auto,noemulatedsd,fs_label=SD_Card\n"
        ).encode("utf-8")
        out_fstab = g2_configs.generate_sd_vold_fstab(stock_fstab).decode("utf-8")
        self.assertIn("voldmanaged=emulated:auto,fs_label=InternalStorage,no_exportpc", out_fstab)
        self.assertIn("voldmanaged=sdcard0:auto,noemulatedsd,fs_label=SD_Card", out_fstab)
        self.assertNotIn("mmcblk0", out_fstab)
        with self.assertRaises(ValueError):
            g2_configs.generate_sd_vold_fstab(b"# empty\n")

    def test_plan_option_matrix_and_conflicts(self) -> None:
        raw = json.loads(G2_PROFILE.read_text(encoding="utf-8"))
        pins = raw["stock_files"]
        identities = raw["identity_properties"]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            contents = {}
            for rel in pins:
                data = b"g2-plan-" + rel.encode()
                contents[rel] = data
                p = root / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(data)
            for rel in ("system/build.prop", "vendor/default.prop"):
                data = ("\n".join(
                    f"{i['key']}={i['value']}" for i in identities if i["path"] == rel
                ) + "\n").encode()
                contents[rel] = data
                (root / rel).write_bytes(data)
            prof = Profile(
                path=G2_PROFILE,
                data={**raw, "stock_files": {r: hashlib.sha256(d).hexdigest() for r, d in contents.items()}},
            )
            plugin = load_plugin("g2")
            plan = plugin.plan(
                prof,
                BuildOptions(
                    stock_dir=root, work_dir=root / "w", out_dir=root / "o",
                    options={"selinux": "enforcing", "odji_menu": "1", "autoboot": "1"},
                ),
            )
            self.assertFalse(plan["ready"])
            self.assertTrue(plan["companion_ready"])
            self.assertEqual(plan["selinux"], "enforcing")
            self.assertEqual(plan["custom_os_hook"]["service"], "g2_custom_os")
            self.assertEqual(plan["odji_menu"]["preload"], "/vendor/g2_odji_menu.so")
            self.assertEqual(plan["autoboot"]["mode"], "cache-trigger")
            self.assertIn("g2_odji_menu.so", plan["outputs"])
            self.assertIn("autoboot/g2sd.so", plan["outputs"])

            with self.assertRaises(BuildError):
                plugin.plan(
                    prof,
                    BuildOptions(
                        stock_dir=root, work_dir=root / "w", out_dir=root / "o",
                        options={"odji_menu": "1", "custom_os_hook": "0"},
                    ),
                )


ENV_G2_STOCK = os.environ.get("ODJI_G2_STOCK_DIR")
ENV_G2_LIVE = os.environ.get("ODJI_G2_LIVE_DIR")
ENV_ZIG = os.environ.get("ODJI_ZIG")
HAVE_G2_REAL = bool(
    ENV_G2_STOCK and ENV_G2_LIVE and ENV_ZIG
    and Path(ENV_G2_STOCK).is_dir()
    and Path(ENV_G2_LIVE).is_dir()
    and Path(ENV_ZIG).is_file()
)


@unittest.skipUnless(
    HAVE_G2_REAL,
    "set ODJI_G2_STOCK_DIR, ODJI_G2_LIVE_DIR and ODJI_ZIG to run real G2 artifact tests",
)
class G2LocalRealArtifactTests(unittest.TestCase):
    def test_real_g2_validate_kallsyms_fdt_and_companion_bundle(self) -> None:
        profile = load_profile(G2_PROFILE)
        plugin = load_plugin("g2")
        stock_dir = Path(ENV_G2_STOCK)
        live_dir = Path(ENV_G2_LIVE)
        warm = live_dir / "warm-kernel.img"
        fdt = live_dir / "stock_live.dtb"

        with tempfile.TemporaryDirectory(prefix="odji-g2-companion-") as tmp:
            out_dir = Path(tmp) / "out"
            work_dir = Path(tmp) / "work"
            opts = BuildOptions(
                stock_dir=stock_dir,
                work_dir=work_dir,
                out_dir=out_dir,
                options={
                    "warm_kernel": str(warm),
                    "stock_fdt": str(fdt),
                    "odji_menu": "1",
                    "autoboot": "1",
                    "zig": ENV_ZIG,
                },
            )
            plan = plugin.plan(profile, opts)
            self.assertFalse(plan["ready"])
            self.assertTrue(plan["stock_validation"]["kallsyms_verified"])
            self.assertEqual(plan["stock_validation"]["kallsyms_symbol_count"], 78788)
            self.assertTrue(plan["stock_validation"]["fdt_verified"])
            self.assertEqual(plan["stock_validation"]["stock_fdt_nodes"], 935)
            self.assertTrue(plan["stock_validation"]["libew_gls_verified"])
            self.assertTrue(plan["stock_validation"]["dji_glasses_verified"])

            result = plugin.build_companion(profile, opts)
            for rel in (
                "g2_custom_os.so",
                "g2_odji_menu.so",
                "odji_menu/custom_os_handoff.sh",
                "odji_menu/odji_select.sh",
                "autoboot/g2sd.so",
                "autoboot/g2sd_boot.rc",
                "autoboot/g2sd_autoboot.sh",
                "autoboot/trigger/upgrade_info",
                "autoboot/trigger/UP_INFO_BLK_UP_TEST_SAVED_CMD",
                "retail-ram.dtb",
                "bootargs",
                "root_uuid",
                "configs/media_storage_conf.json",
                "configs/vold.fstab",
                "manifest.json",
                "checksums.sha256",
            ):
                self.assertIn(rel, result.files)
                self.assertTrue(result.files[rel].is_file(), rel)

            for so_rel in ("g2_custom_os.so", "g2_odji_menu.so", "autoboot/g2sd.so"):
                so_path = result.files[so_rel]
                self.assertEqual(so_path.stat().st_mode & 0o777, 0o644)
                with so_path.open("rb") as handle:
                    elf = ELFFile(handle)
                    self.assertEqual(elf.header["e_machine"], "EM_AARCH64")
                    self.assertEqual(elf.header["e_type"], "ET_DYN")
                    self.assertGreater(elf.get_section_by_name(".init_array")["sh_size"], 0)
                    for seg in elf.iter_segments():
                        if seg["p_type"] == "PT_LOAD":
                            self.assertNotEqual(seg["p_flags"] & 0x3, 0x3)
                    dyn = elf.get_section_by_name(".dynamic")
                    needed = [t.needed for t in dyn.iter_tags() if t.entry.d_tag == "DT_NEEDED"]
                    self.assertEqual(needed, [])

            # Verify full build remains refused.
            with self.assertRaises(BuildError):
                plugin.build(profile, opts)

            # Verify checksums.sha256 against files on disk.
            for line in result.files["checksums.sha256"].read_text(encoding="utf-8").splitlines():
                want, rel = line.split("  ", 1)
                got = hashlib.sha256((out_dir / rel).read_bytes()).hexdigest()
                self.assertEqual(got, want, rel)

            # Ensure no build debris left in out_dir.
            shutil.rmtree(out_dir, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
