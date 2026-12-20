"""Clean-room/attribution checks for the G3 plugin."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

G3_DIR = REPO / "odji_sd_builder" / "plugins" / "g3"
SKIP_DIRS = {"__pycache__"}
FORBIDDEN_EXT = {
    ".img", ".bin", ".dtb", ".so", ".ko", ".fw", ".cpio", ".gz", ".xz",
    ".exe", ".png", ".jpg", ".jpeg", ".bmp", ".webp", ".zip",
}


class G3CleanRoomTests(unittest.TestCase):
    def test_no_binary_or_firmware_artifacts(self) -> None:
        self.assertTrue(G3_DIR.is_dir())
        for path in G3_DIR.rglob("*"):
            if not path.is_file() or any(part in SKIP_DIRS for part in path.parts):
                continue
            self.assertNotIn(path.suffix.lower(), FORBIDDEN_EXT, f"Unexpected binary asset: {path}")

    def test_no_private_host_or_tmp_paths_in_library_code(self) -> None:
        for path in G3_DIR.rglob("*"):
            if not path.is_file() or any(part in SKIP_DIRS for part in path.parts):
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            self.assertNotIn("/tmp/opencode", text, str(path))
            self.assertNotIn("/home/lenny", text, str(path))

    def test_attribution_files_and_spdx_headers(self) -> None:
        attribution = (G3_DIR / "ATTRIBUTION.md").read_text(encoding="utf-8")
        self.assertIn("https://github.com/earlynerd/second-sight", attribution)
        self.assertIn("THIRD_PARTY_NOTICES.md", attribution)
        self.assertIn("MIT", attribution)
        notices = (REPO / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
        self.assertIn("earlynerd/second-sight", notices)
        self.assertIn("Copyright (c) 2026 Second Sight contributors", notices)

        for path in G3_DIR.rglob("*"):
            if not path.is_file() or any(part in SKIP_DIRS for part in path.parts):
                continue
            if path.name in {"ATTRIBUTION.md", "NOTES.md"}:
                continue
            if path.suffix == ".json":
                doc = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(doc.get("_license"), "MIT", str(path))
                self.assertIn("earlynerd/second-sight", doc.get("_attribution", ""), str(path))
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            self.assertIn("SPDX-License-Identifier: MIT", text, str(path))
            self.assertIn("Copyright (c) 2026 Second Sight contributors", text, str(path))
            self.assertIn("earlynerd/second-sight", text, str(path))

    def test_no_copied_upstream_splash_png(self) -> None:
        self.assertFalse((G3_DIR / "assets" / "second_sight_splash.png").exists())
        self.assertEqual(list(G3_DIR.rglob("*.png")), [])

    def test_cold_state_json_keeps_symbolic_rules(self) -> None:
        doc = json.loads((G3_DIR / "cold_state_rules.json").read_text(encoding="utf-8"))
        self.assertEqual(doc["rule_count"], len(doc["rules"]))
        self.assertEqual(doc["_license"], "MIT")
        for rule in doc["rules"]:
            self.assertNotIn("bytes", rule)
            self.assertNotIn("raw", rule)

    def test_profile_directory_override_reads_pins(self) -> None:
        from odji_sd_builder.plugins.g3 import constants

        raw = json.loads((REPO / "profiles" / "g3-38460.json").read_text(encoding="utf-8"))
        raw["stock_hashes"]["product_config_sha256"] = "1" * 64
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            (path / "g3-38460.json").write_text(json.dumps(raw), encoding="utf-8")
            profiles = constants.load_build_profiles(path)
            self.assertEqual(profiles["38460"].product_config_sha256, "1" * 64)


if __name__ == "__main__":
    unittest.main()
