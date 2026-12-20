"""Unit tests for the G3 plugin (metadata, profile pins, fail-closed build, pure helpers)."""

from __future__ import annotations

import copy
import gzip
import importlib
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest
import zlib

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from odji_sd_builder.core.plugin_api import (
    BuildError,
    BuildOptions,
    StockValidationError,
)
from odji_sd_builder.core.registry import load_plugin
from odji_sd_builder.profile import Profile, load_profile
from odji_sd_builder.plugins import describe_plugins
from odji_sd_builder.plugins import g3
from odji_sd_builder.plugins.g3 import constants, fdt, initramfs, kernel_build, splash
from odji_sd_builder.plugins.g3 import cold_state
from odji_sd_builder.plugins.g3.constants import BuildProfile, profile_from_core
from odji_sd_builder.plugins.g3.stock import validate_stock_inputs

PROFILES = REPO / "profiles"
g3_plugin = importlib.import_module("odji_sd_builder.plugins.g3.plugin")


def _make_fdt(root_props: dict[str, bytes], chosen_props: dict[str, bytes]) -> bytes:
    """Build a minimal valid FDT blob for pure parser tests."""
    strings = bytearray()
    offsets: dict[str, int] = {}

    def intern(name: str) -> int:
        if name not in offsets:
            offsets[name] = len(strings)
            strings.extend(name.encode("ascii") + b"\0")
        return offsets[name]

    body = bytearray()

    def begin(name: str) -> None:
        raw = name.encode("ascii") + b"\0"
        body.extend(struct.pack(">I", 1))
        body.extend(raw)
        body.extend(bytes(-len(raw) % 4))

    def props(values: dict[str, bytes]) -> None:
        for key, value in values.items():
            body.extend(struct.pack(">III", 3, len(value), intern(key)))
            body.extend(value)
            body.extend(bytes(-len(value) % 4))

    begin("")
    props(root_props)
    begin("chosen")
    props(chosen_props)
    body.extend(struct.pack(">I", 2))
    body.extend(struct.pack(">I", 2))
    body.extend(struct.pack(">I", 9))

    rsvmap = bytes(16)
    off_struct = 40 + len(rsvmap)
    off_strings = off_struct + len(body)
    total = off_strings + len(strings)
    header = struct.pack(
        ">10I", 0xD00DFEED, total, off_struct, off_strings, 40, 17, 16, 0,
        len(strings), len(body),
    )
    return header + rsvmap + bytes(body) + bytes(strings)


def _tiny_png() -> bytes:
    width, height = 2, 1
    raw = b"\x00" + bytes([10, 20])
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)

    def chunk(kind: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(kind + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", crc)

    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


class G3PluginTests(unittest.TestCase):
    def test_imports_and_metadata(self) -> None:
        self.assertEqual(g3.PLUGIN["name"], "g3")
        self.assertEqual(g3.PLUGIN["api_version"], 1)
        self.assertEqual(g3.PLUGIN["status"], "ready")
        self.assertEqual(g3.PLUGIN["devices"], ["e3t_zv902"])
        self.assertEqual(g3.PLUGIN["reference"], "https://github.com/earlynerd/second-sight")
        self.assertEqual(g3.PLUGIN["profiles"], ["g3-35808", "g3-38460"])
        described = {p["name"]: p for p in describe_plugins()}
        self.assertIn("g3", described)
        self.assertEqual(described["g3"], g3.PLUGIN)
        self.assertEqual(g3.plugin.name, "g3")
        self.assertTrue(callable(g3.validate_stock))
        self.assertTrue(callable(g3.plan))
        self.assertTrue(callable(g3.build))
        self.assertIsInstance(g3.get_plugin(), g3.G3Plugin)
        self.assertIs(g3.Plugin, g3.G3Plugin)
        self.assertIs(g3.PLUGIN_INSTANCE, g3.plugin)
        registry_plugin = load_plugin("g3")
        self.assertIsInstance(registry_plugin, g3.G3Plugin)
        self.assertEqual(registry_plugin.name, "g3")

    def test_profile_pin_selection_matches_profiles_json(self) -> None:
        loaded = constants.load_build_profiles()
        self.assertEqual(set(loaded), {"35808", "38460"})
        for build in ("35808", "38460"):
            raw = json.loads((PROFILES / f"g3-{build}.json").read_text(encoding="utf-8"))
            pins = raw["stock_hashes"]
            bp = loaded[build]
            self.assertEqual(bp.profile_id, raw["id"])
            self.assertEqual(bp.build_incremental, raw["build_incremental"])
            self.assertEqual(bp.firmware_version, raw["firmware_version"])
            self.assertEqual(bp.kernel_release, raw["kernel_release"])
            for key in (
                "kallsyms_relative_base_at", "kallsyms_symbol_count", "system_map_sha256",
                "init_text_sha256", "stock_fdt_normalized_sha256", "stock_vendor_build_prop_sha256",
                "stock_init_rc_sha256", "product_config_sha256", "dji_json_sha256",
                "spi_slave_mic_ko_sha256",
            ):
                self.assertEqual(getattr(bp, key), pins[key], key)
            self.assertEqual(list(bp.extra_root_services), list(pins["extra_root_services"]))
            self.assertEqual(list(bp.extra_product_properties), list(pins["extra_product_properties"]))
            self.assertEqual(bp.symbol_aliases, pins["symbol_aliases"])
            self.assertEqual(bp.subtree_name, f".g3-android-{build}")
            self.assertEqual(bp.subtree_path, f"/.g3-android-{build}")
            core = load_profile(PROFILES / f"g3-{build}.json")
            self.assertEqual(profile_from_core(core), bp)
            self.assertEqual(constants.profile_for_build(build), bp)
            self.assertEqual(constants.profile_for_release(raw["kernel_release"]), bp)
            self.assertEqual(
                constants.supported_builds_desc(),
                "35808 (01.00.1500), 38460 (01.00.1600)",
            )

    def test_profile_pins_are_read_from_profile_directory(self) -> None:
        raw = json.loads((PROFILES / "g3-35808.json").read_text(encoding="utf-8"))
        raw["id"] = "g3-35808"
        raw["stock_hashes"]["dji_json_sha256"] = "0" * 64
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            (tmp_path / "g3-35808.json").write_text(json.dumps(raw), encoding="utf-8")
            bp = constants.load_build_profiles(tmp_path)["35808"]
            self.assertEqual(bp.dji_json_sha256, "0" * 64)

    def test_non_ready_g3_profiles_do_not_poison_ready_selection(self) -> None:
        raw = json.loads((PROFILES / "g3-35808.json").read_text(encoding="utf-8"))
        raw["status"] = "partial"
        other = json.loads((PROFILES / "g3-38460.json").read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            (tmp_path / "g3-35808.json").write_text(json.dumps(raw), encoding="utf-8")
            (tmp_path / "g3-38460.json").write_text(json.dumps(other), encoding="utf-8")
            loaded = constants.load_build_profiles(tmp_path)
            self.assertEqual(set(loaded), {"38460"})
            with self.assertRaises(RuntimeError):
                constants.profile_for_build("35808", tmp_path)

    def test_detect_kernel_profile_and_fail_closed(self) -> None:
        p35808 = constants.profile_for_build("35808")
        p38460 = constants.profile_for_build("38460")
        self.assertEqual(
            constants.detect_kernel_profile(
                b"xx Linux version 5.4.123-rt59-g9f5c230d0af7-ab35808 yy"
            ),
            p35808,
        )
        self.assertEqual(
            constants.detect_kernel_profile(
                b"xx Linux version 5.4.123-rt59-g4d0cc6697013-ab38460 yy"
            ),
            p38460,
        )
        with self.assertRaises(ValueError):
            constants.detect_kernel_profile(b"no banner here")
        with self.assertRaises(ValueError):
            constants.detect_kernel_profile(
                b"Linux version 5.4.123-rt59-g9f5c230d0af7-ab35808 "
                b"Linux version 5.4.123-rt59-g4d0cc6697013-ab38460 "
            )

    def test_unknown_and_malformed_profiles_fail_closed(self) -> None:
        with self.assertRaises(RuntimeError):
            constants.profile_for_build("32055")
        with self.assertRaises(ValueError):
            constants.profile_for_release("5.4.123-not-a-g3-release")

        base = load_profile(PROFILES / "g3-35808.json")
        partial_data = copy.deepcopy(base.data)
        partial_data["status"] = "partial"
        with self.assertRaises(ValueError):
            profile_from_core(Profile(path=base.path, data=partial_data))

        wrong_plugin_data = copy.deepcopy(base.data)
        wrong_plugin_data["plugin"] = "n3"
        with self.assertRaises(ValueError):
            profile_from_core(Profile(path=base.path, data=wrong_plugin_data))

        unknown_build_data = copy.deepcopy(base.data)
        unknown_build_data["build_incremental"] = "32055"
        unknown_build_data["stock_hashes"]["build_incremental"] = "32055"
        with self.assertRaises(ValueError) as ctx:
            profile_from_core(Profile(path=base.path, data=unknown_build_data))
        self.assertIn("Unsupported G3 build", str(ctx.exception))

        missing_pin_data = copy.deepcopy(base.data)
        del missing_pin_data["stock_hashes"]["system_map_sha256"]
        with self.assertRaises(ValueError):
            profile_from_core(Profile(path=base.path, data=missing_pin_data))

        bad_sha_data = copy.deepcopy(base.data)
        bad_sha_data["stock_hashes"]["system_map_sha256"] = "z" * 64
        with self.assertRaises(ValueError):
            profile_from_core(Profile(path=base.path, data=bad_sha_data))

    def test_validate_stock_and_build_fail_closed_without_artifacts(self) -> None:
        core = load_profile(PROFILES / "g3-35808.json")
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            empty_stock = tmp_path / "stock"
            empty_stock.mkdir()
            with self.assertRaises(StockValidationError) as ctx:
                g3.validate_stock(core, empty_stock)
            self.assertIn("kernel_dump_full.img", str(ctx.exception))

            out_dir = tmp_path / "out"
            opts = BuildOptions(
                stock_dir=empty_stock,
                work_dir=tmp_path / "work",
                out_dir=out_dir,
                options={"root_uuid": "00000000-0000-0000-0000-000000000000"},
            )
            with self.assertRaises(StockValidationError):
                g3.build(core, opts)
            self.assertFalse(out_dir.exists())

            with self.assertRaises(StockValidationError):
                g3.plan(core, opts)
            self.assertFalse(out_dir.exists())

            # Unsupported build must fail before inspecting artifacts.
            bad_data = copy.deepcopy(core.data)
            bad_data["build_incremental"] = "32055"
            bad_data["stock_hashes"]["build_incremental"] = "32055"
            bad_profile = Profile(path=core.path, data=bad_data)
            with self.assertRaises(StockValidationError) as ctx2:
                g3.build(
                    bad_profile,
                    BuildOptions(
                        stock_dir=tmp_path / "does-not-exist",
                        work_dir=tmp_path / "work2",
                        out_dir=tmp_path / "out2",
                        options={},
                    ),
                )
            self.assertIn("Unsupported G3 build", str(ctx2.exception))
            self.assertFalse((tmp_path / "out2").exists())

            with self.assertRaises(StockValidationError):
                g3.plan(bad_profile, opts)

            # A profile whose top-level and stock_hashes kernel_release disagree fails closed.
            wrong_data = copy.deepcopy(core.data)
            wrong_data["kernel_release"] = "5.4.123-bogus"
            with self.assertRaises(ValueError):
                validate_stock_inputs(profile_from_core(Profile(path=core.path, data=wrong_data)), empty_stock)
            self.assertTrue(issubclass(BuildError, RuntimeError))

    def test_fdt_parser_and_extract_forwarded_bootargs(self) -> None:
        bootargs = (
            b"rdinit=/init mp_state=1 chip_sn=ABC123 androidboot.init_rc=/init.rc "
            b"wifi_key=secret board_sn=bad;token production_sn=SN99 production_sn=DUP\0"
        )
        blob = _make_fdt({"compatible": b"dji,test\0"}, {"bootargs": bootargs})
        nodes = fdt.parse_fdt(blob)
        self.assertEqual(nodes["/"]["props"]["compatible"], b"dji,test\0")
        self.assertEqual(nodes["/chosen"]["props"]["bootargs"], bootargs)
        self.assertEqual(
            fdt.extract_forwarded_bootargs(blob),
            ["mp_state=1", "chip_sn=ABC123", "wifi_key=secret", "production_sn=SN99"],
        )
        other = _make_fdt({"compatible": b"dji,test\0"}, {"bootargs": b"rdinit=/init\0"})
        self.assertEqual(fdt.normalized_fdt_sha256(blob), fdt.normalized_fdt_sha256(other))
        changed = _make_fdt({"compatible": b"dji,other\0"}, {"bootargs": b"rdinit=/init\0"})
        self.assertNotEqual(fdt.normalized_fdt_sha256(blob), fdt.normalized_fdt_sha256(changed))
        with self.assertRaises(ValueError):
            fdt.parse_fdt(b"not an fdt")
        with self.assertRaises(ValueError):
            fdt.build_sd_dtb(blob, "rdinit=/init")

    def test_cold_state_rules_are_symbolic_and_loaded(self) -> None:
        rules = cold_state.load_rules()
        self.assertEqual(len(rules), 1254)
        allowed_ops = {"zero", "self_list", "sym_ptr", "rodata_str", "fill", "u8", "u32", "u64"}
        for rule in rules:
            self.assertIn(rule["op"], allowed_ops)
            self.assertIsInstance(rule["symbol"], str)
            self.assertIsInstance(rule["field_offset"], int)
            self.assertNotIn("bytes", rule)
            self.assertNotIn("raw", rule)
        doc = json.loads((Path(cold_state.__file__).with_name("cold_state_rules.json")).read_text(encoding="utf-8"))
        self.assertEqual(doc["_license"], "MIT")
        profiles = constants.load_build_profiles()
        self.assertEqual(
            set(doc["supported_releases"]),
            {p.kernel_release for p in profiles.values()},
        )

    def test_splash_default_is_generated_without_bundled_png(self) -> None:
        self.assertFalse(splash.DEFAULT_SPLASH_PNG.exists())
        blob, label = splash.load_splash_logo("default", Path("/nonexistent"))
        self.assertEqual(label, "generated-default")
        self.assertEqual(len(blob), splash.SPLASH_BYTES)
        self.assertEqual(blob[:4], b"\x00\x00\x00\xff")
        self.assertEqual(blob, b"\x00\x00\x00\xff" * (splash.SPLASH_WIDTH * splash.SPLASH_HEIGHT))

        blob, label = splash.load_splash_logo(None, Path("/nonexistent"))
        self.assertEqual(label, "generated-default")

        with tempfile.TemporaryDirectory() as tmp:
            custom = Path(tmp) / "tiny.png"
            custom.write_bytes(_tiny_png())
            w, h, ch, px = splash._decode_png_stdlib(custom.read_bytes())
            self.assertEqual((w, h, ch), (2, 1, 1))
            self.assertEqual(px, bytes([10, 20]))
            stock = Path(tmp) / "logo"
            stock.write_bytes(b"bad")
            with self.assertRaises(ValueError):
                splash.load_splash_logo("stock", Path(tmp))

    def test_initramfs_cpio_helpers_roundtrip(self) -> None:
        entry = initramfs._newc_entry(1, "dir/file", 0o100644, b"hello")
        trailer = initramfs._newc_entry(2, "TRAILER!!!", 0)
        entries = initramfs._read_cpio_newc(gzip.compress(entry + trailer, mtime=0))
        self.assertEqual(entries["dir/file"][1], b"hello")
        self.assertEqual(entries["dir/file"][0], 0o100644)
        self.assertEqual(initramfs._replace_once(b"a-b", b"a", b"x"), b"x-b")
        with self.assertRaises(ValueError):
            initramfs._replace_once(b"aa", b"a", b"x")
        sections = initramfs._read_sections(b"service a /bin/a\n    user root\non boot\n    start a\n")
        self.assertEqual(sections["service a /bin/a"], ["user root"])
        selected = initramfs._service_sections(
            b"service a /bin/a\n    user root\non property:x=1\n    start a\n",
            {"a"},
        )
        self.assertIn("service a /bin/a", selected)

    def test_kernel_branch_encoder_and_zig_lookup(self) -> None:
        self.assertEqual(kernel_build.arm64_branch(0, 4), struct.pack("<I", 0x14000001))
        self.assertEqual(kernel_build.arm64_branch(0, 4, link=True), struct.pack("<I", 0x94000001))
        with self.assertRaises(ValueError):
            kernel_build.arm64_branch(0, 3)
        with self.assertRaises(ValueError):
            kernel_build.arm64_branch(0, (1 << 30) * 4)
        from odji_sd_builder.plugins.g3.zig_tools import find_zig

        with self.assertRaises(FileNotFoundError):
            find_zig("/definitely/not/zig")

    def test_plugin_hex_id_validation(self) -> None:
        self.assertEqual(g3_plugin._hex_id("A" * 32, "attempt"), "a" * 32)
        with self.assertRaises(ValueError):
            g3_plugin._hex_id("short", "attempt")
        with self.assertRaises(ValueError):
            g3_plugin._hex_id("g" * 32, "attempt")


if __name__ == "__main__":
    unittest.main()
