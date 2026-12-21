"""Device-free unit tests for the N3 plugin metadata, pins and clean-room rules."""
from __future__ import annotations

import copy
import hashlib
import io
import json
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from odji_sd_builder.cli import main as cli_main
from odji_sd_builder.core.overlay import (
    OverlayError,
    bake_overlay_into_ext4_copy,
    parse_overlay_manifest,
    policy_from_profile,
    stage_overlay,
    validate_custom_os_profile,
    validate_overlay,
)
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
    filter_forwarded_bootargs,
    resolve_autoboot_option,
    resolve_selinux_mode,
)
from odji_sd_builder.plugins.n3.plugin import N3Plugin, _validate_requested_overlay
from odji_sd_builder.profile import ProfileError, load_profile, validate_profile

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

    def test_bootargs_tokens_are_clean_for_both_modes(self) -> None:
        forwarded = ["mp_state=production", "wifi_key=x"]
        permissive = build_n3_bootargs("a" * 32, forwarded, "permissive")
        self.assertIn("androidboot.selinux=permissive", permissive)
        self.assertIn("security=selinux audit=1", permissive)
        self.assertNotIn("enforcing=1", permissive)
        self.assertNotIn("androidboot.selinux=enforcing", permissive)
        self.assertNotIn("initcall_debug", permissive)
        self.assertNotIn("lsm=", permissive)
        self.assertNotIn("wifi_key", permissive)
        self.assertTrue(permissive.endswith("androidboot.hardware=e3t mp_state=production"))
        enforcing = build_n3_bootargs("a" * 32, forwarded, "enforcing")
        self.assertIn("enforcing=1 security=selinux audit=1 androidboot.selinux=enforcing", enforcing)
        self.assertNotIn("androidboot.selinux=permissive", enforcing)
        with self.assertRaises(ValueError):
            build_n3_bootargs("a" * 32, forwarded, "disabled")

    def test_forwarded_bootargs_drop_device_identifiers(self) -> None:
        forwarded = [
            "mp_state=production",
            "coherent_pool=0x100000",
            "chip_sn=CHIP123",
            "board_sn=BOARD123",
            "production_sn=SN123",
            "androidboot.hw_version=02.02.01.00",
            "androidboot.mode=normal",
            "fc_sn_addr=F2801000",
            "androidboot.active=00010000",
            "wifi_key=SECRET123",
        ]
        clean_forwarded = filter_forwarded_bootargs(forwarded)
        self.assertEqual(
            clean_forwarded,
            [
                "mp_state=production",
                "coherent_pool=0x100000",
                "androidboot.hw_version=02.02.01.00",
                "androidboot.mode=normal",
                "fc_sn_addr=F2801000",
                "androidboot.active=00010000",
            ],
        )
        clean = build_n3_bootargs("a" * 32, clean_forwarded, "permissive")
        self.assertIn(
            "maxcpus=4 loglevel=8 n3_attempt=" + "a" * 32 + " initcall_blacklist=",
            clean,
        )
        self.assertNotIn("initcall_debug", clean)
        self.assertNotIn("lsm=", clean)
        for secret in ("chip_sn=", "board_sn=", "production_sn=", "wifi_key="):
            self.assertNotIn(secret, clean)

    def test_autoboot_option_fails_closed(self) -> None:
        self.assertFalse(resolve_autoboot_option({}))
        self.assertTrue(resolve_autoboot_option({"autoboot": "1"}))
        self.assertTrue(resolve_autoboot_option({"autoboot": True}))
        self.assertFalse(resolve_autoboot_option({"autoboot": "0"}))
        for bad in ({"autoboot": "maybe"}, {"autoboot": 2}):
            with self.assertRaises(ValueError, msg=repr(bad)):
                resolve_autoboot_option(bad)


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
        profile = load_profile(PROFILE)
        self.assertIsNone(configs.resolve_custom_os_options({}))
        self.assertIsNone(configs.resolve_custom_os_options({}, profile.data))
        self.assertEqual(
            configs.resolve_custom_os_options(
                {}, profile.data, auto_enable_from_profile=True
            )["service"],
            "n3_custom_os",
        )
        self.assertIsNone(configs.resolve_custom_os_options({"custom_os_hook": "0"}, profile.data))
        self.assertEqual(
            configs.resolve_custom_os_options({"custom_os_hook": "1"}, profile.data)["service"],
            "n3_custom_os",
        )
        self.assertEqual(
            configs.resolve_custom_os_options({"custom_os": "/local/overlay"}, profile.data)["script"],
            "/data/n3/custom_os_handoff.sh",
        )
        self.assertEqual(
            configs.resolve_custom_os_options({"overlay": True}, profile.data)["service"],
            "n3_custom_os",
        )
        self.assertIsNone(configs.resolve_custom_os_options({"custom_os": "none"}, profile.data))
        self.assertEqual(
            configs.resolve_custom_os_options(
                {"custom_os_hook": "1"},
                {"custom_os": {"schema_version": 1, "boot": {"service": "custom_os_boot"}}},
            )["service"],
            "custom_os_boot",
        )
        self.assertEqual(
            configs.resolve_custom_os_options(
                {"custom_os": {"service": "direct_hook", "preload": "/vendor/direct.so"}},
                profile.data,
            )["service"],
            "direct_hook",
        )
        self.assertIsNone(
            configs.resolve_custom_os_options(
                {"custom_os_hook": "0"}, {"custom_os": {"boot": {}}}
            )
        )
        for bad in (
            {"custom_os_hook": "maybe"},
            {"custom_os_hook": 42},
            {"custom_os": 42},
            {"custom_os": "/a", "overlay": "/b"},
            {"custom_os": "0", "overlay": "/a"},
            {"custom_os": "0", "overlay": True},
        ):
            with self.assertRaises(ValueError, msg=repr(bad)):
                configs.resolve_custom_os_options(bad, profile.data)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _run_cli(*args: str) -> tuple[int, str, str]:
    out = io.StringIO()
    err = io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = cli_main(list(args))
    return rc, out.getvalue(), err.getvalue()


def _write_overlay(
    root: Path,
    files: list[dict] | None = None,
    dirs: list[dict] | None = None,
    *,
    kind: str = "script",
) -> tuple[Path, dict]:
    root.mkdir(parents=True, exist_ok=True)
    entries = []
    for spec in files or []:
        content = spec.get("content", b"payload")
        if isinstance(content, str):
            content = content.encode()
        target = spec["target"]
        src = spec.get("src", target.lstrip("/"))
        src_path = root / src
        src_path.parent.mkdir(parents=True, exist_ok=True)
        src_path.write_bytes(content)
        entries.append({
            "src": src,
            "target": target,
            "mode": spec.get("mode", "0644"),
            "uid": spec.get("uid", 0),
            "gid": spec.get("gid", 0),
            "label": spec.get(
                "label",
                "u:object_r:vendor_file:s0" if target.startswith("/vendor/")
                else "u:object_r:system_data_file:s0",
            ),
            "size": len(content),
            "sha256": _sha256_bytes(content),
        })
    manifest = {
        "schema_version": 1,
        "name": "synthetic-n3-overlay",
        "version": "1.0.0-local",
        "kind": kind,
        "provenance": {
            "source": "local synthetic test fixture",
            "license": "MIT",
            "redistributable": True,
        },
        "dirs": dirs or [],
        "files": entries,
    }
    path = root / "overlay.json"
    path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return path, manifest


class N3CustomOsPolicyTests(unittest.TestCase):
    def test_n3_profile_declares_valid_custom_os_policy(self) -> None:
        raw = json.loads(PROFILE.read_text(encoding="utf-8"))
        self.assertIn("custom_os", raw)
        normalized = validate_custom_os_profile(raw["custom_os"])
        self.assertIsNotNone(normalized)
        self.assertEqual(normalized["allowed_roots"], ["/vendor", "/data"])
        self.assertEqual(normalized["supported_kinds"], ["flat-v1", "script"])
        self.assertTrue(normalized["vendor"]["flat_only"])
        self.assertFalse(normalized["vendor"]["allow_dirs"])
        self.assertTrue(normalized["data"]["allow_dirs"])
        self.assertEqual(normalized["data"]["shell_tmp_prefix"], "/data/local/tmp")
        self.assertEqual(normalized["boot"]["service"], "n3_custom_os")
        self.assertEqual(normalized["boot"]["carrier"], "/system/bin/dji_glasses")
        self.assertEqual(normalized["boot"]["preload"], "/vendor/n3_custom_os.so")
        self.assertEqual(normalized["boot"]["script"], "/data/n3/custom_os_handoff.sh")
        self.assertEqual(normalized["boot"]["handoff_trigger"], "sd_os_handoff")
        preserved = normalized["vendor"]["preserve_files_sha256"]
        self.assertEqual(
            preserved["build.prop"],
            raw["stock_hashes"]["stock_vendor_build_prop_sha256"],
        )
        self.assertEqual(
            preserved["default.prop"],
            raw["stock_hashes"]["stock_vendor_default_prop_sha256"],
        )
        self.assertEqual(
            preserved["lib64/gps.default.so"],
            raw["stock_hashes"]["stock_gps_default_so_sha256"],
        )
        profile = load_profile(PROFILE)
        policy = policy_from_profile(profile.data)
        self.assertEqual(policy.boot["service"], "n3_custom_os")
        self.assertEqual(policy.supported_kinds, ("flat-v1", "script"))

    def test_malformed_n3_custom_os_profile_fails_closed(self) -> None:
        raw = json.loads(PROFILE.read_text(encoding="utf-8"))
        bad = copy.deepcopy(raw)
        bad["custom_os"]["vendor"]["dir"] = "/system/vendor"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.json"
            path.write_text(json.dumps(bad), encoding="utf-8")
            with self.assertRaises(ProfileError):
                load_profile(path)
        with self.assertRaises(ProfileError):
            validate_profile({"custom_os": {"schema_version": 2}} | {
                k: v for k, v in raw.items() if k != "custom_os"
            })
        bad2 = copy.deepcopy(raw)
        bad2["custom_os"]["boot"]["script"] = "/system/handoff.sh"
        with self.assertRaises(ProfileError):
            validate_profile(bad2)

    def test_n3_policy_accepts_flat_vendor_and_data_and_rejects_violations(self) -> None:
        profile = load_profile(PROFILE)
        manifest = {
            "schema_version": 1,
            "name": "n3-policy-test",
            "kind": "script",
            "dirs": [
                {"target": "/data/n3", "mode": "0771", "label": "system_data_file"},
                {"target": "/data/local/tmp/tool", "mode": "0700", "label": "shell_data_file"},
            ],
            "files": [
                {
                    "src": "vendor/n3_custom_os.so",
                    "target": "/vendor/n3_custom_os.so",
                    "mode": "0644",
                    "label": "vendor_file",
                    "size": 3,
                    "sha256": _sha256_bytes(b"so!"),
                },
                {
                    "src": "vendor/n3_alt_ui",
                    "target": "/vendor/n3_alt_ui",
                    "mode": "0755",
                    "label": "vendor_file",
                    "size": 2,
                    "sha256": _sha256_bytes(b"ui"),
                },
                {
                    "src": "data/n3/custom_os_handoff.sh",
                    "target": "/data/n3/custom_os_handoff.sh",
                    "mode": "0755",
                    "label": "system_data_file",
                    "size": 2,
                    "sha256": _sha256_bytes(b"sh"),
                },
                {
                    "src": "data/local/tmp/tool/marker",
                    "target": "/data/local/tmp/tool/marker",
                    "mode": "0600",
                    "label": "shell_data_file",
                    "size": 1,
                    "sha256": _sha256_bytes(b"x"),
                },
            ],
        }
        parsed = parse_overlay_manifest(manifest, policy_from_profile(profile.data))
        self.assertEqual(parsed.kind, "script")
        self.assertEqual(len(parsed.files), 4)
        self.assertEqual(len(parsed.dirs), 2)

        for mutate in (
            lambda d: d["files"][0].update(target="/vendor/sub/nested.so"),
            lambda d: d["files"][0].update(target="/vendor/build.prop"),
            lambda d: d["files"][0].update(target="/vendor/default.prop"),
            lambda d: d["files"][0].update(target="/vendor/lib64/gps.default.so"),
            lambda d: d["files"][0].update(target="/system/bin/x"),
            lambda d: d["files"][0].update(label="system_data_file"),
            lambda d: d.update(kind="other-kind"),
            lambda d: d.update(kind="flat-v1", boot={"kind": "script"}),
            lambda d: d["files"][3].update(label="system_data_file"),
            lambda d: d["dirs"][0].update(mode="0999"),
        ):
            bad = copy.deepcopy(manifest)
            mutate(bad)
            with self.assertRaises(OverlayError):
                parse_overlay_manifest(bad, policy_from_profile(profile.data))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "overlay"
            manifest_path, _ = _write_overlay(
                root,
                files=[
                    {"target": "/vendor/n3_custom_os.so", "content": b"preload"},
                    {"target": "/data/n3/custom_os_handoff.sh", "mode": "0755", "content": "# script\n"},
                ],
                dirs=[{"target": "/data/n3", "mode": "0771", "label": "system_data_file"}],
            )
            rc, out, err = _run_cli(
                "validate-overlay", "--profile", "n3-29024",
                "--manifest", str(manifest_path), "--overlay-root", str(root), "--json",
            )
            self.assertEqual(rc, 0, err)
            report = json.loads(out)
            self.assertEqual(report["counts"]["files"], 2)
            self.assertEqual(report["kind"], "script")

    def test_n3_split_partition_stage_and_ext4_bake_preserve_stock(self) -> None:
        raw = json.loads(PROFILE.read_text(encoding="utf-8"))
        raw["custom_os"]["vendor"]["preserve_files_sha256"] = {
            "build.prop": _sha256_bytes(b"stock-build-prop"),
            "default.prop": _sha256_bytes(b"stock-default-prop"),
            "lib64/gps.default.so": _sha256_bytes(b"stock-gps"),
        }
        profile = {"id": raw["id"], "custom_os": raw["custom_os"]}
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            root = tmp_path / "overlay"
            manifest_path, _ = _write_overlay(
                root,
                files=[
                    {"target": "/vendor/n3_custom_os.so", "mode": "0644", "content": b"pre"},
                    {"target": "/data/n3/custom_os_handoff.sh", "mode": "0755", "content": b"#!/system/bin/sh\n"},
                ],
                dirs=[{"target": "/data/n3", "mode": "0771", "label": "system_data_file"}],
            )
            validated = validate_overlay(manifest_path, root, profile_data=profile)
            vendor = tmp_path / "vendor"
            data = tmp_path / "data"
            (vendor / "lib64").mkdir(parents=True)
            data.mkdir()
            (vendor / "build.prop").write_bytes(b"stock-build-prop")
            (vendor / "default.prop").write_bytes(b"stock-default-prop")
            (vendor / "lib64" / "gps.default.so").write_bytes(b"stock-gps")
            report = stage_overlay(validated, {"/vendor": vendor, "/data": data})
            self.assertEqual(report["staged_files"], 2)
            self.assertEqual(report["staged_dirs"], 1)
            self.assertEqual(len(report["preserved"]), 3)
            (vendor / "default.prop").write_bytes(b"tampered")
            with self.assertRaises(OverlayError):
                stage_overlay(validated, {"/vendor": vendor, "/data": data}, overwrite=True)

            if all(shutil.which(t) for t in ("debugfs", "e2fsck", "mke2fs")):
                vendor_tree = tmp_path / "n3vendor-tree"
                (vendor_tree / "lib64").mkdir(parents=True)
                (vendor_tree / "build.prop").write_bytes(b"stock-build-prop")
                (vendor_tree / "default.prop").write_bytes(b"stock-default-prop")
                (vendor_tree / "lib64" / "gps.default.so").write_bytes(b"stock-gps")
                vendor_src = tmp_path / "N3VENDOR.src.ext4"
                with vendor_src.open("wb") as handle:
                    handle.truncate(16 * 1024 * 1024)
                subprocess.run(
                    ["mke2fs", "-q", "-F", "-t", "ext4", "-d", str(vendor_tree), str(vendor_src)],
                    check=True, capture_output=True,
                )
                vendor_dest = tmp_path / "N3VENDOR.baked.ext4"
                vbaked = bake_overlay_into_ext4_copy(
                    validated, vendor_src, vendor_dest,
                    target_prefixes={"/vendor": "/"},
                    only_roots=["/vendor"],
                )
                self.assertEqual(vbaked["baked_roots"], ["/vendor"])
                self.assertEqual(vbaked["staged_files"], 1)
                self.assertEqual(vbaked["staged_dirs"], 0)
                self.assertEqual(len(vbaked["preserved"]), 3)
                self.assertTrue(vbaked["checks"]["preserved_files_unchanged"])
                self.assertEqual(
                    subprocess.run(
                        ["debugfs", "-R", "cat /n3_custom_os.so", str(vendor_dest)],
                        check=True, capture_output=True,
                    ).stdout,
                    b"pre",
                )
                ea_out = subprocess.run(
                    ["debugfs", "-R", "ea_get -x /n3_custom_os.so security.selinux", str(vendor_dest)],
                    check=True, capture_output=True, text=True,
                ).stdout
                self.assertIn((b"u:object_r:vendor_file:s0\0").hex(), ea_out.replace(" ", ""))

                root_tree = tmp_path / "n3root-tree"
                (root_tree / ".n3-android-29024" / "data").mkdir(parents=True)
                root_src = tmp_path / "N3ROOT.src.ext4"
                with root_src.open("wb") as handle:
                    handle.truncate(16 * 1024 * 1024)
                subprocess.run(
                    ["mke2fs", "-q", "-F", "-t", "ext4", "-d", str(root_tree), str(root_src)],
                    check=True, capture_output=True,
                )
                root_dest = tmp_path / "N3ROOT.baked.ext4"
                rbaked = bake_overlay_into_ext4_copy(
                    validated, root_src, root_dest,
                    target_prefixes={"/data": "/.n3-android-29024/data"},
                    only_roots=["/data"],
                )
                self.assertEqual(rbaked["baked_roots"], ["/data"])
                self.assertEqual(rbaked["staged_files"], 1)
                self.assertEqual(rbaked["staged_dirs"], 1)
                self.assertEqual(rbaked["preserved"], [])
                self.assertEqual(
                    subprocess.run(
                        ["debugfs", "-R", "cat /.n3-android-29024/data/n3/custom_os_handoff.sh", str(root_dest)],
                        check=True, capture_output=True,
                    ).stdout,
                    b"#!/system/bin/sh\n",
                )

    def test_n3_plugin_validate_requested_overlay_rejects_conflicts(self) -> None:
        profile = load_profile(PROFILE)
        self.assertIsNone(_validate_requested_overlay({}, profile.data))
        with self.assertRaises(ValueError):
            _validate_requested_overlay(
                {"overlay": "/tmp/a", "custom_os": "/tmp/b"}, profile.data
            )
        with self.assertRaises(OverlayError):
            _validate_requested_overlay(
                {"overlay": "/nonexistent/overlay.json"}, profile.data
            )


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
            "n3dm.c", "n3_custom_os.c", "n3_autoboot.c", "n3sd_boot.rc",
            "n3sd_autoboot.sh", "sd_android_mount.c",
            "sd_android_bootstrap.sh", "sd_android_early_mount.rc",
            "sd_android.fstab", "sd_android_vendor.sh", "sd_android_vold.sh",
            "partition_device.sh",
        ):
            self.assertTrue((N3_DIR / "templates" / name).is_file(), name)
        autoboot_c = (N3_DIR / "templates" / "n3_autoboot.c").read_text(encoding="utf-8")
        self.assertIn("SPDX-License-Identifier: MIT", autoboot_c)
        self.assertIn("N3_SD_AUTOBOOT", autoboot_c)
        self.assertIn("/vendor/n3sd_autoboot.sh", autoboot_c)
        autoboot_sh = (N3_DIR / "templates" / "n3sd_autoboot.sh").read_text(encoding="utf-8")
        self.assertIn("@ROOT_UUID@", autoboot_sh)
        self.assertIn("@FIXTURE@", autoboot_sh)
        self.assertIn("kexec -c -e", autoboot_sh)
        self.assertNotIn("kexec -p", autoboot_sh)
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
