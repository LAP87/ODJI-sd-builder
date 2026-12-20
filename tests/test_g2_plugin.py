"""Device-free tests for the G2 partial profile/plugin scaffold."""
from __future__ import annotations

import copy
import hashlib
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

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


if __name__ == "__main__":
    unittest.main()
