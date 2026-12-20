"""Device-free tests for the G2 partial profile/plugin scaffold."""
from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from odji_sd_builder.core.plugin_api import BuildError, BuildOptions, StockValidationError
from odji_sd_builder.core.registry import load_plugin
from odji_sd_builder.plugins import describe_plugins
from odji_sd_builder.profile import Profile, ProfileError, find_profile, list_profiles, load_profile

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
            self.assertEqual(report["identity"]["ro.build.version.incremental"], "19109")
            # tamper one file -> fail closed
            (root / "system/etc/dji.json").write_bytes(b"tampered")
            with self.assertRaises(StockValidationError):
                load_plugin("g2").validate_stock(prof, root)

    def test_build_is_refused_for_partial_profile(self) -> None:
        plugin = load_plugin("g2")
        profile = find_profile(list_profiles(PROFILES), "g2-19109")
        opts = BuildOptions(stock_dir=Path("/nonexistent"), work_dir=Path("."), out_dir=Path("."))
        with self.assertRaises(BuildError):
            plugin.build(profile, opts)


if __name__ == "__main__":
    unittest.main()
