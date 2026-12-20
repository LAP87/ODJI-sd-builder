"""Device-free unit tests for the N3 plugin metadata, pins and clean-room rules."""
from __future__ import annotations

import json
import unittest
from pathlib import Path

from odji_sd_builder.core.plugin_api import StockValidationError
from odji_sd_builder.plugins import n3 as n3_plugin
from odji_sd_builder.plugins.n3 import configs
from odji_sd_builder.plugins.n3.constants import (
    LAYOUT_N3,
    N3_SYMBOL_ALIASES,
    build_n3_profile,
)
from odji_sd_builder.plugins.n3.plugin import N3Plugin
from odji_sd_builder.profile import load_profile

REPO = Path(__file__).resolve().parents[1]
N3_DIR = REPO / "odji_sd_builder" / "plugins" / "n3"
PROFILE = REPO / "profiles" / "n3-29024.json"


class N3ProfileTests(unittest.TestCase):
    def test_profile_pins_build_n3_build_profile(self) -> None:
        profile = load_profile(PROFILE)
        bp = build_n3_profile(profile)
        self.assertEqual(bp.build_incremental, "29024")
        self.assertEqual(bp.firmware_version, "01.00.0900")
        self.assertEqual(bp.kernel_release, "5.4.123-rt59-g9f5c230d0af7-ab29024")
        self.assertEqual(bp.layout, LAYOUT_N3)
        self.assertEqual(bp.subtree_name, ".n3-android-29024")
        self.assertEqual(bp.system_map_sha256, profile.stock_hashes["system_map_sha256"])
        self.assertEqual(bp.init_text_sha256, profile.stock_hashes["init_text_sha256"])
        self.assertEqual(bp.symbol_aliases["first.42898"], "first.42905")
        self.assertEqual(N3_SYMBOL_ALIASES["gls_panel_driver"], "boe_rs035_driver")
        self.assertEqual(len(profile.data["boot_modules"]), 26)
        modules = profile.data["boot_modules"]
        # vc_encoder needs codec_pm's symbols; otherwise /dev/hx280 is missing and
        # the stock DVR discards every clip because its thumbnail cannot be encoded.
        self.assertLess(modules.index("codec_pm"), modules.index("vc_encoder"))

    def test_profile_layout_mismatch_fails_closed(self) -> None:
        import tempfile

        data = json.loads(PROFILE.read_text(encoding="utf-8"))
        data["stock_hashes"]["init_offset"] += 4
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad-n3.json"
            path.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaises(ValueError):
                build_n3_profile(load_profile(path))

    def test_profile_missing_pin_fails_closed(self) -> None:
        import tempfile

        data = json.loads(PROFILE.read_text(encoding="utf-8"))
        del data["stock_hashes"]["stock_logo_sha256"]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad-n3.json"
            path.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaises(ValueError):
                build_n3_profile(load_profile(path))

    def test_validate_stock_missing_dir_is_stock_error(self) -> None:
        plugin = N3Plugin()
        profile = load_profile(PROFILE)
        with self.assertRaises(StockValidationError):
            plugin.validate_stock(profile, Path("/nonexistent/n3-stock"))

    def test_plugin_metadata(self) -> None:
        self.assertEqual(n3_plugin.PLUGIN["name"], "n3")
        self.assertEqual(n3_plugin.PLUGIN["status"], "ready")
        self.assertEqual(n3_plugin.PLUGIN["devices"], ["e3t_zv300"])
        self.assertEqual(n3_plugin.get_plugin().name, "n3")


class N3CleanRoomTests(unittest.TestCase):
    def test_no_binary_blobs_or_host_paths_inside_n3_plugin(self) -> None:
        forbidden_ext = {".img", ".bin", ".dtb", ".so", ".ko", ".fw", ".cpio", ".gz", ".exe"}
        for path in N3_DIR.rglob("*"):
            if "__pycache__" in path.parts or not path.is_file():
                continue
            self.assertNotIn(path.suffix.lower(), forbidden_ext, f"Unexpected binary: {path}")
            if path.suffix.lower() in {".py", ".md", ".sh", ".c", ".S", ".rc", ".fstab"}:
                text = path.read_text(encoding="utf-8", errors="replace")
                self.assertNotIn("/tmp/opencode", text, f"Hardcoded prototype path in {path}")
                self.assertNotIn("/home/", text, f"Hardcoded host path in {path}")

    def test_attribution_and_required_templates_rules_present(self) -> None:
        notice = (N3_DIR / "NOTICE.md").read_text(encoding="utf-8")
        self.assertIn("earlynerd/second-sight", notice)
        self.assertIn("MIT", notice)
        for name in (
            "entry_gic_mask.S", "first_fault.S", "ramoops_panic_alloc.S",
            "sd_camera_guard.S", "sd_mctf_clocks.S", "sd_optee_drain.S",
            "sd_root_shutdown.S", "sd_visub_hold.S",
        ):
            self.assertTrue((N3_DIR / "asm" / name).is_file(), name)
        for name in (
            "n3dm.c", "sd_android_mount.c", "sd_android_bootstrap.sh",
            "sd_android_early_mount.rc", "sd_android.fstab",
            "sd_android_vendor.sh", "sd_android_vold.sh", "partition_device.sh",
        ):
            self.assertTrue((N3_DIR / "templates" / name).is_file(), name)
        doc = json.loads((N3_DIR / "cold_state_rules.json").read_text(encoding="utf-8"))
        self.assertEqual(doc["rule_count"], len(doc["rules"]))
        self.assertIn("5.4.123-rt59-g9f5c230d0af7-ab29024", doc["supported_releases"])
        overrides = json.loads((N3_DIR / "cold_state_overrides.json").read_text(encoding="utf-8"))
        rel = overrides["5.4.123-rt59-g9f5c230d0af7-ab29024"]
        self.assertIn("init_task", rel["skip_rule_symbols"])
        self.assertTrue(rel["extra_rules"])

    def test_config_section_helpers_fail_closed(self) -> None:
        sections = configs.read_sections(b"on init\n    write /x 1\nservice foo /bin/foo\n    oneshot\n")
        self.assertEqual(sections["service foo /bin/foo"], ["oneshot"])
        with self.assertRaises(ValueError):
            configs.read_sections(b"on init\n    a\non init\n    b\n")
        with self.assertRaises(ValueError):
            configs.stock_actions({"on init": []}, "on init", "missing_action")


if __name__ == "__main__":
    unittest.main()
