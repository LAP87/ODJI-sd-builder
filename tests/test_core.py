"""Device-free tests for the generic profile/plugin/CLI core."""
from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from odji_sd_builder.cli import main
from odji_sd_builder.core.artifacts import read_verified, sha256_bytes
from odji_sd_builder.core.cpio import pack_newc_gzip, read_cpio_newc
from odji_sd_builder.core.plugin_api import PluginNotFoundError
from odji_sd_builder.core.registry import load_plugin
from odji_sd_builder.profile import (
    ProfileError,
    find_profile,
    list_profiles,
    load_profile,
)

REPO = Path(__file__).resolve().parents[1]
PROFILES = REPO / "profiles"


def run_cli(*args: str) -> tuple[int, str, str]:
    out = io.StringIO()
    err = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = main(list(args))
    return rc, out.getvalue(), err.getvalue()


class ProfileTests(unittest.TestCase):
    def test_list_and_find_profiles(self) -> None:
        profiles = list_profiles(PROFILES)
        ids = [p.id for p in profiles]
        self.assertIn("n3-29024", ids)
        self.assertIn("g3-35808", ids)
        self.assertIn("g3-38460", ids)
        n3 = find_profile(profiles, "n3-29024")
        self.assertEqual(n3.plugin, "n3")
        self.assertEqual(n3.status, "ready")
        self.assertIn("stock_init_sha256", n3.stock_hashes)
        with self.assertRaises(ProfileError):
            find_profile(profiles, "does-not-exist")

    def test_validate_profile_rejects_bad_inputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.json"
            path.write_text(json.dumps({"schema_version": 1, "id": "x"}), encoding="utf-8")
            with self.assertRaises(ProfileError):
                load_profile(path)
            data = json.loads((PROFILES / "n3-29024.json").read_text(encoding="utf-8"))
            data["status"] = "unknown"
            path.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaises(ProfileError):
                load_profile(path)
            data = json.loads((PROFILES / "n3-29024.json").read_text(encoding="utf-8"))
            data["stock_hashes"] = {}
            path.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaises(ProfileError):
                load_profile(path)
            data = json.loads((PROFILES / "n3-29024.json").read_text(encoding="utf-8"))
            data["schema_version"] = 99
            path.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaises(ProfileError):
                load_profile(path)

    def test_cli_profile_commands(self) -> None:
        rc, out, _ = run_cli("list-profiles", "--json")
        self.assertEqual(rc, 0)
        listed = json.loads(out)
        self.assertTrue(any(p["id"] == "n3-29024" for p in listed))
        rc, out, _ = run_cli("show-profile", "n3-29024")
        self.assertEqual(rc, 0)
        shown = json.loads(out)
        self.assertEqual(shown["plugin"], "n3")
        self.assertEqual(shown["build_incremental"], "29024")
        rc, out, _ = run_cli("validate-profile", str(PROFILES / "n3-29024.json"))
        self.assertEqual(rc, 0)
        self.assertIn("OK n3-29024", out)
        rc, _, err = run_cli("show-profile", "missing-profile")
        self.assertNotEqual(rc, 0)
        self.assertIn("unknown profile", err)

    def test_cli_list_plugins(self) -> None:
        rc, out, _ = run_cli("list-plugins", "--json")
        self.assertEqual(rc, 0)
        plugins = {p["name"]: p for p in json.loads(out)}
        self.assertIn("n3", plugins)
        self.assertEqual(plugins["n3"]["status"], "ready")
        self.assertEqual(plugins["n3"]["api_version"], 1)

    def test_cli_doctor_json(self) -> None:
        rc, out, _ = run_cli("doctor", "--json")
        self.assertEqual(rc, 0)
        report = json.loads(out)
        self.assertIn("host", report)
        self.assertIn("tools", report)
        self.assertFalse(report["device_access"])
        self.assertTrue(any(p["id"] == "g2-19109" for p in report["profiles"]))
        self.assertTrue(any(p["name"] == "g2" for p in report["plugins"]))

    def test_cli_validate_stock_missing_dir_fails_closed(self) -> None:
        rc, _, err = run_cli(
            "validate-stock", "--profile", "n3-29024", "--stock", "/nonexistent/stock/dir"
        )
        self.assertNotEqual(rc, 0)
        self.assertIn("error:", err)

    def test_cli_build_rejects_not_ready_profile(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            profiles = Path(tmp)
            data = json.loads((PROFILES / "n3-29024.json").read_text(encoding="utf-8"))
            data["id"] = "n3-planned"
            data["status"] = "planned"
            data.pop("stock_hashes", None)
            (profiles / "n3-planned.json").write_text(json.dumps(data), encoding="utf-8")
            rc, _, err = run_cli(
                "build", "--profile", "n3-planned", "--profiles-dir", str(profiles),
                "--stock", str(profiles), "--out", str(profiles / "out"),
            )
            self.assertNotEqual(rc, 0)
            self.assertIn("not ready", err)


class CoreHelperTests(unittest.TestCase):
    def test_read_verified_and_sha256(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "artifact"
            path.write_bytes(b"abc")
            self.assertEqual(sha256_bytes(b"abc"), "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad")
            self.assertEqual(read_verified(path, sha256_bytes(b"abc")), b"abc")
            with self.assertRaises(ValueError):
                read_verified(path, "0" * 64)
            with self.assertRaises(FileNotFoundError):
                read_verified(Path(tmp) / "missing", "0" * 64)

    def test_cpio_newc_roundtrip_and_determinism(self) -> None:
        entries = [
            ("bin", 0o040755, b"", (0, 0)),
            ("bin/tool", 0o100755, b"\x7fELFtest-payload", (0, 0)),
            ("dev/console", 0o020600, b"", (5, 1)),
        ]
        archive = pack_newc_gzip(entries)
        self.assertEqual(archive, pack_newc_gzip(entries))
        parsed = read_cpio_newc(archive)
        self.assertEqual(set(parsed), {name for name, _, _, _ in entries})
        self.assertEqual(parsed["bin/tool"][1], b"\x7fELFtest-payload")
        self.assertEqual(parsed["bin/tool"][0], 0o100755)
        self.assertEqual(parsed["dev/console"][2], (5, 1))
        with self.assertRaises((OSError, ValueError)):
            read_cpio_newc(b"not gzip")

    def test_plugin_registry_loads_n3_and_rejects_unknown(self) -> None:
        plugin = load_plugin("n3")
        self.assertEqual(plugin.name, "n3")
        self.assertTrue(hasattr(plugin, "validate_stock"))
        self.assertTrue(hasattr(plugin, "build"))
        with self.assertRaises(PluginNotFoundError):
            load_plugin("no-such-plugin")
        with self.assertRaises(PluginNotFoundError):
            load_plugin("../etc")


if __name__ == "__main__":
    unittest.main()
