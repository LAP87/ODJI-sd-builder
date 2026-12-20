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
from odji_sd_builder.plugins.n3.payload import (
    build_n3_bootargs,
    resolve_selinux_mode,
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


class N3SelinuxModeTests(unittest.TestCase):
    def test_default_is_permissive_and_enforcing_is_opt_in(self) -> None:
        self.assertEqual(resolve_selinux_mode({}), "permissive")
        self.assertEqual(resolve_selinux_mode({}, {"selinux": "permissive"}), "permissive")
        self.assertEqual(resolve_selinux_mode({}, {"selinux": "enforcing"}), "enforcing")
        self.assertEqual(
            resolve_selinux_mode({"selinux": "enforcing"}, {"selinux": "permissive"}),
            "enforcing",
        )
        self.assertEqual(
            resolve_selinux_mode({"selinux": " PERMISSIVE "}, {"selinux": "enforcing"}),
            "permissive",
        )
        for bad in ("disabled", "", "1", 0, True):
            with self.assertRaises(ValueError, msg=repr(bad)):
                resolve_selinux_mode({"selinux": bad})

    def test_bootargs_tokens_for_both_modes(self) -> None:
        forwarded = ["mp_state=production", "wifi_key=x"]
        permissive = build_n3_bootargs("a" * 32, forwarded, "permissive")
        self.assertIn("androidboot.selinux=permissive", permissive)
        self.assertNotIn("enforcing=1", permissive)
        self.assertNotIn("androidboot.selinux=enforcing", permissive)
        self.assertTrue(permissive.endswith("androidboot.hardware=e3t mp_state=production wifi_key=x"))
        enforcing = build_n3_bootargs("a" * 32, forwarded, "enforcing")
        self.assertIn("enforcing=1 security=selinux audit=1 androidboot.selinux=enforcing", enforcing)
        self.assertNotIn("androidboot.selinux=permissive", enforcing)
        with self.assertRaises(ValueError):
            build_n3_bootargs("a" * 32, forwarded, "disabled")


class N3UsbAndHandoffUnitTests(unittest.TestCase):
    def test_usb_detach_and_function_actions_are_ordered_and_idempotent(self) -> None:
        detach = configs._usb_detach_actions()
        self.assertEqual(
            detach[0], 'write /sys/kernel/config/usb_gadget/g1/UDC ""'
        )
        self.assertEqual(
            detach[1:],
            [
                f"rm /sys/kernel/config/usb_gadget/g1/configs/c.1/f{index}"
                for index in range(1, 9)
            ],
        )
        actions = configs._usb_function_actions(
            "rndis,mass_storage,bulk,acm,adb",
            ((1, "rndis.0"), (2, "mass_storage.0"), (8, "ffs.adb")),
            maxpacket=True,
        )
        self.assertEqual(
            actions[0],
            'write /sys/kernel/config/usb_gadget/g1/configs/c.1/strings/0x409/configuration '
            '"rndis,mass_storage,bulk,acm,adb"',
        )
        self.assertEqual(
            actions[1],
            'write /sys/kernel/config/usb_gadget/g1/functions/ffs.bulk4/maxpacket "65536"',
        )
        self.assertTrue(all(line.startswith("symlink ") for line in actions[2:5]))
        self.assertEqual(actions[-2], 'write /sys/kernel/config/usb_gadget/g1/UDC "f9100000.usb"')
        self.assertEqual(actions[-1], "setprop sys.usb.state ${sys.usb.config}")
        prepare = configs._usb_prepare_actions(include_adb=True)
        self.assertIn("start adbd", prepare)
        self.assertIn("wait /dev/usb-ffs/adb/ep2 5", prepare)
        self.assertIn("start usb_bulk_raw_01", prepare)
        self.assertIn("wait /dev/usb-ffs/bulk1/ep2 5", prepare)
        self.assertIn("wait /sys/class/udc/f9100000.usb 5", prepare)
        self.assertLess(
            prepare.index("wait /dev/usb-ffs/bulk1/ep2 5"),
            prepare.index("wait /sys/class/udc/f9100000.usb 5"),
        )
        self.assertNotIn("start adbd", configs._usb_prepare_actions(include_adb=False))

    def test_custom_os_hook_resolution_defaults_and_fail_closed(self) -> None:
        self.assertIsNone(configs.resolve_custom_os_hook(None))
        self.assertIsNone(configs.resolve_custom_os_hook(False))
        self.assertIsNone(configs.resolve_custom_os_hook("0"))
        defaults = configs.resolve_custom_os_hook(True)
        self.assertEqual(defaults["service"], "n3_custom_os")
        self.assertEqual(defaults["carrier"], "/system/bin/dji_glasses")
        self.assertEqual(defaults["preload"], "/vendor/n3_custom_os.so")
        self.assertEqual(defaults["script"], "/data/n3/custom_os_handoff.sh")
        self.assertEqual(defaults["trigger"], "sd_os_handoff")
        profile_shape = configs.resolve_custom_os_hook(
            {"schema_version": 1, "boot": {"handoff_trigger": "sd_os_handoff"}}
        )
        self.assertEqual(profile_shape["service"], "n3_custom_os")
        custom = configs.resolve_custom_os_hook(
            {
                "schema_version": 1,
                "boot": {
                    "handoff_trigger": "custom_os_handoff",
                    "service": "custom_os_boot",
                    "script": "/data/custom_os/handoff.sh",
                    "carrier": "/system/bin/dji_glasses",
                    "preload": "/vendor/custom_os_preload.so",
                    "gates": {"bootmode_normal": "0"},
                },
            }
        )
        self.assertEqual(custom["trigger"], "custom_os_handoff")
        self.assertEqual(custom["service"], "custom_os_boot")
        self.assertEqual(custom["preload"], "/vendor/custom_os_preload.so")
        self.assertEqual(custom["script"], "/data/custom_os/handoff.sh")
        for bad in (
            {"carrier": "/system/bin/sh"},
            {"preload": "/system/evil.so"},
            {"preload": "/vendor/evil.txt"},
            {"trigger": "1bad"},
            {"script": "/system/handoff.sh"},
            {"script": "/data/n3/../escape.sh"},
            {"script": "/data/n3/tinkerglass.sh"},
            {"service": "raven_boot"},
            {"service": "Bad Name"},
            "maybe",
            42,
        ):
            with self.assertRaises(ValueError, msg=repr(bad)):
                configs.resolve_custom_os_hook(bad)
        with self.assertRaises(ValueError):
            configs.generate_sdsvc({}, {}, custom_os={"carrier": "/system/bin/sh"})

    def test_custom_os_build_option_resolution(self) -> None:
        self.assertIsNone(configs.resolve_custom_os_options({}))
        self.assertIsNone(configs.resolve_custom_os_options({"custom_os_hook": "0"}))
        self.assertEqual(
            configs.resolve_custom_os_options({"custom_os_hook": "1"})["service"],
            "n3_custom_os",
        )
        self.assertEqual(
            configs.resolve_custom_os_options({"custom_os": "/local/overlay"})["script"],
            "/data/n3/custom_os_handoff.sh",
        )
        self.assertEqual(
            configs.resolve_custom_os_options({"overlay": True})["service"],
            "n3_custom_os",
        )
        self.assertIsNone(configs.resolve_custom_os_options({"custom_os": "none"}))
        self.assertEqual(
            configs.resolve_custom_os_options(
                {}, {"custom_os": {"schema_version": 1, "boot": {}}}
            )["service"],
            "n3_custom_os",
        )
        self.assertIsNone(
            configs.resolve_custom_os_options(
                {"custom_os_hook": "0"}, {"custom_os": {"boot": {}}}
            )
        )
        for bad in ({"custom_os_hook": "maybe"}, {"custom_os": 42}):
            with self.assertRaises(ValueError, msg=repr(bad)):
                configs.resolve_custom_os_options(bad)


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
            "n3dm.c", "n3_custom_os.c", "sd_android_mount.c",
            "sd_android_bootstrap.sh", "sd_android_early_mount.rc",
            "sd_android.fstab", "sd_android_vendor.sh", "sd_android_vold.sh",
            "partition_device.sh",
        ):
            self.assertTrue((N3_DIR / "templates" / name).is_file(), name)
        carrier = (N3_DIR / "templates" / "n3_custom_os.c").read_text(encoding="utf-8")
        self.assertIn("SPDX-License-Identifier: MIT", carrier)
        self.assertIn("N3_CUSTOM_OS", carrier)
        self.assertIn("LD_PRELOAD=", carrier)
        for name in ("tinkerglass", "raven"):
            self.assertNotIn(name, carrier.lower())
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
